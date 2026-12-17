from collections import Counter, defaultdict
from dataclasses import dataclass
from datetime import date

from django.db.models import Prefetch
from django.utils import timezone

from .models import Exam, KnowledgeNode, Task
from .planning import expand_scope, time_conflicts


@dataclass(frozen=True)
class RoundTotal:
    number: Task.ReviewRound
    total: int
    completed: int


@dataclass(frozen=True)
class ExamCoverage:
    completed_before: int
    notes: list[str]


@dataclass
class TopicReview:
    node: KnowledgeNode
    tasks: list[Task]
    rounds: list[RoundTotal]
    coverage: ExamCoverage | None
    reasons: list[str]
    score: int

    @property
    def completed(self):
        return sum(item.completed for item in self.rounds)

    @property
    def weak(self):
        return self.node.mastery == KnowledgeNode.Mastery.SHAKY

    @property
    def assessment(self):
        if self.node.mastery == KnowledgeNode.Mastery.NEW:
            return "待评估"
        return self.node.get_mastery_display()


@dataclass(frozen=True)
class ReviewAction:
    key: str
    node: KnowledgeNode
    label: str
    reason: str
    task: Task | None = None
    round_number: Task.ReviewRound | None = None
    suggested_date: date | None = None


@dataclass
class ReviewReport:
    today: date
    exam: Exam | None
    topics: list[TopicReview]
    rounds: list[RoundTotal]
    actions: list[ReviewAction]
    outside_tasks: list[Task]

    @property
    def weaknesses(self):
        return [topic for topic in self.topics if topic.weak]

    @property
    def gaps(self):
        return [topic for topic in self.topics if topic.coverage and topic.coverage.notes]


def _round_totals(tasks):
    totals = Counter(task.review_round for task in tasks)
    completed = Counter(task.review_round for task in tasks if task.status == Task.Status.DONE)
    return [RoundTotal(number, totals[number], completed[number]) for number in Task.ReviewRound]


def _completion_timing(task, exam):
    if task.completed_at is None:
        return "uncertain"
    completed = timezone.localtime(task.completed_at)
    if completed.date() < exam.date:
        return "before"
    if completed.date() > exam.date:
        return "late"
    if exam.start_time is None:
        return "uncertain"
    return "before" if completed.time() < exam.start_time else "late"


def _schedule_timing(task, exam):
    if task.scheduled_date is None:
        return "unscheduled"
    if task.scheduled_date < exam.date:
        return "before"
    if task.scheduled_date > exam.date:
        return "late"
    if exam.start_time is None or task.end_time is None:
        return "uncertain"
    return "before" if task.end_time <= exam.start_time else "late"


def _exam_coverage(tasks, exam):
    if not tasks:
        return ExamCoverage(0, ["缺少关联这场考试的任务卡。"])

    completions = Counter(_completion_timing(task, exam) for task in tasks if task.status == Task.Status.DONE)
    schedules = Counter(_schedule_timing(task, exam) for task in tasks if task.status != Task.Status.DONE)
    notes = []
    if not completions["before"]:
        notes.append("缺少可确认的考前完成记录。")
    for count, message in (
        (schedules["before"], "张考前任务尚未完成。"),
        (schedules["unscheduled"], "张待做任务尚未排期。"),
        (schedules["late"], "张待做任务的安排跨过开考时间或排在考试之后。"),
        (schedules["uncertain"], "张同日任务需核对考试与复习时段。"),
        (completions["late"], "张任务在开考后完成。"),
        (completions["uncertain"], "张完成记录需核对时段。"),
    ):
        if count:
            notes.append(f"{count} {message}")
    return ExamCoverage(completions["before"], notes)


def _priority(node, tasks, coverage, exam, today):
    reasons = []
    score = 0
    if coverage and coverage.notes:
        reasons.append("考试范围有复习缺口")
        score += 4 if coverage.completed_before == 0 else 2
    if node.mastery == KnowledgeNode.Mastery.SHAKY:
        reasons.append("掌握状态为不牢固")
        score += 4
    elif node.mastery in (KnowledgeNode.Mastery.NEW, KnowledgeNode.Mastery.LEARNING):
        reasons.append("掌握情况待评估" if node.mastery == KnowledgeNode.Mastery.NEW else "仍在学习")
        score += 1
    if node.is_focus:
        reasons.append("已标记为重点")
        score += 2
    if node.unmet_prerequisites:
        reasons.append("有前置知识点待掌握")
        score += 1

    deadlines = [exam.date] if exam else [task.exam.date for task in tasks if task.exam_id and task.status != Task.Status.DONE]
    if reasons and any(0 <= (deadline - today).days <= 7 for deadline in deadlines):
        reasons.append("关联考试在七天内")
        score += 2
    return reasons, score


