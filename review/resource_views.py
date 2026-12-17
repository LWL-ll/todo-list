from secrets import token_urlsafe

from django.contrib import messages
from django.contrib.sessions.models import Session
from django.db import transaction
from django.db.models import Count, Max
from django.http import HttpResponseBadRequest, JsonResponse
from django.shortcuts import get_object_or_404, redirect, render
from django.urls import reverse
from django.utils import timezone
from django.views.decorators.cache import never_cache
from django.views.decorators.http import require_http_methods, require_safe

from .ai_client import ReviewModelError, generate_document_outline, model_config
from .document_import import MAX_DOCUMENT_NODES, DocumentImportError, extract_document, local_outline, validate_outline
from .forms import DocumentTreeForm, StudyResourceForm
from .models import KnowledgeNode, StudyResource, Subject, Task
from .views import _render_form, _tree_url


_IMPORT_DRAFT = "document_tree_preview"


@require_safe
def resource_list(request):
    active_kind = request.GET.get("kind", "")
    resources = StudyResource.objects.annotate(node_count=Count("knowledge_nodes"))
    if active_kind in StudyResource.Kind.values:
        resources = resources.filter(kind=active_kind)
    else:
        active_kind = ""
    return render(request, "review/resource_list.html", {
        "active_page": "resources",
        "resources": resources,
        "kinds": StudyResource.Kind.choices,
        "active_kind": active_kind,
    })


@require_safe
def resource_detail(request, pk):
    resource = get_object_or_404(StudyResource, pk=pk)
    return render(request, "review/resource_detail.html", {
        "active_page": "resources",
        "resource": resource,
        "nodes": resource.knowledge_nodes.select_related("subject").order_by("subject__name", "position", "pk"),
    })


def _node_resource_dialog(request, node):
    submitted = request.method == "POST"
    form = StudyResourceForm(request.POST if submitted else None)
    form.fields.pop("knowledge_nodes")
    if form.is_valid():
        with transaction.atomic():
            node = get_object_or_404(KnowledgeNode.objects.select_for_update(), pk=node.pk)
            resource = form.save()
            resource.knowledge_nodes.add(node)
        return JsonResponse({
            "id": resource.pk,
            "title": resource.title,
            "kind": resource.get_kind_display(),
            "kind_code": resource.kind,
            "page_label": resource.page_label,
            "url": reverse("review:resource_detail", args=[resource.pk]),
        }, status=201)

    form_url = reverse("review:create_linked_resource", args=[node.pk])
    return render(request, "review/resource_dialog.html#fields", {
        "form": form,
        "node": node,
        "form_url": f"{form_url}?dialog=1",
    }, status=422 if submitted else 200)


@require_http_methods(["GET", "POST"])
def edit_resource(request, pk=None, node_id=None):
    resource = get_object_or_404(StudyResource, pk=pk) if pk is not None else None
    node = get_object_or_404(KnowledgeNode, pk=node_id) if node_id is not None else None
    if node is not None and request.GET.get("dialog") == "1":
        return _node_resource_dialog(request, node)
    form = StudyResourceForm(
        request.POST if request.method == "POST" else None,
        instance=resource,
        initial={"knowledge_nodes": [node.pk]} if node else None,
    )
    if form.is_valid():
        with transaction.atomic():
            saved = form.save()
        messages.success(request, "资料已保存。")
        return redirect("review:resource_detail", pk=saved.pk)

    if resource:
        back_url = reverse("review:resource_detail", args=[resource.pk])
    elif node:
        back_url = reverse("review:knowledge_detail", args=[node.pk])
    else:
        back_url = reverse("review:resource_list")
    return _render_form(
        request, form, title="编辑资料" if resource else "添加资料", back_url=back_url,
        active_page="resources", subject=node if node else None,
    )


def _draft_files(draft):
    if "files" in draft:
        return draft["files"]
    return [{"source_name": draft["source_name"], "nodes": draft["nodes"], "error": ""}]


def _preview_draft(draft):
    if not draft:
        return None
    files = _draft_files(draft)
    return {
        **draft,
        "files": files,
        "success_count": sum(bool(entry["nodes"]) for entry in files),
        "node_count": sum(len(entry["nodes"]) for entry in files),
    }


