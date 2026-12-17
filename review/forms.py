from collections import defaultdict
from django import forms

from .document_import import MAX_BATCH_BYTES, MAX_FILE_BYTES, MAX_FILES, MAX_TEXT_CHARS, SUPPORTED_EXTENSIONS
from .models import Exam, KnowledgeNode, ReviewPhase, StudyResource, Subject, Task


_DATE_INPUT = forms.DateInput(format="%Y-%m-%d", attrs={"type": "date"})
_TIME_INPUT = forms.TimeInput(format="%H:%M", attrs={"type": "time"})


def _scope_field(label, help_text):
    return forms.ModelMultipleChoiceField(
        queryset=KnowledgeNode.objects.select_related("subject").order_by("subject__name", "position", "pk"),
        required=False,
        label=label,
        help_text=help_text,
        widget=forms.SelectMultiple(attrs={"size": 5}),
    )


class SubjectForm(forms.ModelForm):
    class Meta:
        model = Subject
        fields = ("name",)
        widgets = {"name": forms.TextInput(attrs={"placeholder": "例如：操作系统", "autofocus": True})}
        error_messages = {"name": {"unique": "这个科目已经存在。"}}


class KnowledgeNodeForm(forms.ModelForm):
    class Meta:
        model = KnowledgeNode
        fields = ("title", "kind", "parent", "position", "mastery", "is_focus", "prerequisites")
        widgets = {"prerequisites": forms.SelectMultiple(attrs={"size": 5})}
        help_texts = {
            "parent": "留空时放在科目的顶层。",
            "position": "同级节点按数字从小到大排列。",
            "is_focus": "重点知识点的任务卡按两倍权重计入章节和科目进度。",
            "prerequisites": "可选多个。使用键盘时，可按住 Ctrl 或 ⌘ 选择。",
        }

    def __init__(self, *args, subject, **kwargs):
        super().__init__(*args, **kwargs)
        self.instance.subject = subject
        choices = KnowledgeNode.objects.select_related("subject").exclude(pk=self.instance.pk)
        self.fields["parent"].queryset = choices.filter(subject=subject)
        self.fields["parent"].empty_label = "科目顶层"
        self.fields["prerequisites"].queryset = choices.order_by("subject__name", "position", "pk")

    def clean_prerequisites(self):
        prerequisites = self.cleaned_data["prerequisites"]
        if not self.instance.pk:
            return prerequisites

        edges = defaultdict(list)
        for node_id, prerequisite_id in KnowledgeNode.prerequisites.through.objects.values_list(
            "from_knowledgenode_id", "to_knowledgenode_id"
        ):
            edges[node_id].append(prerequisite_id)

        pending = [node.pk for node in prerequisites]
        seen = set()
        while pending:
            node_id = pending.pop()
            if node_id == self.instance.pk:
                raise forms.ValidationError("这组前置知识点会形成循环依赖。")
            if node_id not in seen:
                seen.add(node_id)
                pending.extend(edges[node_id])

        return prerequisites


class KnowledgeMapForm(forms.Form):
    action = forms.ChoiceField(
        choices=[
            ("create", "添加"), ("rename", "重命名"), ("move", "移动"),
            ("delete", "删除"), ("set_task_done", "更新待办"),
        ],
        error_messages={"required": "请选择编辑操作。", "invalid_choice": "不支持此编辑操作。"},
    )
    title = forms.CharField(required=False, max_length=KnowledgeNode._meta.get_field("title").max_length)
    node_id = forms.IntegerField(required=False, min_value=1, max_value=2**63 - 1)
    parent_id = forms.IntegerField(required=False, min_value=1, max_value=2**63 - 1)
    target_id = forms.IntegerField(required=False, min_value=1, max_value=2**63 - 1)
    placement = forms.ChoiceField(
        required=False, choices=[("inside", "下级"), ("before", "前面"), ("after", "后面")],
        error_messages={"invalid_choice": "请选择有效的移动位置。"},
    )

    def clean(self):
        cleaned = super().clean()
        action = cleaned.get("action")
        if action in {"create", "rename"} and "title" in cleaned:
            if not cleaned["title"] or not isinstance(self.data.get("title"), str):
                self.add_error("title", "请输入节点名称。")
        if action in {"rename", "move", "delete", "set_task_done"} and "node_id" in cleaned and cleaned["node_id"] is None:
            self.add_error("node_id", "请选择要编辑的节点。")
        if action == "set_task_done":
            done = self.data.get("done")
            if isinstance(done, bool):
                cleaned["done"] = done
            else:
                raise forms.ValidationError("请选择有效的完成状态。")
        if action == "move" and "placement" in cleaned:
            placement = cleaned["placement"]
            if not placement or (placement != "inside" and cleaned.get("target_id") is None):
                self.add_error("placement", "请选择有效的移动位置。")
        return cleaned


