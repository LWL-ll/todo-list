from calendar import Calendar, monthrange
from collections import defaultdict
from dataclasses import dataclass
from datetime import date, time, timedelta

from django.db.models import F
from django.utils import timezone

from .models import KnowledgeNode, Task


@dataclass(frozen=True)
class Month:
    first: date
    last: date
    previous: date | None
    following: date | None
    weeks: list[list[date | None]]


def calendar_month(day):
    first = day.replace(day=1)
    last = day.replace(day=monthrange(day.year, day.month)[1])
    dates = [
        date(year, month, number) if 1 <= year <= 9999 else None
        for year, month, number, _ in Calendar().itermonthdays4(day.year, day.month)
    ]
    return Month(
        first,
        last,
        (first - timedelta(days=1)).replace(day=1) if first > date.min else None,
        last + timedelta(days=1) if last < date.max else None,
        [dates[index:index + 7] for index in range(0, len(dates), 7)],
    )


def inbox_tasks():
    return (
        Task.objects.filter(scheduled_date__isnull=True)
        .exclude(status=Task.Status.DONE)
        .select_related("knowledge_node__subject")
    )


def scheduled_tasks(first, last):
    return (
        Task.objects.filter(scheduled_date__range=(first, last))
        .select_related("knowledge_node__subject", "exam")
        .order_by("scheduled_date", F("start_time").asc(nulls_last=True), "-priority", "pk")
    )


def time_conflicts(task, day_tasks, day_exams):
    issues = []
    if task.start_time is not None:
        for other in day_tasks:
            if other.pk != task.pk and other.start_time is not None and (
                task.start_time < other.end_time and other.start_time < task.end_time
            ):
                issues.append(f"与任务「{other.title}」的 {other.start_time:%H:%M}–{other.end_time:%H:%M} 重叠。")
        for exam in day_exams:
            if exam.start_time is not None and task.start_time < exam.end_time and exam.start_time < task.end_time:
                issues.append(f"占用了考试「{exam.title}」的 {exam.start_time:%H:%M}–{exam.end_time:%H:%M}。")

    if task.exam_id:
        exam = task.exam
        after_exam = task.scheduled_date > exam.date or (
            task.scheduled_date == exam.date
            and task.start_time is not None
            and exam.end_time is not None
            and task.start_time >= exam.end_time
        )
        if after_exam:
            issues.append(f"安排在关联考试「{exam.title}」（{exam.date:%Y-%m-%d}）之后。")
    return issues


def quadrant_tasks(tasks):
    groups = {
        (True, True): {"name": "重要且紧急", "tone": "peach", "tasks": []},
        (True, False): {"name": "重要不紧急", "tone": "lavender", "tasks": []},
        (False, True): {"name": "紧急不重要", "tone": "yellow", "tasks": []},
        (False, False): {"name": "不重要不紧急", "tone": "mint", "tasks": []},
    }
    for task in tasks:
        groups[task.is_important, task.is_urgent]["tasks"].append(task)
    return list(groups.values())


def _knowledge_children():
    children = defaultdict(list)
    for node_id, parent_id in KnowledgeNode.objects.values_list("pk", "parent_id"):
        children[parent_id].append(node_id)
    return children


def expand_scope(node_ids, children=None):
    pending = list(node_ids)
    if pending and children is None:
        children = _knowledge_children()
    scope = set()
    while pending:
        node_id = pending.pop()
        if node_id not in scope:
            scope.add(node_id)
            pending.extend(children.get(node_id, ()))
    return scope


def phase_tasks(phases):
    if not phases:
        return []

    children = _knowledge_children()
    tasks = list(scheduled_tasks(min(phase.start_date for phase in phases), max(phase.end_date for phase in phases)))
    summaries = []
    for phase in phases:
        scope = expand_scope((node.pk for node in phase.scope.all()), children)

        matched = [
            task for task in tasks
            if phase.start_date <= task.scheduled_date <= phase.end_date
            and (not scope or task.knowledge_node_id in scope)
        ]
        summaries.append({
            "phase": phase,
            "tasks": matched,
            "completed": sum(task.status == Task.Status.DONE for task in matched),
        })
    return summaries


def task_timeline(planned, completed):
    days = defaultdict(list)
    for task in planned:
        days[task.scheduled_date].append({"task": task, "time": task.start_time, "kind": "安排"})
    for task in completed:
        completed_at = timezone.localtime(task.completed_at)
        days[completed_at.date()].append({"task": task, "time": completed_at.time(), "kind": "完成"})

    return [
        (day, sorted(entries, key=lambda entry: (entry["time"] is None, entry["time"] or time.min)))
        for day, entries in sorted(days.items())
    ]
