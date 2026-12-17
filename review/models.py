from django.core.exceptions import ValidationError
from django.core.validators import MinValueValidator, URLValidator
from django.db import models, transaction
from django.utils import timezone


_NO_TIME_SLOT = models.Q(start_time__isnull=True, end_time__isnull=True)
_VALID_TIME_SLOT = models.Q(
    start_time__isnull=False, end_time__isnull=False, start_time__lt=models.F("end_time")
)


class Subject(models.Model):
    name = models.CharField("科目名称", max_length=80, unique=True)

    class Meta:
        ordering = ("name", "pk")

    def __str__(self):
        return self.name


class KnowledgeNode(models.Model):
    class Kind(models.TextChoices):
        CHAPTER = "chapter", "章节"
        TOPIC = "topic", "知识点"

    class Mastery(models.TextChoices):
        NEW = "new", "未学习"
        LEARNING = "learning", "学习中"
        SHAKY = "shaky", "不牢固"
        MASTERED = "mastered", "已掌握"

    subject = models.ForeignKey(Subject, on_delete=models.CASCADE, related_name="nodes")
    parent = models.ForeignKey(
        "self",
        verbose_name="上级节点",
        null=True,
        blank=True,
        on_delete=models.CASCADE,
        related_name="children",
    )
    title = models.CharField("名称", max_length=120)
    kind = models.CharField("类型", max_length=12, choices=Kind, default=Kind.TOPIC)
    position = models.PositiveIntegerField("排序", default=0)
    mastery = models.CharField(
        "掌握状态",
        max_length=12,
        choices=Mastery,
        default=Mastery.NEW,
    )
    is_focus = models.BooleanField("标记为重点", default=False)
    prerequisites = models.ManyToManyField(
        "self",
        verbose_name="前置知识点",
        symmetrical=False,
        blank=True,
        related_name="dependents",
    )

    class Meta:
        ordering = ("position", "pk")

    def clean(self):
        super().clean()
        if self.parent_id is None:
            return

        parents = dict(
            KnowledgeNode.objects.filter(subject_id=self.subject_id).values_list("pk", "parent_id")
        )
        ancestor_id = self.parent_id
        seen = {self.pk}
        while ancestor_id is not None:
            if ancestor_id in seen:
                raise ValidationError({"parent": "上级节点不能形成循环层级。"})
            if ancestor_id not in parents:
                raise ValidationError({"parent": "请选择同一科目内的上级节点。"})
            seen.add(ancestor_id)
            ancestor_id = parents[ancestor_id]

    def __str__(self):
        return f"{self.subject.name} · {self.title}"


class Exam(models.Model):
    title = models.CharField("考试名称", max_length=120)
    date = models.DateField("考试日期", db_index=True)
    start_time = models.TimeField("开始时间", blank=True, null=True)
    end_time = models.TimeField("结束时间", blank=True, null=True)
    scope = models.ManyToManyField(KnowledgeNode, verbose_name="考试范围", blank=True, related_name="exams")

    class Meta:
        ordering = ("date", "start_time", "pk")
        constraints = [
            models.CheckConstraint(
                condition=_NO_TIME_SLOT | _VALID_TIME_SLOT,
                name="review_exam_valid_slot",
                violation_error_message="请填写完整考试时段，结束时间应晚于开始时间。",
            ),
        ]

    def __str__(self):
        return self.title


class ReviewPhase(models.Model):
    title = models.CharField("阶段名称", max_length=120)
    start_date = models.DateField("开始日期")
    end_date = models.DateField("结束日期")
    scope = models.ManyToManyField(KnowledgeNode, verbose_name="目标知识点", blank=True, related_name="review_phases")

    class Meta:
        ordering = ("start_date", "pk")
        constraints = [
            models.CheckConstraint(
                condition=models.Q(start_date__lte=models.F("end_date")),
                name="review_phase_valid_range",
                violation_error_message="阶段的结束日期应与开始日期相同或更晚。",
            ),
        ]

    def __str__(self):
        return self.title


