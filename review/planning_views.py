from collections import defaultdict
from datetime import date, timedelta

from django.contrib import messages
from django.core import signing
from django.db import transaction
from django.http import HttpResponseBadRequest
from django.shortcuts import get_object_or_404, redirect, render
from django.urls import reverse
from django.utils import timezone
from django.views.decorators.http import require_http_methods, require_POST

from .forms import ExamForm, ReviewPhaseForm, TaskScheduleForm
from .models import Exam, ReviewPhase, Task
from .planning import (
    calendar_month,
    inbox_tasks,
    phase_tasks,
    quadrant_tasks,
    scheduled_tasks,
    task_timeline,
    time_conflicts,
)
from .views import _render_form, update_task_status


_CONFIRMATION_SALT = "review.planning.conflicts"


def _date_or(value, fallback):
    try:
        return date.fromisoformat(value or "")
    except ValueError:
        return fallback


def _planning_url(day):
    return f"{reverse('review:planning')}?date={day.isoformat()}"


def planning(request):
    today = timezone.localdate()
    selected = _date_or(request.GET.get("date"), today)
    month = calendar_month(selected)
    visible_days = [day for week in month.weeks for day in week if day is not None]
    tasks = list(scheduled_tasks(visible_days[0], visible_days[-1]))
    exams = list(
        Exam.objects.filter(date__range=(visible_days[0], visible_days[-1])).prefetch_related("scope__subject")
    )
    tasks_by_day = defaultdict(list)
    exams_by_day = defaultdict(list)
    for task in tasks:
        tasks_by_day[task.scheduled_date].append(task)
    for exam in exams:
        exams_by_day[exam.date].append(exam)

    weeks = [
        [{"day": day, "tasks": tasks_by_day.get(day, []), "exams": exams_by_day.get(day, [])} for day in week]
        for week in month.weeks
    ]
    day_tasks, day_exams = tasks_by_day[selected], exams_by_day[selected]
    conflicts = []
    for task in day_tasks:
        issues = time_conflicts(task, day_tasks, day_exams)
        if issues:
            conflicts.append((task, issues))

    month_task_count = sum(1 for task in tasks if month.first <= task.scheduled_date <= month.last)
    phases = list(
        ReviewPhase.objects.filter(start_date__lte=month.last, end_date__gte=month.first).prefetch_related("scope__subject")
    )
    open_tasks = Task.objects.exclude(status=Task.Status.DONE)
    return render(request, "review/planning.html", {
        "active_page": "planning",
        "month": month,
        "weeks": weeks,
        "selected": selected,
        "today": today,
        "day_tasks": day_tasks,
        "day_exams": day_exams,
        "day_conflicts": conflicts,
        "inbox": list(inbox_tasks()),
        "quadrants": quadrant_tasks(open_tasks),
        "phases": phase_tasks(phases),
        "month_task_count": month_task_count,
    })


def learning_timeline(request):
    today = timezone.localdate()
    selected = _date_or(request.GET.get("date"), today)
    month_view = request.GET.get("view") == "month"
    if month_view:
        month = calendar_month(selected)
        first, last = month.first, month.last
        previous, following = month.previous, month.following
    else:
        first = last = selected
        previous = selected - timedelta(days=1) if selected > date.min else None
        following = selected + timedelta(days=1) if selected < date.max else None

    planned = scheduled_tasks(first, last)
    completed = Task.objects.filter(completed_at__date__range=(first, last))
    return render(request, "review/timeline.html", {
        "active_page": "timeline",
        "selected": selected,
        "today": today,
        "previous": previous,
        "following": following,
        "month_view": month_view,
        "timeline": task_timeline(planned, completed),
    })


def task_inbox(request):
    return render(request, "review/inbox.html", {
        "active_page": "planning",
        "inbox": list(inbox_tasks()),
        "selected": _date_or(request.GET.get("date"), timezone.localdate()),
    })


@require_POST
def planner_task_status(request, pk):
    response = update_task_status(request, pk)
    if response.status_code == 302:
        return redirect(_planning_url(_date_or(request.POST.get("return_date"), timezone.localdate())))
    return response


def _render_schedule(request, task, form, return_day, had_schedule, issues=(), confirmation=""):
    return render(request, "review/schedule_form.html", {
        "active_page": "planning",
        "task": task,
        "form": form,
        "return_day": return_day,
        "back_url": _planning_url(return_day),
        "had_schedule": had_schedule,
        "issues": issues,
        "confirmation": confirmation,
    })