def _schedule_issues(tasks):
    scheduled = [task for task in tasks if task.status != Task.Status.DONE and task.scheduled_date]
    days = {task.scheduled_date for task in scheduled}
    by_day = defaultdict(list)
    exams_by_day = defaultdict(list)
    for task in Task.objects.filter(scheduled_date__in=days).only("pk", "title", "scheduled_date", "start_time", "end_time"):
        by_day[task.scheduled_date].append(task)
    for exam in Exam.objects.filter(date__in=days):
        exams_by_day[exam.date].append(exam)
    return {
        task.pk: time_conflicts(task, by_day[task.scheduled_date], exams_by_day[task.scheduled_date])
        for task in scheduled
    }


def _suggest_date(task, today):
    day = max(today, task.scheduled_date or today)
    if task.exam_id and day >= task.exam.date:
        return today if today < task.exam.date else None
    return day


def _review_actions(topics, tasks, exam, now):
    issues = _schedule_issues(tasks)
    today = now.date()
    exam_started = exam and (
        today > exam.date or (today == exam.date and exam.start_time is not None and now.time() >= exam.start_time)
    )
    actions = []
    for topic in topics:
        for task in topic.tasks:
            if task.status == Task.Status.DONE:
                continue
            findings = issues.get(task.pk, [])
            if findings:
                reason = " ".join(findings)
            elif task.scheduled_date and task.scheduled_date < today:
                reason = "原排期已经过，任务仍待完成。"
            elif task.scheduled_date is None and (task.exam_id or topic.weak or topic.node.is_focus):
                reason = "这张复习任务还未安排日期。"
            else:
                continue
            actions.append(ReviewAction(
                f"schedule-{task.pk}", topic.node, "调整排期" if task.scheduled_date else "安排日期",
                reason, task=task, suggested_date=_suggest_date(task, today),
            ))

        if exam_started:
            continue
        if not topic.tasks and (exam or topic.weak or topic.node.is_focus):
            next_round = Task.ReviewRound.FIRST
            reason = "当前范围没有这个知识点的任务卡。"
            label = "关联本场考试" if exam else "安排一刷"
        elif topic.weak and topic.tasks and topic.completed == len(topic.tasks):
            highest = max(task.review_round for task in topic.tasks)
            if highest >= Task.ReviewRound.THIRD:
                continue
            next_round = Task.ReviewRound(highest + 1)
            reason = "已有任务已完成，掌握状态仍标记为不牢固。"
            label = f"继续{next_round.label}"
        else:
            continue
        actions.append(ReviewAction(
            f"round-{topic.node.pk}-{next_round.value}", topic.node, label, reason,
            round_number=next_round,
        ))
    return actions


def analyze_review(*, subject=None, exam=None, now=None):
    now = timezone.localtime(now)
    queryset = KnowledgeNode.objects.filter(kind=KnowledgeNode.Kind.TOPIC).select_related("subject").prefetch_related(
        Prefetch(
            "prerequisites",
            queryset=KnowledgeNode.objects.exclude(mastery=KnowledgeNode.Mastery.MASTERED).select_related("subject"),
            to_attr="unmet_prerequisites",
        )
    ).order_by("subject__name", "position", "pk")
    if exam:
        queryset = queryset.filter(pk__in=expand_scope(exam.scope.values_list("pk", flat=True)))
    elif subject:
        queryset = queryset.filter(subject=subject)

    nodes = list(queryset)
    grouped = {node.pk: [] for node in nodes}
    tasks = Task.objects.select_related("exam", "knowledge_node__subject")
    tasks = tasks.filter(exam=exam) if exam else tasks.filter(knowledge_node_id__in=grouped)
    outside_tasks = []
    scoped_tasks = []
    for task in tasks:
        if task.knowledge_node_id in grouped:
            grouped[task.knowledge_node_id].append(task)
            scoped_tasks.append(task)
        else:
            outside_tasks.append(task)

    topics = []
    for node in nodes:
        node_tasks = grouped[node.pk]
        coverage = _exam_coverage(node_tasks, exam) if exam else None
        reasons, score = _priority(node, node_tasks, coverage, exam, now.date())
        topics.append(TopicReview(node, node_tasks, _round_totals(node_tasks), coverage, reasons, score))
    topics.sort(key=lambda topic: -topic.score)

    return ReviewReport(
        now.date(), exam, topics, _round_totals(scoped_tasks), _review_actions(topics, scoped_tasks, exam, now), outside_tasks,
    )
