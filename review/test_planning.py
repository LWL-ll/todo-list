from datetime import UTC, date, datetime, time
from unittest.mock import patch

from django.test import TestCase
from django.urls import reverse
from django.utils import timezone

from .models import Exam, KnowledgeNode, ReviewPhase, Subject, Task


class PlanningTests(TestCase):
    day = date(2026, 12, 16)

    def planning_url(self, day=None):
        return f"{reverse('review:planning')}?date={(day or self.day).isoformat()}"

    def schedule_url(self, task):
        return reverse("review:schedule_task", args=[task.pk])

    def test_drop_reuses_inbox_task_in_calendar_to_do_quadrant_and_timeline(self):
        task = Task.objects.create(title="复习分页", is_important=True, is_urgent=True)
        completed = Task.objects.create(title="已完成的独立卡", status=Task.Status.DONE)
        inbox = self.client.get(reverse("review:task_inbox"))
        self.assertContains(inbox, task.title)
        self.assertNotContains(inbox, completed.title)

        before = self.client.get(self.planning_url())
        self.assertContains(before, 'data-calendar-date="2026-12-16"')
        self.assertContains(before, "/static/review/planning.js")
        self.assertContains(before, f'data-schedule-url="{self.schedule_url(task)}"')

        response = self.client.post(self.schedule_url(task), {"action": "drop", "scheduled_date": self.day.isoformat()})
        self.assertRedirects(response, self.planning_url())
        task.refresh_from_db()
        self.assertEqual(task.scheduled_date, self.day)
        self.assertIsNone(task.start_time)
        self.assertEqual(Task.objects.count(), 2)

        response = self.client.get(self.planning_url())
        day = next(cell for week in response.context["weeks"] for cell in week if cell["day"] == self.day)
        self.assertEqual(day["tasks"], [task])
        self.assertEqual(response.context["day_tasks"], [task])
        self.assertEqual(response.context["quadrants"][0]["tasks"], [task])
        timeline_url = reverse("review:learning_timeline")
        self.assertContains(response, f"{timeline_url}?date={self.day.isoformat()}")
        timeline = self.client.get(timeline_url, {"date": self.day.isoformat()})
        self.assertIn({"task": task, "time": None, "kind": "安排"}, dict(timeline.context["timeline"])[self.day])
        self.assertNotIn(task, response.context["inbox"])
        self.assertContains(self.client.get(reverse("review:task_list")), "12月16日")

        status_url = reverse("review:planner_task_status", args=[task.pk])
        response = self.client.post(status_url, {"status": Task.Status.DONE, "return_date": self.day.isoformat()})
        self.assertRedirects(response, self.planning_url())
        task.refresh_from_db()
        self.assertEqual(task.status, Task.Status.DONE)
        self.assertIsNotNone(task.completed_at)
        self.assertEqual(task.scheduled_date, self.day)
        completed_at = timezone.localtime(task.completed_at)
        refreshed = self.client.get(timeline_url, {"date": completed_at.date().isoformat()})
        self.assertIn(
            {"task": task, "time": completed_at.time(), "kind": "完成"},
            dict(refreshed.context["timeline"])[completed_at.date()],
        )

    def test_rescheduling_preserves_time_and_clear_returns_card_to_inbox(self):
        task = Task.objects.create(
            title="待顺延的练习", scheduled_date=self.day, start_time=time(9), end_time=time(10),
            status=Task.Status.IN_PROGRESS,
        )
        moved = date(2026, 12, 17)
        response = self.client.post(self.schedule_url(task), {"action": "drop", "scheduled_date": moved.isoformat()})
        self.assertRedirects(response, self.planning_url(moved))
        task.refresh_from_db()
        self.assertEqual((task.scheduled_date, task.start_time, task.end_time), (moved, time(9), time(10)))
        self.assertEqual(task.status, Task.Status.IN_PROGRESS)

        response = self.client.post(self.schedule_url(task), {"action": "clear", "return_date": moved.isoformat()})
        self.assertRedirects(response, self.planning_url(moved))
        task.refresh_from_db()
        self.assertEqual((task.scheduled_date, task.start_time, task.end_time), (None, None, None))
        self.assertEqual(task.status, Task.Status.RESCHEDULE)
        self.assertContains(self.client.get(reverse("review:task_inbox")), task.title)

        self.client.post(self.schedule_url(task), {"action": "drop", "scheduled_date": self.day.isoformat()})
        task.refresh_from_db()
        self.assertEqual((task.status, task.scheduled_date), (Task.Status.PENDING, self.day))
        self.assertEqual(Task.objects.count(), 1)

    def test_conflict_confirmation_applies_to_the_shown_slot(self):
        exam = Exam.objects.create(title="操作系统考试", date=self.day, start_time=time(10), end_time=time(11))
        Task.objects.create(title="已有时段", scheduled_date=self.day, start_time=time(9), end_time=time(10, 30))
        task = Task.objects.create(title="拟安排任务", exam=exam)
        proposed = {"scheduled_date": self.day.isoformat(), "start_time": "09:45", "end_time": "10:15"}
        response = self.client.post(self.schedule_url(task), proposed)
        self.assertContains(response, "与任务「已有时段」")
        self.assertContains(response, "占用了考试「操作系统考试」")
        token = response.context["confirmation"]
        task.refresh_from_db()
        self.assertIsNone(task.scheduled_date)

        different = {**proposed, "start_time": "10:30", "end_time": "11:30", "confirmation": token}
        response = self.client.post(self.schedule_url(task), different)
        self.assertContains(response, "请确认以下冲突")
        self.assertNotEqual(response.context["confirmation"], token)
        task.refresh_from_db()
        self.assertIsNone(task.scheduled_date)

        response = self.client.post(self.schedule_url(task), {**proposed, "confirmation": token})
        self.assertRedirects(response, self.planning_url())
        task.refresh_from_db()
        self.assertEqual(task.start_time, time(9, 45))
        self.assertContains(self.client.get(self.planning_url()), "排期冲突")

    def test_adjacent_slots_can_be_saved_and_a_date_after_the_exam_is_flagged(self):
        exam = Exam.objects.create(title="网络考试", date=self.day, start_time=time(10), end_time=time(11))
        Task.objects.create(title="前一项", scheduled_date=self.day, start_time=time(8), end_time=time(9))
        task = Task.objects.create(title="考前复习", exam=exam)
        response = self.client.post(self.schedule_url(task), {
            "scheduled_date": self.day.isoformat(), "start_time": "09:00", "end_time": "10:00",
        })
        self.assertRedirects(response, self.planning_url())

        response = self.client.post(self.schedule_url(task), {"action": "drop", "scheduled_date": "2026-12-17"})
        self.assertContains(response, "安排在关联考试「网络考试」")
        task.refresh_from_db()
        self.assertEqual(task.scheduled_date, self.day)

    def test_incomplete_or_reversed_time_slots_are_rejected(self):
        task = Task.objects.create(title="设定时段")
        for start, end in [("09:00", ""), ("10:00", "09:00")]:
            with self.subTest(start=start, end=end):
                response = self.client.post(self.schedule_url(task), {
                    "scheduled_date": self.day.isoformat(), "start_time": start, "end_time": end,
                })
                self.assertContains(response, "结束时间应晚于开始时间")
                task.refresh_from_db()
                self.assertIsNone(task.scheduled_date)

    def test_exam_markers_and_phase_scope_include_child_tasks(self):
        subject = Subject.objects.create(name="操作系统")
        chapter = subject.nodes.create(title="内存管理", kind=KnowledgeNode.Kind.CHAPTER)
        node = subject.nodes.create(title="分页", parent=chapter)
        outside = subject.nodes.create(title="进程")
        exam_response = self.client.post(reverse("review:create_exam"), {
            "title": "期末考试", "date": self.day.isoformat(), "scope": [chapter.pk],
        })
        self.assertRedirects(exam_response, self.planning_url())
        exam = Exam.objects.get(title="期末考试")
        self.assertEqual(list(exam.scope.all()), [chapter])

        covered = Task.objects.create(title="做分页练习", knowledge_node=node, scheduled_date=self.day, status=Task.Status.DONE)
        Task.objects.create(title="复习进程", knowledge_node=outside, scheduled_date=self.day)
        Task.objects.create(title="下阶段练习", knowledge_node=node, scheduled_date=date(2026, 12, 22))
        phase_response = self.client.post(reverse("review:create_phase"), {
            "title": "第一轮复习", "start_date": "2026-12-15", "end_date": "2026-12-18", "scope": [chapter.pk],
        })
        self.assertEqual(phase_response.status_code, 302)
        self.assertEqual(phase_response.url, f"{self.planning_url(date(2026, 12, 15))}#phases")

        response = self.client.get(self.planning_url())
        self.assertContains(response, "考 · 期末考试")
        self.assertEqual(response.context["day_exams"], [exam])
        self.assertEqual(response.context["phases"][0]["tasks"], [covered])
        self.assertEqual(response.context["phases"][0]["completed"], 1)

        phase = ReviewPhase.objects.get(title="第一轮复习")
        invalid = self.client.post(reverse("review:edit_phase", args=[phase.pk]), {
            "title": phase.title, "start_date": "2026-12-18", "end_date": "2026-12-15", "scope": [chapter.pk],
        })
        self.assertContains(invalid, "阶段的结束日期应与开始日期相同或更晚")

    def test_timeline_groups_completion_by_shanghai_date(self):
        task = Task.objects.create(
            title="跨午夜完成的卡", status=Task.Status.DONE, completed_at=datetime(2026, 11, 30, 17, 30, tzinfo=UTC),
        )
        response = self.client.get(reverse("review:learning_timeline"), {"date": "2026-12-01"})
        entry = dict(response.context["timeline"])[date(2026, 12, 1)][0]
        self.assertEqual(entry, {"task": task, "time": time(1, 30), "kind": "完成"})
        self.assertContains(response, "01:30")

    def test_learning_timeline_defaults_to_today_and_can_show_whole_month(self):
        Task.objects.create(title="今天的计划", scheduled_date=self.day)
        Task.objects.create(title="同月的计划", scheduled_date=date(2026, 12, 19))
        Task.objects.create(title="下月的计划", scheduled_date=date(2027, 1, 1))
        url = reverse("review:learning_timeline")

        with patch("review.planning_views.timezone.localdate", return_value=self.day):
            daily = self.client.get(url)
        self.assertEqual(daily.context["selected"], self.day)
        self.assertEqual(daily.context["previous"], date(2026, 12, 15))
        self.assertEqual(daily.context["following"], date(2026, 12, 17))
        self.assertContains(daily, "今天的计划")
        self.assertNotContains(daily, "同月的计划")

        monthly = self.client.get(url, {"date": self.day.isoformat(), "view": "month"})
        self.assertEqual(monthly.context["previous"], date(2026, 11, 1))
        self.assertEqual(monthly.context["following"], date(2027, 1, 1))
        self.assertContains(monthly, "今天的计划")
        self.assertContains(monthly, "同月的计划")
        self.assertNotContains(monthly, "下月的计划")

    def test_task_form_marks_quadrant_independently_of_priority(self):
        response = self.client.post(reverse("review:create_task"), {
            "title": "高优先级但不紧急", "status": Task.Status.PENDING,
            "priority": Task.Priority.HIGH, "is_important": "on",
        })
        self.assertRedirects(response, reverse("review:task_list"))
        task = Task.objects.get(title="高优先级但不紧急")
        quadrants = self.client.get(self.planning_url()).context["quadrants"]
        self.assertEqual(quadrants[0]["tasks"], [])
        self.assertEqual(quadrants[1]["tasks"], [task])