def _confirmed(token, proposal):
    if token:
        try:
            return signing.loads(token, salt=_CONFIRMATION_SALT) == proposal
        except signing.BadSignature:
            pass
    return False


@require_http_methods(["GET", "POST"])
def schedule_task(request, pk):
    queryset = Task.objects.select_related("exam", "knowledge_node__subject")
    today = timezone.localdate()
    if request.method == "GET":
        task = get_object_or_404(queryset, pk=pk)
        return_day = _date_or(request.GET.get("date"), task.scheduled_date or today)
        initial = {"scheduled_date": task.scheduled_date or return_day}
        suggested_date = _date_or(request.GET.get("suggested_date"), None)
        if suggested_date is not None:
            initial.update(scheduled_date=suggested_date, start_time=None, end_time=None)
        form = TaskScheduleForm(instance=task, initial=initial)
        return _render_schedule(request, task, form, return_day, task.scheduled_date is not None)

    with transaction.atomic():
        task = get_object_or_404(queryset, pk=pk)
        had_schedule = task.scheduled_date is not None
        return_day = _date_or(request.POST.get("return_date"), task.scheduled_date or today)
        action = request.POST.get("action", "schedule")
        fields = {"scheduled_date", "start_time", "end_time"}
        if action == "clear":
            task.scheduled_date = task.start_time = task.end_time = None
            if task.status != Task.Status.DONE:
                task.status = Task.Status.RESCHEDULE
                fields.add("status")
            task.save(update_fields=fields)
            messages.success(request, "排期已清除。")
            return redirect(_planning_url(return_day))

        if action == "drop":
            form_data = {
                "scheduled_date": request.POST.get("scheduled_date"),
                "start_time": task.start_time,
                "end_time": task.end_time,
            }
        elif action == "schedule":
            form_data = request.POST
        else:
            return HttpResponseBadRequest("请选择有效的排期操作。")

        form = TaskScheduleForm(form_data, instance=task)
        if not form.is_valid():
            return _render_schedule(request, task, form, return_day, had_schedule)

        task = form.save(commit=False)
        day = task.scheduled_date
        issues = time_conflicts(task, scheduled_tasks(day, day), Exam.objects.filter(date=day))
        if issues:
            proposal = [task.pk, day.isoformat(), str(task.start_time), str(task.end_time), issues]
            if not _confirmed(request.POST.get("confirmation"), proposal):
                token = signing.dumps(proposal, salt=_CONFIRMATION_SALT)
                return _render_schedule(request, task, form, return_day, had_schedule, issues, token)

        if task.status == Task.Status.RESCHEDULE:
            task.status = Task.Status.PENDING
            fields.add("status")
        task.save(update_fields=fields)

    messages.success(request, "任务排期已保存。")
    return redirect(_planning_url(day))


@require_http_methods(["GET", "POST"])
def edit_exam(request, pk=None):
    exam = get_object_or_404(Exam, pk=pk) if pk is not None else None
    selected = _date_or(request.GET.get("date"), exam.date if exam else timezone.localdate())
    initial = {"date": selected} if exam is None else None
    form = ExamForm(request.POST if request.method == "POST" else None, instance=exam, initial=initial)
    if form.is_valid():
        saved = form.save()
        messages.success(request, "考试已保存。")
        return redirect(_planning_url(saved.date))
    return _render_form(
        request, form, title="编辑考试" if exam else "添加考试", back_url=_planning_url(selected), active_page="planning"
    )


@require_http_methods(["GET", "POST"])
def edit_phase(request, pk=None):
    phase = get_object_or_404(ReviewPhase, pk=pk) if pk is not None else None
    selected = _date_or(request.GET.get("date"), phase.start_date if phase else timezone.localdate())
    initial = {"start_date": selected, "end_date": selected} if phase is None else None
    form = ReviewPhaseForm(request.POST if request.method == "POST" else None, instance=phase, initial=initial)
    if form.is_valid():
        saved = form.save()
        messages.success(request, "阶段计划已保存。")
        return redirect(f"{_planning_url(saved.start_date)}#phases")
    return _render_form(
        request, form, title="编辑阶段计划" if phase else "添加阶段计划", back_url=_planning_url(selected), active_page="planning"
    )
