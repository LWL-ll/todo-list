(() => {
    const panel = document.querySelector('[data-knowledge-map]');
    if (!panel) return;

    const viewport = panel.querySelector('[data-map-viewport]');
    const surface = panel.querySelector('[data-map-surface]');
    const diagram = panel.querySelector('[data-map-diagram]');
    const status = panel.querySelector('[data-map-status]');
    const selection = panel.querySelector('[data-map-selection]');
    const details = panel.querySelector('[data-map-details]');
    const properties = panel.querySelector('[data-map-properties]');
    const resource = panel.querySelector('[data-map-resource]');
    const deleteDialog = panel.querySelector('[data-map-delete-dialog]');
    const deleteDescription = deleteDialog.querySelector('[data-map-delete-description]');
    const count = panel.querySelector('[data-map-count]');
    const zoom = panel.querySelector('[data-map-zoom]');
    const progressValue = document.querySelector('[data-map-progress-value]');
    const progressCaption = document.querySelector('[data-map-progress-caption]');
    const contextMenu = panel.querySelector('[data-map-context-menu]');
    const taskLabel = contextMenu.querySelector('[data-menu-task-label]');
    const toggleLabel = contextMenu.querySelector('[data-menu-toggle-label]');
    const action = (name) => panel.querySelector(`[data-map-action="${name}"]`);
    const csrfToken = panel.querySelector('[name="csrfmiddlewaretoken"]').value;
    const closed = new Set();
    const cards = new Map();
    let map = JSON.parse(document.getElementById('knowledge-map-data').textContent);
    let nodes;
    let children;
    let selectedId = null;
    let editor = null;
    let saving = false;
    let scale = 100;
    let dragged = null;
    let dropCard = null;
    let controlPointerDown = false;
    let pan = null;
    let menuContext = null;

    function indexNodes() {
        nodes = new Map();
        children = new Map();
        for (const node of map.nodes) {
            nodes.set(node.id, node);
            if (!children.has(node.parent_id)) children.set(node.parent_id, []);
            children.get(node.parent_id).push(node);
        }
    }

    function element(tag, className, content) {
        const item = document.createElement(tag);
        item.className = className;
        if (content) item.textContent = content;
        return item;
    }

    function nodeButton(className, label, name, description) {
        const button = element('button', className, label);
        button.type = 'button';
        button.dataset.nodeAction = name;
        if (description) button.setAttribute('aria-label', description);
        return button;
    }

    function makeEditor(currentTitle) {
        const form = element('form', 'map-inline-form');
        const input = element('input', 'map-node-input');
        input.name = 'title';
        input.value = editor.action === 'rename' ? currentTitle : '';
        input.required = true;
        input.maxLength = 120;
        input.setAttribute('aria-label', editor.action === 'rename' ? '节点名称' : '新子节点名称');
        if (editor.action === 'create') input.placeholder = '新子节点名称';
        const save = element('button', 'map-node-control map-save', '保存');
        save.type = 'submit';
        const cancel = nodeButton('map-node-control map-cancel', '取消', 'cancel');
        form.append(input, save, cancel);
        return form;
    }

    function makeTaskControl(node) {
        const label = element('label', 'map-node-task');
        const input = element('input', 'map-task-checkbox');
        input.type = 'checkbox';
        input.dataset.nodeAction = 'task';
        input.checked = node.task.done;
        input.setAttribute('aria-label', `完成「${node.title}」的待办`);
        label.append(input, element('span', '', node.task.done ? '已完成' : '完成'));
        return label;
    }

    function makeBranch(node, depth) {
        const id = node?.id ?? null;
        const title = node?.title ?? map.subject.name;
        const descendants = children.get(id) || [];
        const editing = editor?.id === id;
        const row = element('div', 'map-branch');
        const card = element('div', 'map-node');
        card.classList.toggle('map-root', id === null);
        card.classList.toggle('map-first', depth === 1);
        card.classList.toggle('is-editing', editing);
        card.dataset.mapNodeId = id ?? '';
        card.draggable = id !== null && !editor;
        cards.set(id, card);

        const main = element('div', 'map-node-main');
        if (!editing || editor.action === 'create') {
            main.append(nodeButton('map-label', title, 'select'));
        }
        if (node && !editing) {
            const metadata = [node.mastery_label];
            if (node.is_focus) metadata.push('★ 重点');
            if (!node.task && node.percent != null) metadata.push(`${node.percent}%`);
            const meta = element('small', 'map-node-meta');
            meta.append(
                element('span', `map-mastery-dot mastery-${node.mastery}`),
                element('span', '', metadata.join(' · ')),
            );
            main.append(meta);
            if (node.task) main.append(makeTaskControl(node));
        }
        if (editing) main.append(makeEditor(title));

        const controls = element('div', 'map-node-controls');
        const collapsed = closed.has(id);
        if (descendants.length) {
            const verb = collapsed ? '展开' : '收起';
            const toggle = nodeButton('map-node-control', collapsed ? '＋' : '−', 'toggle', `${verb}${title}的分支`);
            toggle.setAttribute('aria-expanded', String(!collapsed));
            controls.append(toggle);
        }
        if (!editing) {
            controls.append(nodeButton('map-node-control map-node-add', '＋', 'add', `为${title}添加子节点`));
            if (node) controls.append(nodeButton('map-node-control map-node-delete', '×', 'delete', `删除「${title}」`));
        }
        card.append(main, controls);
        row.append(card);

        if (descendants.length && !collapsed) {
            const list = element('ul', 'map-children');
            descendants.forEach((child, index) => {
                const edge = element('li', depth === 0 ? `map-edge map-tone-${index % 5}` : 'map-edge');
                edge.append(makeBranch(child, depth + 1));
                list.append(edge);
            });
            row.append(list);
        }
        return row;
    }

    function showSelection() {
        const node = nodes.get(selectedId);
        for (const [id, card] of cards) {
            const selected = id === selectedId;
            card.classList.toggle('is-selected', selected);
            card.querySelector('[data-node-action="select"]')?.setAttribute('aria-pressed', String(selected));
            card.querySelector('.map-task-checkbox')?.setAttribute('aria-disabled', String(!!editor || saving));
        }
        selection.textContent = `已选中 ${node?.title ?? map.subject.name}`;
        action('rename').hidden = !node;
        action('rename').disabled = !node || !!editor || saving;
        action('add').disabled = !!editor || saving;
        action('delete').hidden = !node;
        action('delete').disabled = !node || !!editor || saving;
        details.hidden = !node;
        properties.hidden = !node;
        details.href = node?.detail_url || '#';
        properties.href = node?.edit_url || '#';
        resource.hidden = !node?.resource_url || !!editor || saving;
        resource.href = node?.resource_url || '#';
    }

    function sizeSurface() {
        const factor = scale / 100;
        diagram.style.transform = `scale(${factor})`;
        surface.style.width = `${Math.ceil(diagram.offsetWidth * factor)}px`;
        surface.style.height = `${Math.ceil(diagram.offsetHeight * factor)}px`;
        zoom.textContent = `${scale}%`;
        action('zoom-in').disabled = scale >= 160;
        action('zoom-out').disabled = scale <= 40;
    }

    function showProgress() {
        const progress = map.progress;
        if (!progress) return;
        progressValue.textContent = progress.total ? `${progress.percent}%` : '待建任务';
        progressCaption.textContent = progress.total ? `已完成 ${progress.done} / ${progress.total} 张任务卡` : '';
    }

    function render() {
        closeMenu(false);
        cards.clear();
        diagram.replaceChildren(makeBranch(null, 0));
        count.textContent = `${map.nodes.length} 个节点`;
        showProgress();
        showSelection();
        sizeSurface();
    }

    function scrollToCard(id, center = false) {
        const card = cards.get(id);
        if (!card) return;
        const frame = viewport.getBoundingClientRect();
        const box = card.getBoundingClientRect();
        const visibleRight = frame.left + viewport.clientWidth;
        const visibleBottom = frame.top + viewport.clientHeight;
        if (center || box.left < frame.left + 20) viewport.scrollLeft += box.left - frame.left - 24;
        else if (box.right > visibleRight - 20) viewport.scrollLeft += box.right - visibleRight + 24;
        if (center || box.top < frame.top + 20 || box.bottom > visibleBottom - 20) {
            viewport.scrollTop += box.top - frame.top - (viewport.clientHeight - box.height) / 2;
        }
    }

    function changeZoom(delta) {
        const x = (viewport.scrollLeft + viewport.clientWidth / 2) / scale;
        const y = (viewport.scrollTop + viewport.clientHeight / 2) / scale;
        scale = Math.max(40, Math.min(160, scale + delta));
        sizeSurface();
        viewport.scrollLeft = x * scale - viewport.clientWidth / 2;
        viewport.scrollTop = y * scale - viewport.clientHeight / 2;
    }

    function cardId(card) {
        return card.dataset.mapNodeId === '' ? null : Number(card.dataset.mapNodeId);
    }

    function focusControl(id, control = 'select') {
        cards.get(id)?.querySelector(`[data-node-action="${control}"]`)?.focus({preventScroll: true});
    }

    function beginEditing(name, id) {
        if (editor || saving || (name === 'rename' && id === null)) return;
        selectedId = id;
        editor = {action: name, id};
        render();
        scrollToCard(id);
        const input = diagram.querySelector('.map-node-input');
        input.focus({preventScroll: true});
        input.select();
    }

    function reveal(id) {
        for (let node = nodes.get(id); node; node = nodes.get(node.parent_id)) {
            closed.delete(node.parent_id);
        }
    }

    function announce(message, isError = false) {
        status.textContent = message;
        if (isError) status.dataset.error = 'true';
        else delete status.dataset.error;
    }

    async function persist(data, message, control = 'select') {
        if (saving) return false;
        saving = true;
        announce('正在保存…');
        showSelection();
        const input = diagram.querySelector('.map-node-input');
        if (input) input.readOnly = true;
        try {
            const response = await fetch(panel.dataset.editUrl, {
                method: 'POST',
                mode: 'same-origin',
                headers: {'Content-Type': 'application/json', 'X-CSRFToken': csrfToken},
                body: JSON.stringify(data),
            });
            const result = await response.json();
            if (!response.ok) {
                announce(result.error || '保存失败，请重试。', true);
                return false;
            }
            map = result.map;
            editor = null;
            selectedId = result.node_id;
            indexNodes();
            reveal(selectedId);
            render();
            scrollToCard(selectedId);
            focusControl(selectedId, control);
            announce(message);
            return true;
        } catch {
            announce('保存结果确认失败，请刷新后检查。', true);
            return false;
        } finally {
            saving = false;
            if (input) input.readOnly = false;
            showSelection();
        }
    }

    function confirmDeletion(id, trigger) {
        const node = nodes.get(id);
        if (!node || editor || saving || deleteDialog.open) return;
        const childCount = children.get(id)?.length ?? 0;
        const childMessage = childCount ? `直属的 ${childCount} 个子节点将上移一级。` : '';
        deleteDescription.textContent = `确定删除「${node.title}」？${childMessage}关联任务转为独立任务，资料保留在资料库。`;
        deleteDialog.returnValue = '';
        deleteDialog.addEventListener('close', async () => {
            if (deleteDialog.returnValue === 'delete') {
                const saved = await persist({action: 'delete', node_id: id}, '已删除节点。');
                if (saved) {
                    closed.delete(id);
                    return;
                }
            }
            trigger?.focus({preventScroll: true});
        }, {once: true});
        deleteDialog.showModal();
    }

    function toggleBranch(id) {
        if (closed.has(id)) closed.delete(id);
        else closed.add(id);
        render();
        if (!cards.has(selectedId)) selectedId = id;
        showSelection();
        scrollToCard(id);
        focusControl(id, 'toggle');
    }

    async function setTaskDone(id, done) {
        const node = nodes.get(id);
        if (!node?.task || saving || editor) return false;
        const previous = node.task.done;
        if (previous === done) return true;
        const message = done ? '待办已完成。' : '已撤销待办完成状态。';
        const saved = await persist({action: 'set_task_done', node_id: id, done}, message, 'task');
        if (!saved) {
            const checkbox = cards.get(id)?.querySelector('.map-task-checkbox');
            if (checkbox) checkbox.checked = previous;
        }
        return saved;
    }

    function menuItems() {
        return [...contextMenu.querySelectorAll('[data-menu-action]')];
    }

    function closeMenu(refocus = true) {
        if (contextMenu.hidden) return;
        contextMenu.hidden = true;
        const context = menuContext;
        menuContext = null;
        if (!refocus || !context) return;
        if (context.id === null) {
            viewport.focus({preventScroll: true});
        } else {
            focusControl(context.id, 'select');
        }
    }

    function openMenu(x, y, id) {
        if (editor || saving) return;
        menuContext = {id};
        const node = nodes.get(id);
        const nodeActions = new Set(['add', 'rename', 'task', 'toggle', 'details', 'properties', 'resource', 'delete']);
        const emptyActions = new Set(['root', 'center']);
        for (const item of menuItems()) {
            const name = item.dataset.menuAction;
            let show;
            if (node) {
                show = nodeActions.has(name);
                if (name === 'task') show = Boolean(node.task);
                if (name === 'toggle') show = (children.get(id) || []).length > 0;
                if (name === 'details') item.href = node.detail_url;
                if (name === 'properties') item.href = node.edit_url;
                if (name === 'resource') {
                    show = Boolean(node.resource_url);
                    item.href = node.resource_url || '#';
                }
                if (name === 'task' && node.task) taskLabel.textContent = node.task.done ? '撤销待办完成' : '完成待办';
                if (name === 'toggle') toggleLabel.textContent = closed.has(id) ? '展开分支' : '收起分支';
            } else {
                show = emptyActions.has(name);
            }
            item.hidden = !show;
        }

        contextMenu.hidden = false;
        contextMenu.style.left = '0px';
        contextMenu.style.top = '0px';
        const viewportRect = viewport.getBoundingClientRect();
        const menuRect = contextMenu.getBoundingClientRect();
        const left = Math.max(viewportRect.left + 6, Math.min(x, viewportRect.right - menuRect.width - 6));
        const top = Math.max(viewportRect.top + 6, Math.min(y, viewportRect.bottom - menuRect.height - 6));
        contextMenu.style.left = `${left}px`;
        contextMenu.style.top = `${top}px`;
        menuItems().find((item) => !item.hidden)?.focus({preventScroll: true});
    }

    panel.addEventListener('click', (event) => {
        const button = event.target.closest('button[data-map-action], button[data-node-action]');
        if (!button) return;
        const toolbarAction = button.dataset.mapAction;
        if (toolbarAction === 'zoom-in') changeZoom(10);
        if (toolbarAction === 'zoom-out') changeZoom(-10);
        if (toolbarAction === 'center') scrollToCard(null, true);
        if (toolbarAction === 'add') beginEditing('create', selectedId);
        if (toolbarAction === 'rename') beginEditing('rename', selectedId);
        if (toolbarAction === 'delete') confirmDeletion(selectedId, button);

        const nodeAction = button.dataset.nodeAction;
        if (!nodeAction || saving) return;
        const id = cardId(button.closest('.map-node'));
        if (nodeAction === 'cancel') {
            editor = null;
            render();
            focusControl(id);
        } else if (!editor && nodeAction === 'select') {
            selectedId = id;
            showSelection();
        } else if (!editor && nodeAction === 'toggle') {
            toggleBranch(id);
        } else if (nodeAction === 'add') {
            beginEditing('create', id);
        } else if (nodeAction === 'delete') {
            confirmDeletion(id, button);
        }
    });

    diagram.addEventListener('dblclick', (event) => {
        const label = event.target.closest('.map-label');
        if (label) beginEditing('rename', cardId(label.closest('.map-node')));
    });

    diagram.addEventListener('change', async (event) => {
        const checkbox = event.target;
        if (!checkbox.matches('.map-task-checkbox')) return;
        const id = cardId(checkbox.closest('.map-node'));
        const previous = nodes.get(id).task.done;
        if (saving || editor) {
            checkbox.checked = previous;
            return;
        }
        const saved = await setTaskDone(id, checkbox.checked);
        if (!saved) checkbox.checked = previous;
    });

    diagram.addEventListener('submit', (event) => {
        if (!event.target.matches('.map-inline-form')) return;
        event.preventDefault();
        if (!editor || saving) return;
        const input = event.target.elements.title;
        const title = input.value.trim();
        if (!title) {
            announce('请输入节点名称。', true);
            input.focus();
            return;
        }
        if (editor.action === 'rename') {
            persist({action: 'rename', node_id: editor.id, title}, '节点名称已保存。');
        } else {
            persist({action: 'create', parent_id: editor.id, title}, '已添加子节点。');
        }
    });

    diagram.addEventListener('keydown', (event) => {
        if (event.key !== 'Escape' || !editor || saving) return;
        event.preventDefault();
        diagram.querySelector('[data-node-action="cancel"]').click();
    });

    panel.addEventListener('keydown', (event) => {
        if (!contextMenu.hidden || editor || saving) return;
        if (event.target.closest('input, textarea, select, a, button, summary')) return;
        if (event.key === 'Enter' || event.key === 'F2') {
            if (selectedId !== null) {
                event.preventDefault();
                beginEditing('rename', selectedId);
            }
        } else if (event.key === 'Delete') {
            if (selectedId !== null) {
                event.preventDefault();
                confirmDeletion(selectedId, cards.get(selectedId)?.querySelector('[data-node-action="select"]'));
            }
        }
    });

    contextMenu.addEventListener('click', (event) => {
        const item = event.target.closest('[data-menu-action]');
        if (!item || item.hidden) return;
        const context = menuContext;
        if (!context) return;
        const name = item.dataset.menuAction;
        const id = context.id;
        if (name === 'root') {
            closeMenu(false);
            beginEditing('create', null);
        } else if (name === 'center') {
            closeMenu(false);
            scrollToCard(null, true);
            viewport.focus({preventScroll: true});
        } else if (name === 'add') {
            closeMenu(false);
            beginEditing('create', id);
        } else if (name === 'rename') {
            closeMenu(false);
            beginEditing('rename', id);
        } else if (name === 'toggle') {
            closeMenu(false);
            toggleBranch(id);
        } else if (name === 'task') {
            closeMenu(false);
            setTaskDone(id, !nodes.get(id).task.done);
        } else if (name === 'delete') {
            closeMenu(false);
            confirmDeletion(id, cards.get(id)?.querySelector('[data-node-action="select"]'));
        } else {
            closeMenu(false);
        }
    });

    contextMenu.addEventListener('keydown', (event) => {
        if (contextMenu.hidden) return;
        const items = menuItems().filter((item) => !item.hidden);
        if (!items.length) return;
        const index = items.indexOf(document.activeElement);
        if (event.key === 'ArrowDown') {
            event.preventDefault();
            items[(index + 1) % items.length].focus();
        } else if (event.key === 'ArrowUp') {
            event.preventDefault();
            items[(index - 1 + items.length) % items.length].focus();
        } else if (event.key === 'Home') {
            event.preventDefault();
            items[0].focus();
        } else if (event.key === 'End') {
            event.preventDefault();
            items[items.length - 1].focus();
        } else if (event.key === 'Escape') {
            event.preventDefault();
            event.stopPropagation();
            closeMenu(true);
        } else if (event.key === 'Tab') {
            closeMenu(true);
        }
    });

    panel.addEventListener('contextmenu', (event) => {
        if (!event.target.closest('.map-viewport')) return;
        event.preventDefault();
        const card = event.target.closest('.map-node');
        const id = card ? cardId(card) : null;
        if (card && selectedId !== id && !editor && !saving) {
            selectedId = id;
            showSelection();
        }
        openMenu(event.clientX, event.clientY, id);
    });

    document.addEventListener('pointerdown', (event) => {
        if (contextMenu.hidden || contextMenu.contains(event.target)) return;
        closeMenu(false);
    });

    viewport.addEventListener('scroll', () => closeMenu(false), {passive: true});
    window.addEventListener('resize', () => closeMenu(false));

    function clearDrop() {
        if (dropCard) delete dropCard.dataset.dropPosition;
        dropCard = null;
    }

    diagram.addEventListener('pointerdown', (event) => {
        controlPointerDown = Boolean(event.target.closest('.map-node-task, .map-node-control'));
    });

    diagram.addEventListener('dragstart', (event) => {
        const card = event.target.closest('.map-node[draggable="true"]');
        if (!card || saving || editor || controlPointerDown) {
            event.preventDefault();
            return;
        }
        dragged = cardId(card);
        event.dataTransfer.effectAllowed = 'move';
        event.dataTransfer.setData('text/plain', String(dragged));
    });

    viewport.addEventListener('dragover', (event) => {
        if (dragged === null) return;
        const target = event.target.closest('.map-node');
        clearDrop();
        if (!target) return;
        const targetId = cardId(target);
        for (let node = nodes.get(targetId); node; node = nodes.get(node.parent_id)) {
            if (node.id === dragged) return;
        }
        const box = target.getBoundingClientRect();
        const fraction = (event.clientY - box.top) / box.height;
        let placement = 'inside';
        if (targetId !== null && fraction < 0.25) placement = 'before';
        if (targetId !== null && fraction > 0.75) placement = 'after';
        event.preventDefault();
        event.dataTransfer.dropEffect = 'move';
        dropCard = target;
        dropCard.dataset.dropPosition = placement;
    });

    viewport.addEventListener('dragleave', (event) => {
        if (!viewport.contains(event.relatedTarget)) clearDrop();
    });

    viewport.addEventListener('drop', (event) => {
        if (dragged === null || !dropCard || !dropCard.contains(event.target)) return;
        event.preventDefault();
        const data = {
            action: 'move',
            node_id: dragged,
            target_id: cardId(dropCard),
            placement: dropCard.dataset.dropPosition,
        };
        clearDrop();
        dragged = null;
        persist(data, '节点位置已保存。');
    });

    diagram.addEventListener('dragend', () => {
        dragged = null;
        clearDrop();
    });

    viewport.addEventListener('pointerdown', (event) => {
        if (event.pointerType !== 'mouse' || event.button !== 0 || event.target.closest('.map-node')) return;
        if (event.target === viewport) return;
        pan = {id: event.pointerId, x: event.clientX, y: event.clientY, left: viewport.scrollLeft, top: viewport.scrollTop};
        viewport.setPointerCapture(event.pointerId);
        viewport.classList.add('is-panning');
        event.preventDefault();
    });

    viewport.addEventListener('pointermove', (event) => {
        if (pan?.id !== event.pointerId) return;
        viewport.scrollLeft = pan.left + pan.x - event.clientX;
        viewport.scrollTop = pan.top + pan.y - event.clientY;
    });

    viewport.addEventListener('lostpointercapture', () => {
        pan = null;
        viewport.classList.remove('is-panning');
    });

    indexNodes();
    if (map.nodes.length > 75) {
        for (const node of map.nodes) {
            if (node.parent_id !== null && children.has(node.id)) closed.add(node.id);
        }
    }
    render();
    panel.hidden = false;
    document.querySelector('[data-map-fallback]').hidden = true;
    sizeSurface();
    scrollToCard(null, true);
})();
