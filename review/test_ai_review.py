import json
from datetime import UTC, date, datetime, time, timedelta
from io import BytesIO
from unittest.mock import patch
from zoneinfo import ZoneInfo

from django.test import TestCase
from django.urls import reverse
from django.utils import timezone

from .analysis import analyze_review
from .models import Exam, KnowledgeNode, Subject, Task


class ReviewAnalysisTests(TestCase):
    def setUp(self):
        self.subject = Subject.objects.create(name="操作系统")
        self.chapter = self.subject.nodes.create(title="内存管理", kind=KnowledgeNode.Kind.CHAPTER)
        self.focus = self.subject.nodes.create(
            title="分页", parent=self.chapter, is_focus=True, mastery=KnowledgeNode.Mastery.SHAKY,
        )
        self.other = self.subject.nodes.create(title="分段", parent=self.chapter)
        self.outside = self.subject.nodes.create(title="进程")
        self.day = date(2026, 12, 20)
        self.tz = ZoneInfo("Asia/Shanghai")
        self.now = datetime(2026, 12, 17, 12, tzinfo=self.tz)

    def test_exam_scope_deduplicates_descendants_and_uses_completion_time(self):
        exam = Exam.objects.create(title="操作系统期末", date=self.day, start_time=time(9), end_time=time(11))
        exam.scope.add(self.chapter, self.focus)
        good = Task.objects.create(
            title="考前完成", exam=exam, knowledge_node=self.focus, status=Task.Status.DONE,
            completed_at=datetime.combine(self.day, time(8, 59), self.tz),
        )
        late = Task.objects.create(
            title="开考才完成", exam=exam, knowledge_node=self.focus, status=Task.Status.DONE,
            completed_at=datetime.combine(self.day, time(9), self.tz), review_round=2,
        )
        scheduled_late = Task.objects.create(
            title="跨过开考", exam=exam, knowledge_node=self.focus, scheduled_date=self.day,
            start_time=time(8, 50), end_time=time(9, 10),
        )
        standalone = Task.objects.create(title="范围外任务", exam=exam, knowledge_node=self.outside)
        Task.objects.create(title="其它复习", knowledge_node=self.other, status=Task.Status.DONE)

        report = analyze_review(exam=exam, now=self.now)
        self.assertEqual({item.node for item in report.topics}, {self.focus, self.other})
        self.assertEqual(len(report.topics), 2)
        self.assertEqual(report.outside_tasks, [standalone])
        findings = {item.node: item for item in report.topics}
        focus = findings[self.focus]
        self.assertCountEqual(focus.tasks, [good, late, scheduled_late])
        self.assertEqual(focus.coverage.completed_before, 1)
        self.assertIn("1 张任务在开考后完成。", focus.coverage.notes)
        self.assertIn("1 张待做任务的安排跨过开考时间或排在考试之后。", focus.coverage.notes)
        self.assertEqual(findings[self.other].coverage.notes, ["缺少关联这场考试的任务卡。"])
        self.assertEqual([(row.completed, row.total) for row in report.rounds], [(1, 2), (1, 1), (0, 0)])

    def test_unknown_exam_time_keeps_same_day_completion_unconfirmed(self):
        exam = Exam.objects.create(title="考期时段待定", date=self.day)
        exam.scope.add(self.focus)
        Task.objects.create(
            title="上海时间考试当天完成", exam=exam, knowledge_node=self.focus,
            status=Task.Status.DONE, completed_at=datetime(2026, 12, 19, 17, tzinfo=UTC),
        )
        coverage = analyze_review(exam=exam, now=self.now).topics[0].coverage
        self.assertEqual(coverage.completed_before, 0)
        self.assertIn("1 张完成记录需核对时段。", coverage.notes)

    def test_mastery_and_rounds_stay_independent_and_propose_next_round_once(self):
        self.focus.prerequisites.add(self.other)
        Task.objects.create(title="第一轮练习", knowledge_node=self.focus, status=Task.Status.DONE)
        Task.objects.create(title="做完也待评估", knowledge_node=self.other, status=Task.Status.DONE)
        report = analyze_review(subject=self.subject, now=self.now)
        by_node = {topic.node: topic for topic in report.topics}
        self.assertEqual(report.weaknesses, [by_node[self.focus]])
        self.assertEqual(by_node[self.other].assessment, "待评估")
        self.assertIn("有前置知识点待掌握", by_node[self.focus].reasons)
        self.assertEqual(report.topics[0].node, self.focus)
        self.assertEqual([action.round_number for action in report.actions], [Task.ReviewRound.SECOND])

        second = Task.objects.create(title="已有二刷", knowledge_node=self.focus, review_round=2)
        self.assertFalse(any(action.round_number for action in analyze_review(subject=self.subject, now=self.now).actions))
        second.status = Task.Status.DONE
        second.save(update_fields={"status"})
        thirds = [action.round_number for action in analyze_review(subject=self.subject, now=self.now).actions]
        self.assertEqual(thirds, [Task.ReviewRound.THIRD])


