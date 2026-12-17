(() => {
    const dialog = document.querySelector('[data-resource-dialog]');
    if (!dialog || typeof dialog.showModal !== 'function') return;

    const body = dialog.querySelector('[data-resource-dialog-body]');
    const status = dialog.querySelector('[data-resource-dialog-status]');
    const feedback = document.querySelector('[data-resource-dialog-feedback]');
    let opener;
    let loading;
    let saving = false;

    async function showForm(response, signal) {
        const html = await response.text();
        if (signal?.aborted) return false;
        const fragment = new DOMParser().parseFromString(html, 'text/html');
        const form = fragment.querySelector('form[data-resource-dialog-form]');
        if (!form) throw new Error('Resource form is missing');
        body.replaceChildren(form);
        const field = form.querySelector('[aria-invalid="true"]') || form.querySelector('[name="title"]');
        field?.focus();
        return true;
    }

    function detailLink(resource, text) {
        const link = document.createElement('a');
        link.href = resource.url;
        link.textContent = text;
        return link;
    }

    function announceSaved(resource) {
        feedback.replaceChildren('资料已保存。', detailLink(resource, '查看资料'));
        const list = document.querySelector('[data-node-resource-list]');
        if (!list) return;

        const row = document.createElement('li');
        const kind = document.createElement('span');
        kind.classList.add('stamp', `resource-${resource.kind_code}`);
        kind.textContent = resource.kind;
        row.append(kind, detailLink(resource, resource.title));
        if (resource.page_label) {
            const pages = document.createElement('span');
            pages.className = 'muted';
            pages.textContent = resource.page_label;
            row.append(pages);
        }
        list.append(row);
        list.hidden = false;
        document.querySelector('[data-node-resource-empty]')?.remove();
    }

    document.addEventListener('click', async (event) => {
        const link = event.target.closest('a[data-resource-dialog-trigger][href]');
        if (!link || event.defaultPrevented || event.button !== 0 || event.ctrlKey || event.metaKey || event.shiftKey || event.altKey) return;
        event.preventDefault();
        if (dialog.open) return;
        opener = link;
        feedback.textContent = '';
        body.replaceChildren();
        status.textContent = '正在加载表单…';
        dialog.showModal();

        const controller = new AbortController();
        loading = controller;
        const url = new URL(link.href);
        url.searchParams.set('dialog', '1');
        try {
            const response = await fetch(url, {mode: 'same-origin', cache: 'no-store', signal: controller.signal});
            if (!response.ok) throw new Error('Resource form request failed');
            if (await showForm(response, controller.signal)) status.textContent = '';
        } catch {
            if (!controller.signal.aborted) status.textContent = '无法加载表单，请关闭弹窗后重试。';
        }
    });

    dialog.addEventListener('submit', async (event) => {
        const form = event.target;
        if (!form.matches('[data-resource-dialog-form]')) return;
        event.preventDefault();
        if (saving) return;

        const submit = form.querySelector('button[type="submit"]');
        const data = new FormData(form);
        saving = true;
        submit.disabled = true;
        status.textContent = '正在保存…';
        try {
            const response = await fetch(form.action, {method: 'POST', body: data, mode: 'same-origin'});
            if (response.status === 422) {
                await showForm(response);
                status.textContent = '请检查表单中标出的内容。';
            } else if (response.status === 404) {
                status.textContent = '这个节点已不可用，请关闭弹窗后刷新页面。';
            } else if (response.ok) {
                announceSaved(await response.json());
                dialog.close();
            } else {
                status.textContent = '无法确认保存结果，请先在关联资料中查看。';
            }
        } catch {
            status.textContent = '无法确认保存结果，请先在关联资料中查看。';
        } finally {
            submit.disabled = false;
            saving = false;
        }
    });

    dialog.addEventListener('click', (event) => {
        if (!saving && event.target.closest('[data-resource-dialog-close]')) dialog.close();
    });
    dialog.addEventListener('cancel', (event) => {
        if (saving) event.preventDefault();
    });
    dialog.addEventListener('close', () => {
        if (dialog.open) return;
        loading?.abort();
        opener?.focus();
    });
})();
