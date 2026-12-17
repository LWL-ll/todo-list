import json

from django.contrib import messages
from django.core.exceptions import ValidationError
from django.db import IntegrityError, OperationalError, transaction
from django.db.models import Q
from django.http import HttpResponseBadRequest, JsonResponse
from django.shortcuts import get_object_or_404, redirect, render
from django.urls import reverse
from django.views.decorators.http import require_http_methods, require_POST, require_safe

from .forms import KnowledgeMapForm, KnowledgeNodeForm, SubjectForm, TaskForm
from .models import KnowledgeNode, StudyResource, Subject, Task
from .progress import build_outline, progress_by_node


def _tree_url(subject):
    return reverse("review:subject_mindmap", args=[subject.pk])


def _render_form(request, form, *, title, back_url, active_page, subject=None):
    return render(request, "review/form.html", {
        "form": form,
        "title": title,
        "back_url": back_url,
        "active_page": active_page,
        "subject": subject,
    })


def _knowledge_map_data(subject, outline):
    primary_tasks = {
        task.knowledge_node_id: {"id": task.pk, "done": task.status == Task.Status.DONE}
        for task in Task.objects.filter(
            knowledge_node__subject=subject, knowledge_node__kind=KnowledgeNode.Kind.TOPIC, is_primary=True,
        ).only("knowledge_node_id", "status")
    }
    nodes = []
    for branch in outline.branches.values():
        node = branch.node
        progress = branch.progress if node.kind == KnowledgeNode.Kind.CHAPTER else branch.direct
        nodes.append({
            "id": node.pk,
            "parent_id": node.parent_id,
            "title": node.title,
            "kind": node.kind,
            "mastery": node.mastery,
            "mastery_label": node.get_mastery_display(),
            "is_focus": node.is_focus,
            "percent": progress.percent,
            "task": primary_tasks.get(node.pk),
            "detail_url": reverse("review:knowledge_detail", args=[node.pk]),
            "edit_url": reverse("review:edit_node", args=[node.pk]),
            "resource_url": reverse("review:create_linked_resource", args=[node.pk]),
        })
    return {
        "subject": {"id": subject.pk, "name": subject.name},
        "nodes": nodes,
        "progress": {
            "percent": outline.progress.percent,
            "done": outline.progress.completed,
            "total": outline.progress.total,
        },
    }


def knowledge_tree(request, subject_id=None):
    if subject_id is None:
        subjects = list(Subject.objects.all())
        requested_subject = request.GET.get("subject")
        subject = next((item for item in subjects if str(item.pk) == requested_subject), None)
        if subject is not None:
            return redirect(_tree_url(subject))
        return render(request, "review/knowledge_tree.html", {"subjects": subjects, "active_page": "tree"})

    subject = get_object_or_404(Subject, pk=subject_id)
    outline = build_outline(subject)
    return render(request, "review/mindmap.html", {
        "subject": subject,
        "outline": outline,
        "map_data": _knowledge_map_data(subject, outline),
        "active_page": "tree",
    })


def _map_node(subject, pk):
    node = subject.nodes.select_for_update().filter(pk=pk).first()
    if node is None:
        raise ValidationError("请选择当前科目中的有效节点。")
    return node


def _create_map_node(subject, data):
    parent_id = data["parent_id"]
    if parent_id is not None:
        _map_node(subject, parent_id)
    last_sibling = subject.nodes.filter(parent_id=parent_id).last()
    node = KnowledgeNode(
        subject=subject,
        parent_id=parent_id,
        title=data["title"],
        kind=KnowledgeNode.Kind.CHAPTER if parent_id is None else KnowledgeNode.Kind.TOPIC,
        # A new primary key sorts after any siblings tied at the last position.
        position=last_sibling.position if last_sibling else 0,
    )
    node.clean()
    node.save()
    Task.ensure_for_topic(node)
    return node


def _sync_task_title(node, previous_title):
    if previous_title is not None and previous_title != node.title:
        node.tasks.filter(is_primary=True, title=previous_title).update(title=node.title)