class ReviewPageTests(TestCase):
    def setUp(self):
        subject = Subject.objects.create(name="操作系统")
        self.topic = subject.nodes.create(title="内存分页", is_focus=True, mastery=KnowledgeNode.Mastery.SHAKY)
        self.today = timezone.localdate()
        self.exam = Exam.objects.create(title="期末考试", date=self.today + timedelta(days=3))
        self.exam.scope.add(self.topic)
        self.scope = f"exam:{self.exam.pk}"
        self.url = reverse("review:ai_review")

    def test_exam_gap_creates_a_prefilled_card_only_when_saved(self):
        response = self.client.get(self.url, {"scope": self.scope})
        self.assertContains(response, "考试范围与遗漏")
        self.assertContains(response, "缺少关联这场考试的任务卡")
        action = response.context["actions"][0]
        draft = self.client.get(action["url"])
        self.assertContains(draft, "内存分页 · 一刷")
        self.assertEqual(draft.context["form"].initial["exam"], str(self.exam.pk))
        self.assertEqual(Task.objects.count(), 0)

        response = self.client.post(action["url"], {
            "title": "做分页练习", "knowledge_node": self.topic.pk, "exam": self.exam.pk,
            "review_round": 1, "status": Task.Status.PENDING, "priority": Task.Priority.NORMAL,
        })
        self.assertRedirects(response, reverse("review:knowledge_detail", args=[self.topic.pk]))
        task = Task.objects.get()
        self.assertEqual((task.exam, task.knowledge_node, task.review_round), (self.exam, self.topic, 1))

    def test_late_plan_suggestion_previews_the_change_then_saves_the_original_card(self):
        late_day = self.exam.date + timedelta(days=1)
        task = Task.objects.create(
            title="逾期的考前练习", exam=self.exam, knowledge_node=self.topic, scheduled_date=late_day,
            start_time=time(14), end_time=time(15), review_round=2,
        )
        response = self.client.get(self.url, {"scope": self.scope})
        action = response.context["actions"][0]
        self.assertContains(response, "安排在关联考试")
        draft = self.client.get(action["url"])
        self.assertEqual(draft.context["form"].initial["scheduled_date"], self.today)
        self.assertIsNone(draft.context["form"].initial["start_time"])
        task.refresh_from_db()
        self.assertEqual(task.scheduled_date, late_day)

        response = self.client.post(action["url"], {"scheduled_date": self.today.isoformat()})
        self.assertEqual(response.status_code, 302)
        task.refresh_from_db()
        self.assertEqual((task.scheduled_date, task.review_round), (self.today, 2))
        self.assertEqual(Task.objects.count(), 1)

    def test_next_round_reuses_the_knowledge_points_existing_card(self):
        task = Task.objects.create(
            title="分页练习", exam=self.exam, knowledge_node=self.topic, status=Task.Status.DONE, is_primary=True,
        )
        response = self.client.get(self.url, {"scope": self.scope})
        self.assertContains(response, "继续二刷")
        action = response.context["actions"][0]
        draft = self.client.get(action["url"])
        self.assertEqual(draft.context["form"].instance, task)
        self.assertEqual(draft.context["form"].initial["review_round"], Task.ReviewRound.SECOND)
        self.assertEqual(draft.context["form"].initial["status"], Task.Status.PENDING)
        task.refresh_from_db()
        self.assertEqual(task.status, Task.Status.DONE)

        response = self.client.post(action["url"], {
            "title": task.title, "exam": self.exam.pk, "review_round": Task.ReviewRound.SECOND,
            "status": Task.Status.PENDING, "priority": task.priority,
        })
        self.assertRedirects(response, reverse("review:knowledge_detail", args=[self.topic.pk]))
        task.refresh_from_db()
        self.assertEqual((task.review_round, task.status), (Task.ReviewRound.SECOND, Task.Status.PENDING))
        self.assertEqual(Task.objects.count(), 1)

    def test_round_field_saves_and_omitting_it_keeps_existing_round(self):
        task = Task.objects.create(title="复习分页", knowledge_node=self.topic)
        self.assertEqual(task.review_round, 1)
        edit_url = reverse("review:edit_task", args=[task.pk])
        payload = {"title": task.title, "knowledge_node": self.topic.pk, "status": "pending", "priority": 2}
        self.assertEqual(self.client.post(edit_url, {**payload, "review_round": 3}).status_code, 302)
        self.assertEqual(self.client.post(edit_url, payload).status_code, 302)
        task.refresh_from_db()
        self.assertEqual(task.review_round, 3)
        self.assertContains(self.client.get(reverse("review:task_list")), "三刷")

    @patch.dict("os.environ", {"DEEPSEEK_API_KEY": "test-key", "DEEPSEEK_MODEL": ""})
    @patch("review.ai_client.urlopen")
    def test_model_request_is_explicit_scoped_and_returns_only_local_actions(self, request_api):
        other = Subject.objects.create(name="范围外科目").nodes.create(title="范围外知识点")
        Task.objects.create(title="范围外卡", exam=self.exam, knowledge_node=other)
        Task.objects.create(title="当前任务", exam=self.exam, knowledge_node=self.topic, description="私人的任务正文")
        before = self.client.get(self.url, {"scope": self.scope})
        request_api.assert_not_called()

        action = before.context["actions"][0]
        generated = {
            "summary": "页表学习还需补强。",
            "recommendations": [{
                "topic_id": self.topic.pk, "reason": "尚未完成复习任务", "next_step": "先完成地址转换练习。",
                "action_id": action["item"].key,
            }],
        }
        request_api.return_value = BytesIO(json.dumps({
            "status": "completed",
            "output": [{"type": "reasoning"}, {"type": "message", "content": [
                {"type": "output_text", "text": json.dumps(generated)},
            ]}],
        }).encode())
        response = self.client.post(self.url, {"action": "generate", "scope": self.scope})
        self.assertContains(response, generated["summary"])
        self.assertEqual(response.context["advice"]["recommendations"][0]["action"]["url"], action["url"])
        api_request = request_api.call_args.args[0]
        payload = json.loads(api_request.data)
        snapshot = json.loads(payload["input"])
        self.assertEqual(api_request.full_url, "https://api.deepseek.com/responses")
        self.assertEqual(api_request.get_header("Authorization"), "Bearer test-key")
        self.assertEqual(payload["model"], "deepseek-flash")
        self.assertEqual(payload["text"]["format"]["type"], "json_schema")
        self.assertEqual(payload["text"]["format"]["name"], "review_advice")
        self.assertEqual(payload["reasoning"], {"effort": "none"})
        self.assertNotIn("store", payload)
        self.assertEqual([topic["id"] for topic in snapshot["topics"]], [self.topic.pk])
        self.assertNotIn("私人的任务正文", payload["input"])
        self.assertNotIn("范围外知识点", payload["input"])
        self.assertEqual(Task.objects.count(), 2)

    @patch.dict("os.environ", {"DEEPSEEK_API_KEY": "test-key", "DEEPSEEK_MODEL": "deepseek-v4-pro"})
    @patch("review.ai_client.urlopen")
    def test_invalid_model_output_or_timeout_keeps_local_analysis_available(self, request_api):
        recommendation = {
            "topic_id": self.topic.pk, "reason": "存在复习缺口", "next_step": "安排复习。", "action_id": "outside-999",
        }
        responses = (
            {"status": "completed", "output": [{"type": "message", "content": [{
                "type": "output_text", "text": json.dumps({"summary": "建议", "recommendations": [recommendation]}),
            }]}]},
            {"status": "incomplete", "output": []},
            {"status": "completed", "output": [{"type": "message", "content": [{"type": "refusal"}]}]},
        )
        for payload in responses:
            request_api.return_value = BytesIO(json.dumps(payload).encode())
            response = self.client.post(self.url, {"action": "generate", "scope": self.scope})
            self.assertContains(response, "可以继续查看本地分析")
            self.assertContains(response, "缺少关联这场考试的任务卡")
            self.assertIsNone(response.context["advice"])

        request_api.side_effect = TimeoutError("service timeout")
        response = self.client.post(self.url, {"action": "generate", "scope": self.scope})
        self.assertContains(response, "暂时无法调用模型")
        self.assertEqual(Task.objects.count(), 0)

    @patch.dict("os.environ", {"DEEPSEEK_API_KEY": "", "DEEPSEEK_MODEL": "", "OPENAI_API_KEY": "old-provider-key"})
    @patch("review.ai_client.urlopen")
    def test_unconfigured_or_invalid_scope_does_not_call_api(self, request_api):
        response = self.client.post(self.url, {"action": "generate", "scope": self.scope})
        self.assertContains(response, "DEEPSEEK_API_KEY")
        self.assertContains(response, "考试范围与遗漏")
        self.assertEqual(self.client.post(self.url, {"action": "generate", "scope": "exam:0"}).status_code, 400)
        request_api.assert_not_called()