def _preview_file(upload, config, mode):
    try:
        document = extract_document(upload)
        nodes = generate_document_outline(config, document) if mode == "ai" else local_outline(document)
        return {"source_name": document.name, "nodes": nodes, "error": ""}
    except (DocumentImportError, ReviewModelError) as error:
        return {"source_name": upload.name, "nodes": [], "error": str(error)}


def _import_draft(request, token):
    sessions = Session.objects.filter(session_key=request.session.session_key, expire_date__gt=timezone.now())
    saved_session = sessions.first()
    values = saved_session.get_decoded() if saved_session else {}
    draft = values.get(_IMPORT_DRAFT)
    if not token or not draft or token != draft["token"]:
        raise DocumentImportError("这份预览已失效或已导入，请重新查看。")
    groups = [
        validate_outline(entry["nodes"], limit=MAX_DOCUMENT_NODES)
        for entry in _draft_files(draft)
        if entry["nodes"] and not entry["error"]
    ]
    if not groups:
        raise DocumentImportError("这批资料里没有可导入的知识点。")
    del values[_IMPORT_DRAFT]

    with transaction.atomic():
        # Compare the persisted session so a repeated confirmation cannot import the same draft twice.
        if not sessions.filter(session_data=saved_session.session_data).update(session_data=request.session.encode(values)):
            raise DocumentImportError("这份预览已经更新，请重新查看。")

        if draft["subject_id"]:
            subject = Subject.objects.filter(pk=draft["subject_id"]).first()
            if subject is None:
                raise DocumentImportError("原来选择的科目已不可用，请重新选择。")
        else:
            subject, created = Subject.objects.get_or_create(name=draft["subject_name"])
            if not created:
                raise DocumentImportError("这个科目名称已被使用，请重新选择目标科目。")

        root_position = subject.nodes.filter(parent__isnull=True).aggregate(last=Max("position"))["last"] or 0
        tasks = []
        for nodes in groups:
            parents = []
            for position, item in enumerate(nodes):
                depth = item["depth"]
                del parents[depth:]
                node = subject.nodes.create(
                    parent=parents[-1] if depth else None,
                    title=item["title"],
                    kind=item["kind"],
                    position=position if depth else root_position,
                )
                parents.append(node)
                if node.kind == KnowledgeNode.Kind.TOPIC:
                    tasks.append(Task(knowledge_node=node, title=node.title, is_primary=True))
        Task.objects.bulk_create(tasks)

    return subject, sum(map(len, groups))


@never_cache
@require_http_methods(["GET", "POST"])
def resource_import(request):
    config = model_config()
    action = request.POST.get("action") if request.method == "POST" else None
    if action == "confirm":
        try:
            subject, node_count = _import_draft(request, request.POST.get("draft_token"))
        except DocumentImportError as error:
            messages.error(request, str(error))
            return redirect("review:resource_import")
        messages.success(request, f"已向「{subject.name}」导入 {node_count} 个节点。")
        return redirect(_tree_url(subject))
    if request.method == "POST" and action != "preview":
        return HttpResponseBadRequest("请选择有效的资料导入操作。")

    form = DocumentTreeForm(
        data=request.POST if action == "preview" else None,
        files=request.FILES if action == "preview" else None,
        initial={"subject": request.GET.get("subject")},
        ai_ready=bool(config),
    )
    failed_files = []
    if form.is_valid():
        mode = form.cleaned_data["mode"]
        entries = [_preview_file(upload, config, mode) for upload in form.cleaned_data["document"]]
        if any(entry["nodes"] for entry in entries):
            subject = form.cleaned_data["subject"]
            request.session[_IMPORT_DRAFT] = {
                "token": token_urlsafe(24),
                "subject_id": subject.pk if subject else None,
                "subject_name": subject.name if subject else form.cleaned_data["new_subject"],
                "mode": mode,
                "files": entries,
            }
            return redirect(f"{reverse('review:resource_import')}#import-preview")
        failed_files = entries
        form.add_error("document", "这批资料未能生成草稿，请查看各文件的处理结果。")

    return render(request, "review/resource_import.html", {
        "active_page": "resources",
        "form": form,
        "ai_ready": bool(config),
        "draft": _preview_draft(request.session.get(_IMPORT_DRAFT)),
        "failed_files": failed_files,
    })