class Task(models.Model):
    class Status(models.TextChoices):
        PENDING = "pending", "未开始"
        IN_PROGRESS = "in_progress", "进行中"
        DONE = "done", "已完成"
        RESCHEDULE = "reschedule", "待重新安排"

    class Priority(models.IntegerChoices):
        HIGH = 3, "高"
        NORMAL = 2, "中"
        LOW = 1, "低"

    class ReviewRound(models.IntegerChoices):
        FIRST = 1, "一刷"
        SECOND = 2, "二刷"
        THIRD = 3, "三刷"

    title = models.CharField("任务名称", max_length=160)
    description = models.TextField("任务内容", blank=True)
    knowledge_node = models.ForeignKey(
        KnowledgeNode,
        verbose_name="关联知识点",
        null=True,
        blank=True,
        on_delete=models.SET_NULL,
        related_name="tasks",
    )
    is_primary = models.BooleanField("知识点主任务", default=False, editable=False)
    status = models.CharField("任务状态", max_length=16, choices=Status, default=Status.PENDING)
    priority = models.PositiveSmallIntegerField("优先级", choices=Priority, default=Priority.NORMAL)
    review_round = models.PositiveSmallIntegerField("复习轮次", choices=ReviewRound, default=ReviewRound.FIRST)
    completed_at = models.DateTimeField("完成时间", null=True, blank=True, editable=False)
    scheduled_date = models.DateField("安排日期", null=True, blank=True, db_index=True)
    start_time = models.TimeField("开始时间", null=True, blank=True)
    end_time = models.TimeField("结束时间", null=True, blank=True)
    is_important = models.BooleanField("重要", default=False)
    is_urgent = models.BooleanField("紧急", default=False)
    exam = models.ForeignKey(Exam, verbose_name="关联考试", null=True, blank=True, on_delete=models.SET_NULL)

    class Meta:
        ordering = ("-priority", "-pk")
        constraints = [
            models.CheckConstraint(
                condition=_NO_TIME_SLOT | (models.Q(scheduled_date__isnull=False) & _VALID_TIME_SLOT),
                name="review_task_valid_slot",
                violation_error_message="请填写日期和完整时段，结束时间应晚于开始时间。",
            ),
            models.CheckConstraint(condition=models.Q(review_round__in=(1, 2, 3)), name="review_task_valid_round"),
            models.UniqueConstraint(
                fields=("knowledge_node",),
                condition=models.Q(is_primary=True, knowledge_node__isnull=False),
                name="review_task_one_primary_per_node",
            ),
        ]

    @classmethod
    def ensure_for_topic(cls, node):
        if node.kind != KnowledgeNode.Kind.TOPIC:
            return None

        with transaction.atomic():
            node = KnowledgeNode.objects.select_for_update().get(pk=node.pk)
            if node.kind != KnowledgeNode.Kind.TOPIC:
                return None

            tasks = cls.objects.filter(knowledge_node=node).order_by("pk")
            primary = tasks.filter(is_primary=True).first()
            if primary is not None:
                return primary

            primary = tasks.exclude(status=cls.Status.DONE).first() or tasks.first()
            if primary is None:
                return tasks.create(title=node.title, is_primary=True, knowledge_node=node)

            primary.is_primary = True
            primary.save(update_fields={"is_primary"})
            return primary

    def save(self, **kwargs):
        update_fields = kwargs.get("update_fields")
        if update_fields is None or "status" in update_fields:
            if self.status == self.Status.DONE:
                if self.completed_at is None:
                    self.completed_at = timezone.now()
            else:
                self.completed_at = None
            if update_fields is not None:
                kwargs["update_fields"] = set(update_fields) | {"completed_at"}
        return super().save(**kwargs)

    def __str__(self):
        return self.title


class StudyResource(models.Model):
    class Kind(models.TextChoices):
        SLIDES = "slides", "课件"
        TEXTBOOK = "textbook", "教材"
        NOTE = "note", "笔记"
        QUESTION_BANK = "questions", "题库"

    title = models.CharField("资料名称", max_length=160)
    kind = models.CharField("资料类型", max_length=12, choices=Kind)
    url = models.URLField("资料链接", max_length=1000, blank=True, validators=[URLValidator(schemes=["https", "http"])])
    page_start = models.PositiveIntegerField("起始页", null=True, blank=True, validators=[MinValueValidator(1)])
    page_end = models.PositiveIntegerField("结束页", null=True, blank=True, validators=[MinValueValidator(1)])
    body = models.TextField("笔记正文", blank=True)
    knowledge_nodes = models.ManyToManyField(
        KnowledgeNode, verbose_name="关联知识点", related_name="resources", blank=True,
    )

    class Meta:
        ordering = ("title", "pk")

    @property
    def page_label(self):
        if self.page_start is None:
            return ""
        if self.page_end and self.page_end != self.page_start:
            return f"第 {self.page_start}–{self.page_end} 页"
        return f"第 {self.page_start} 页"

    def clean(self):
        super().clean()
        errors = {}
        if self.kind in (self.Kind.SLIDES, self.Kind.QUESTION_BANK) and not self.url:
            errors["url"] = "请填写可以打开的课件或题库链接。"
        if self.kind == self.Kind.NOTE and not ((self.body or "").strip() or self.url):
            errors["body"] = "请填写笔记正文或笔记链接。"
        if self.kind == self.Kind.TEXTBOOK and self.page_start is None:
            errors["page_start"] = "请填写教材起始页。"
        if self.page_end is not None and (self.page_start is None or self.page_end < self.page_start):
            errors["page_end"] = "结束页应大于或等于起始页。"
        if errors:
            raise ValidationError(errors)

    def __str__(self):
        return self.title
