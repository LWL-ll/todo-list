from urllib.parse import urlencode

from django.http import HttpResponseBadRequest
from django.shortcuts import render
from django.urls import reverse
from django.views.decorators.http import require_http_methods

from .ai_client import ReviewModelError, generate_advice, model_config
from .analysis import analyze_review
from .models import Exam, Subject


_MODEL_TOPIC_LIMIT = 24


def _action_url(action, exam):
    if action.task:
        path = reverse("review:schedule_task", args=[action.task.pk])
        if action.suggested_date:
            return f"{path}?{urlencode({'suggested_date': action.suggested_date.isoformat()})}"
        return path

    path = reverse("review:create_linked_task", args=[action.node.pk])
    params = {"round": action.round_number.value}
    if exam:
        params["exam"] = exam.pk
    return f"{path}?{urlencode(params)}"


def _model_snapshot(report):
    topics = report.topics[:_MODEL_TOPIC_LIMIT]
    topic_ids = {topic.node.pk for topic in topics}
    return {
        "date": report.today.isoformat(),
        "exam_date": report.exam.date.isoformat() if report.exam else None,
        "scope_topic_count": len(report.topics),
        "known_weak_count": len(report.weaknesses),
        "exam_gap_count": len(report.gaps) if report.exam else None,
        "topics": [
            {
                "id": topic.node.pk,
                "name": topic.node.title,
                "mastery": topic.assessment,
                "focus": topic.node.is_focus,
                "prerequisites_to_review": len(topic.node.unmet_prerequisites),
                "rounds": [{"round": row.number.value, "done": row.completed, "total": row.total} for row in topic.rounds],
                "completed_before_exam": topic.coverage.completed_before if topic.coverage else None,
                "exam_gaps": topic.coverage.notes if topic.coverage else [],
                "priority_reasons": topic.reasons,
            }
            for topic in topics
        ],
        "actions": [
            {"id": action.key, "topic_id": action.node.pk, "label": action.label,
             "date": action.suggested_date.isoformat() if action.suggested_date else None}
            for action in report.actions if action.node.pk in topic_ids
        ][:2 * _MODEL_TOPIC_LIMIT],
    }


@require_http_methods(["GET", "POST"])
def ai_review(request):
    subjects = {f"subject:{subject.pk}": subject for subject in Subject.objects.all()}
    exams = {f"exam:{exam.pk}": exam for exam in Exam.objects.all()}
    scope = request.POST.get("scope") if request.method == "POST" else request.GET.get("scope", "all")
    if scope != "all" and scope not in subjects and scope not in exams:
        return HttpResponseBadRequest("请选择有效的分析范围。")
    if request.method == "POST" and request.POST.get("action") != "generate":
        return HttpResponseBadRequest("请选择有效的复习分析操作。")

    subject = subjects.get(scope)
    exam = exams.get(scope)
    report = analyze_review(subject=subject, exam=exam)
    actions = {action.key: {"item": action, "url": _action_url(action, exam)} for action in report.actions}
    config = model_config()
    advice = None
    model_message = ""

    if request.method == "POST":
        if not config:
            model_message = "设置 DEEPSEEK_API_KEY 后可使用 DeepSeek 生成建议。"
        elif not report.topics:
            model_message = "请先在当前范围添加知识点。"
        else:
            try:
                advice = generate_advice(config, _model_snapshot(report))
            except ReviewModelError as error:
                model_message = str(error)

    if advice:
        topics_by_id = {topic.node.pk: topic.node for topic in report.topics}
        for item in advice["recommendations"]:
            item["node"] = topics_by_id[item["topic_id"]]
            item["action"] = actions.get(item["action_id"])

    return render(request, "review/ai_review.html", {
        "active_page": "ai_review",
        "scope": scope,
        "scope_name": str(exam or subject or "全部科目"),
        "subjects": subjects.items(),
        "exams": exams.items(),
        "report": report,
        "priority": [topic for topic in report.topics if topic.score][:6],
        "actions": list(actions.values()),
        "model_ready": bool(config),
        "model_topic_count": min(len(report.topics), _MODEL_TOPIC_LIMIT),
        "model_message": model_message,
        "advice": advice,
    })