class TaskForm(forms.ModelForm):
    class Meta:
        model = Task
        fields = (
            "title", "description", "knowledge_node", "exam", "review_round", "status", "priority", "is_important", "is_urgent",
        )
        widgets = {"description": forms.Textarea(attrs={"rows": 4})}

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        self.fields["knowledge_node"].queryset = KnowledgeNode.objects.select_related("subject").order_by(
            "subject__name", "position", "pk"
        )
        self.fields["knowledge_node"].empty_label = "暂不关联"
        if self.instance.is_primary and self.instance.knowledge_node_id:
            self.fields["knowledge_node"].disabled = True
            self.fields["knowledge_node"].help_text = "这张待办卡对应当前知识点。"
        self.fields["exam"].empty_label = "暂不关联"
        self.fields["review_round"].required = False

    def clean_review_round(self):
        return self.cleaned_data["review_round"] or self.instance.review_round

    def clean_knowledge_node(self):
        node = self.cleaned_data["knowledge_node"]
        if (
            node and node.kind == KnowledgeNode.Kind.TOPIC and node.pk != self.instance.knowledge_node_id
            and node.tasks.filter(is_primary=True).exists()
        ):
            raise forms.ValidationError("这个知识点已有待办，请在脑图或知识点详情中编辑原任务卡。")
        return node


class ExamForm(forms.ModelForm):
    scope = _scope_field("考试范围", "选中章节会纳入下级知识点。可使用 Ctrl 或 ⌘ 选择多项。")

    class Meta:
        model = Exam
        fields = ("title", "date", "start_time", "end_time", "scope")
        widgets = {"date": _DATE_INPUT, "start_time": _TIME_INPUT, "end_time": _TIME_INPUT}
        help_texts = {"start_time": "时段可留空，也可同时填写开始和结束时间。"}


class ReviewPhaseForm(forms.ModelForm):
    scope = _scope_field("目标知识点", "选中章节会纳入下级知识点。留空时显示阶段日期内的全部任务。")

    class Meta:
        model = ReviewPhase
        fields = ("title", "start_date", "end_date", "scope")
        widgets = {"start_date": _DATE_INPUT, "end_date": _DATE_INPUT}


class TaskScheduleForm(forms.ModelForm):
    class Meta:
        model = Task
        fields = ("scheduled_date", "start_time", "end_time")
        widgets = {"scheduled_date": _DATE_INPUT, "start_time": _TIME_INPUT, "end_time": _TIME_INPUT}
        help_texts = {"start_time": "可以只安排日期。填写时段时，请同时填写开始和结束时间。"}

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        self.fields["scheduled_date"].required = True


class StudyResourceForm(forms.ModelForm):
    knowledge_nodes = _scope_field("关联知识点", "一份资料可关联多个知识点。可使用 Ctrl 或 ⌘ 选择多项。")

    class Meta:
        model = StudyResource
        fields = ("title", "kind", "url", "page_start", "page_end", "body", "knowledge_nodes")
        widgets = {"body": forms.Textarea(attrs={"rows": 7})}
        help_texts = {
            "url": "课件和题库需填写网页链接。教材可附电子版，笔记也可以使用链接。",
            "page_start": "教材请填写起始页。只关联一页时，结束页留空即可。",
            "body": "可在这里填写站内笔记正文。",
        }


class DocumentBatchInput(forms.FileInput):
    allow_multiple_selected = True


class DocumentBatchField(forms.FileField):
    def clean(self, data, initial=None):
        if not data:
            raise forms.ValidationError("请选择至少一份资料。", code="required")
        files = data if isinstance(data, (list, tuple)) else [data]
        if len(files) > MAX_FILES:
            raise forms.ValidationError(f"一次最多上传 {MAX_FILES} 份资料。")
        if sum(file.size for file in files) > MAX_BATCH_BYTES:
            raise forms.ValidationError(f"一批资料合计不能超过 {MAX_BATCH_BYTES // 1024**2} MB。")
        clean_file = super().clean
        return [clean_file(file) for file in files]


class DocumentTreeForm(forms.Form):
    document = DocumentBatchField(
        label="上传资料",
        allow_empty_file=True,
        help_text=(
            f"支持有文字层的 PDF、DOCX、PPTX、TXT 和 Markdown。"
            f"每份最多 {MAX_FILE_BYTES // 1024**2} MB，可多选 {MAX_FILES} 份，合计不超过 {MAX_BATCH_BYTES // 1024**2} MB。"
            f"每份最多提取 {MAX_TEXT_CHARS:,} 个正文字符。"
        ),
        widget=DocumentBatchInput(attrs={"accept": ",".join(sorted(SUPPORTED_EXTENSIONS))}),
    )
    subject = forms.ModelChoiceField(
        queryset=Subject.objects.all(), label="现有科目", empty_label="请选择科目", required=False,
    )
    new_subject = forms.CharField(label="新科目名称", max_length=80, required=False)
    mode = forms.ChoiceField(
        label="生成方式",
        choices=(("local", "本地提取标题和层级"), ("ai", "用 AI 提炼知识点")),
        initial="local",
    )

    def __init__(self, *args, ai_ready=False, **kwargs):
        super().__init__(*args, **kwargs)
        if not ai_ready:
            self.fields["mode"].choices = (("local", "本地提取标题和层级"),)

    def clean(self):
        data = super().clean()
        if "subject" in self.errors or "new_subject" in self.errors:
            return data
        subject, name = data.get("subject"), data.get("new_subject")
        if subject and name:
            self.add_error("new_subject", "请选择现有科目或填写新科目名称，两项选一项。")
        elif not subject and not name:
            self.add_error("subject", "请选择现有科目，或在下方填写新科目名称。")
        elif name and Subject.objects.filter(name=name).exists():
            self.add_error("new_subject", "这个科目已经存在，请在现有科目里选择。")
        return data