def _set_map_task_done(node, done):
    task = Task.ensure_for_topic(node)
    if task is None:
        raise ValidationError("请选择一个知识点待办。")
    task = Task.objects.select_for_update().get(pk=task.pk)
    if (task.status == Task.Status.DONE) != done:
        task.status = Task.Status.DONE if done else Task.Status.PENDING
        task.save(update_fields={"status"})


def _move_map_node(subject, node, data):
    target_id = data["target_id"]
    if target_id == node.pk:
        raise ValidationError("请选择另一个节点作为移动目标。")

    target = _map_node(subject, target_id) if target_id is not None else None
    placement = data["placement"]
    if placement == "inside":
        node.parent_id = target_id
    else:
        node.parent_id = target.parent_id
    node.clean()

    siblings = list(subject.nodes.filter(parent_id=node.parent_id).exclude(pk=node.pk))
    index = len(siblings) if placement == "inside" else siblings.index(target)
    if placement == "after":
        index += 1
    siblings.insert(index, node)
    node.position = index
    node.save(update_fields=["parent", "position"])

    reordered = []
    for position, sibling in enumerate(siblings):
        if sibling.position != position:
            sibling.position = position
            reordered.append(sibling)
    KnowledgeNode.objects.bulk_update(reordered, ["position"])


def _delete_map_node(subject, node):
    parent_id = node.parent_id
    children = list(node.children.select_for_update())
    if any(child.subject_id != subject.pk for child in children):
        raise ValidationError("该节点包含其他科目的子节点，无法删除。")
    if children:
        siblings = list(subject.nodes.select_for_update().filter(parent_id=parent_id))
        index = siblings.index(node)
        siblings[index:index + 1] = children
        reordered = []
        for position, sibling in enumerate(siblings):
            if sibling.parent_id != parent_id or sibling.position != position:
                sibling.parent_id = parent_id
                sibling.position = position
                reordered.append(sibling)
        KnowledgeNode.objects.bulk_update(reordered, ["parent", "position"])

    node.tasks.filter(is_primary=True).update(is_primary=False)
    node.delete()
    return parent_id


@require_POST
def mindmap_edit(request, subject_id):
    try:
        payload = json.loads(request.body)
    except ValueError:
        payload = None
    if not isinstance(payload, dict):
        return JsonResponse({"error": "无法读取知识树编辑请求。"}, status=400)

    form = KnowledgeMapForm(payload)
    if not form.is_valid():
        return JsonResponse({"error": next(iter(form.errors.values()))[0]}, status=400)
    data = form.cleaned_data

    try:
        with transaction.atomic():
            subject = Subject.objects.select_for_update().filter(pk=subject_id).first()
            if subject is None:
                return JsonResponse({"error": "找不到这个科目。"}, status=404)
            if data["action"] == "create":
                node_id = _create_map_node(subject, data).pk
            else:
                node = _map_node(subject, data["node_id"])
                node_id = node.pk
                if data["action"] == "rename":
                    previous_title = node.title
                    node.title = data["title"]
                    node.save(update_fields=["title"])
                    _sync_task_title(node, previous_title)
                elif data["action"] == "set_task_done":
                    _set_map_task_done(node, data["done"])
                elif data["action"] == "delete":
                    node_id = _delete_map_node(subject, node)
                else:
                    _move_map_node(subject, node, data)
            result = {"map": _knowledge_map_data(subject, build_outline(subject)), "node_id": node_id}
    except ValidationError as error:
        return JsonResponse({"error": error.messages[0]}, status=400)
    except OperationalError as error:
        if "database is locked" not in str(error) and "database table is locked" not in str(error):
            raise
        return JsonResponse({"error": "知识树正在保存，请稍后重试。"}, status=409)
    return JsonResponse(result)


@require_http_methods(["GET", "POST"])
def create_subject(request):
    form = SubjectForm(request.POST if request.method == "POST" else None)
    if form.is_valid():
        subject = form.save()
        messages.success(request, "科目已创建。")
        return redirect(_tree_url(subject))

    return _render_form(
        request, form, title="新建科目", back_url=reverse("review:knowledge_tree"), active_page="tree"
    )


def _node_navigation(node):
    nodes = list(node.subject.nodes.all())
    by_id = {item.pk: item for item in nodes}
    parents = {item.pk: item.parent_id for item in nodes}
    siblings = [item for item in nodes if item.parent_id == node.parent_id]
    index = next((i for i, item in enumerate(siblings) if item.pk == node.pk), -1)

    ancestor_ids = []
    current = node.parent_id
    while current is not None:
        ancestor_ids.append(current)
        current = parents.get(current)
    ancestor_ids.reverse()
    return {
        "ancestors": [by_id[item] for item in ancestor_ids if item in by_id],
        "previous": siblings[index - 1] if index > 0 else None,
        "following": siblings[index + 1] if 0 <= index < len(siblings) - 1 else None,
    }


def knowledge_detail(request, pk):
    node = get_object_or_404(KnowledgeNode.objects.select_related("subject"), pk=pk)
    branch = build_outline(node.subject).branches[node.pk]
    prerequisites = node.prerequisites.select_related("subject")
    tasks = list(node.tasks.all())
    primary_task = next((task for task in tasks if task.is_primary), None)
    return render(request, "review/knowledge_detail.html", {
        **_node_navigation(node),
        "node": node,
        "branch": branch,
        "prerequisites": prerequisites,
        "primary_task": primary_task,
        "tasks": [task for task in tasks if task != primary_task],
        "resources": node.resources.all(),
        "tree_url": _tree_url(node.subject),
        "mastery_choices": KnowledgeNode.Mastery.choices,
        "active_page": "tree",
    })


@require_POST
def update_node_mastery(request, pk):
    node = get_object_or_404(KnowledgeNode, pk=pk)
    mastery = request.POST.get("mastery")
    if mastery not in KnowledgeNode.Mastery.values:
        return HttpResponseBadRequest("请选择有效的掌握状态。")
    if node.mastery != mastery:
        node.mastery = mastery
        node.save(update_fields=["mastery"])
        messages.success(request, f"掌握状态已更新为「{node.get_mastery_display()}」。")
    return redirect("review:knowledge_detail", pk=node.pk)


@require_http_methods(["GET", "POST"])
def edit_node(request, subject_id=None, pk=None, parent_id=None):
    nodes = KnowledgeNode.objects.select_related("subject")
    node = get_object_or_404(nodes, pk=pk) if pk is not None else None
    parent = get_object_or_404(nodes, pk=parent_id) if parent_id is not None else None
    anchor = node or parent
    subject = anchor.subject if anchor else get_object_or_404(Subject, pk=subject_id)
    previous_title = node.title if node else None
    form = KnowledgeNodeForm(
        request.POST if request.method == "POST" else None,
        subject=subject,
        instance=node,
        initial={"parent": parent} if parent else None,
    )
    if request.method == "POST":
        with transaction.atomic():
            if form.is_valid():
                saved = form.save()
                if saved.kind == KnowledgeNode.Kind.TOPIC:
                    Task.ensure_for_topic(saved)
                    _sync_task_title(saved, previous_title)
                else:
                    saved.tasks.filter(is_primary=True).update(is_primary=False)
                messages.success(request, "知识点已保存。")
                return redirect("review:knowledge_detail", pk=saved.pk)

    back_url = reverse("review:knowledge_detail", args=[anchor.pk]) if anchor else _tree_url(subject)
    return _render_form(
        request,
        form,
        title="编辑节点" if node else "添加章节或知识点",
        back_url=back_url,
        active_page="tree",
        subject=subject,
    )


def task_list(request):
    active_status = request.GET.get("status", "")
    tasks = Task.objects.select_related("knowledge_node__subject")
    if active_status in Task.Status.values:
        tasks = tasks.filter(status=active_status)
    else:
        active_status = ""
    tasks = list(tasks)
    nodes = {task.knowledge_node_id: task.knowledge_node for task in tasks if task.knowledge_node_id}
    progress = progress_by_node(nodes.values())

    return render(request, "review/task_list.html", {
        "task_cards": [(task, progress.get(task.knowledge_node_id)) for task in tasks],
        "active_status": active_status,
        "statuses": Task.Status.choices,
        "active_page": "tasks",
    })


@require_http_methods(["GET", "POST"])
def edit_task(request, pk=None, node_id=None):
    task = get_object_or_404(Task, pk=pk) if pk is not None else None
    node = get_object_or_404(KnowledgeNode, pk=node_id) if node_id is not None else None
    if node and node.kind == KnowledgeNode.Kind.TOPIC:
        task = node.tasks.filter(is_primary=True).first()
    initial = {"knowledge_node": node} if node else {}
    if node and request.method == "GET":
        round_choices = {str(number): label for number, label in Task.ReviewRound.choices}
        round_value = request.GET.get("round")
        if round_value in round_choices:
            if task is None:
                initial.update(review_round=int(round_value), title=f"{node.title} · {round_choices[round_value]}")
            elif int(round_value) > task.review_round:
                initial.update(review_round=int(round_value), status=Task.Status.PENDING)
        if request.GET.get("exam"):
            initial["exam"] = request.GET["exam"]
    form = TaskForm(
        request.POST if request.method == "POST" else None,
        instance=task,
        initial=initial,
    )
    original_node_id = task.knowledge_node_id if task else None
    if form.is_valid():
        linked_node = form.cleaned_data["knowledge_node"]
        new_primary = linked_node and linked_node.kind == KnowledgeNode.Kind.TOPIC and linked_node.pk != original_node_id
        if new_primary:
            form.instance.is_primary = True
        try:
            with transaction.atomic():
                saved = form.save()
        except IntegrityError:
            if not new_primary or not linked_node.tasks.filter(is_primary=True).exists():
                raise
            form.add_error("knowledge_node", "这个知识点已有待办，请打开原任务卡。")
        else:
            messages.success(request, "任务卡已保存。")
            if node and saved.knowledge_node_id:
                return redirect("review:knowledge_detail", pk=saved.knowledge_node_id)
            return redirect("review:task_list")

    back_url = reverse("review:knowledge_detail", args=[node.pk]) if node else reverse("review:task_list")
    return _render_form(
        request, form, title="编辑任务卡" if task else "新建任务卡", back_url=back_url, active_page="tasks"
    )


@require_POST
def update_task_status(request, pk):
    status = request.POST.get("status")
    if status not in Task.Status.values:
        return HttpResponseBadRequest("请选择有效的任务状态。")

    with transaction.atomic():
        task = get_object_or_404(Task.objects.select_for_update(), pk=pk)
        task.status = status
        task.save(update_fields={"status"})

    messages.success(request, "任务已完成。" if status == Task.Status.DONE else "任务状态已更新。")
    if request.POST.get("from_node") and task.knowledge_node_id:
        return redirect("review:knowledge_detail", pk=task.knowledge_node_id)
    active_status = request.POST.get("filter")
    list_url = reverse("review:task_list")
    if active_status in Task.Status.values:
        list_url = f"{list_url}?status={active_status}"
    return redirect(list_url)


@require_safe
def global_search(request):
    query = request.GET.get("q", "").strip()
    groups = []
    if query:
        subjects = Subject.objects.filter(name__icontains=query)
        nodes = KnowledgeNode.objects.filter(title__icontains=query).select_related("subject")
        tasks = Task.objects.filter(Q(title__icontains=query) | Q(description__icontains=query)).select_related(
            "knowledge_node__subject"
        )
        resources = StudyResource.objects.filter(Q(title__icontains=query) | Q(body__icontains=query) | Q(url__icontains=query))
        groups = [
            ("科目", [{"title": subject.name, "url": _tree_url(subject), "meta": "科目知识树"} for subject in subjects]),
            ("知识点", [{
                "title": node.title,
                "url": reverse("review:knowledge_detail", args=[node.pk]),
                "meta": f"{node.subject.name} · {node.get_kind_display()}",
            } for node in nodes]),
            ("任务", [{
                "title": task.title,
                "url": reverse("review:edit_task", args=[task.pk]),
                "meta": f"{task.knowledge_node} · {task.get_status_display()}" if task.knowledge_node else task.get_status_display(),
            } for task in tasks]),
            ("资料", [{
                "title": resource.title,
                "url": reverse("review:resource_detail", args=[resource.pk]),
                "meta": " · ".join(filter(None, (resource.get_kind_display(), resource.page_label))),
            } for resource in resources]),
        ]
    return render(request, "review/search.html", {
        "query": query,
        "groups": groups,
        "result_count": sum(len(items) for _, items in groups),
        "active_page": "search",
    })
