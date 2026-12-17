from datetime import date

from django.contrib.staticfiles import finders
from django.test import TestCase
from django.urls import reverse

from .models import KnowledgeNode, StudyResource, Subject, Task


class KnowledgePagesTests(TestCase):
    def setUp(self):
        self.subject = Subject.objects.create(name="操作系统")

    def node_data(self, title, **overrides):
        return {
            "title": title,
            "kind": KnowledgeNode.Kind.TOPIC,
            "position": 0,
            "mastery": KnowledgeNode.Mastery.NEW,
            **overrides,
        }

    def test_empty_tree_and_task_pages_render_with_local_styles(self):
        self.subject.delete()
        tree = self.client.get(reverse("review:knowledge_tree"))
        tasks = self.client.get(reverse("review:task_list"))
        self.assertContains(tree, "新建科目")
        self.assertNotContains(tree, "data-knowledge-map")
        self.assertContains(tasks, "还没有任务卡")
        self.assertContains(tree, "/static/review/site.css")
        self.assertNotContains(tree, "<img")
        self.assertNotContains(tasks, "<img")
        self.assertIsNotNone(finders.find("review/site.css"))

    def test_create_subject_and_nested_nodes_and_switch_subjects(self):
        response = self.client.post(reverse("review:create_subject"), {"name": "计算机网络"})
        network = Subject.objects.get(name="计算机网络")
        network_map = reverse("review:subject_mindmap", args=[network.pk])
        system_map = reverse("review:subject_mindmap", args=[self.subject.pk])
        self.assertRedirects(response, network_map)

        chapter_url = reverse("review:create_node", args=[network.pk])
        response = self.client.post(chapter_url, self.node_data("传输层", kind=KnowledgeNode.Kind.CHAPTER))
        chapter = network.nodes.get(title="传输层")
        self.assertRedirects(response, reverse("review:knowledge_detail", args=[chapter.pk]))

        response = self.client.post(
            reverse("review:create_child", args=[chapter.pk]),
            self.node_data("拥塞控制", parent=chapter.pk),
        )
        topic = network.nodes.get(title="拥塞控制")
        self.assertRedirects(response, reverse("review:knowledge_detail", args=[topic.pk]))
        self.assertEqual(topic.parent, chapter)
        self.assertEqual(topic.tasks.get(is_primary=True).title, topic.title)
        self.assertFalse(chapter.tasks.exists())

        response = self.client.get(network_map, {"subject": self.subject.pk})
        self.assertContains(response, "拥塞控制")
        self.assertTemplateUsed(response, "review/mindmap.html")
        self.assertEqual(response.context["subject"], network)
        self.assertContains(response, 'data-map-action="zoom-in"')
        self.assertContains(response, 'data-map-action="zoom-out"')
        self.assertNotContains(self.client.get(system_map), "拥塞控制")
        overview = self.client.get(reverse("review:knowledge_tree"))
        self.assertContains(overview, f'href="{system_map}"')
        self.assertContains(overview, f'href="{network_map}"')
        self.assertNotContains(overview, "data-knowledge-map")
        self.assertNotContains(overview, "拥塞控制")
        self.assertRedirects(self.client.get(reverse("review:knowledge_tree"), {"subject": network.pk}), network_map)
        self.assertEqual(self.client.get(reverse("review:subject_mindmap", args=[0])).status_code, 404)

    def test_move_and_sort_nodes_and_reject_circular_parent(self):
        first = self.subject.nodes.create(title="进程管理")
        second = self.subject.nodes.create(title="内存管理", position=1)
        leaf = self.subject.nodes.create(title="页表", parent=first)
        edit_leaf = reverse("review:edit_node", args=[leaf.pk])

        response = self.client.post(edit_leaf, self.node_data("多级页表", parent=second.pk, position=3))
        self.assertRedirects(response, reverse("review:knowledge_detail", args=[leaf.pk]))
        leaf.refresh_from_db()
        self.assertEqual((leaf.title, leaf.parent_id, leaf.position), ("多级页表", second.pk, 3))

        response = self.client.post(
            reverse("review:edit_node", args=[first.pk]),
            self.node_data(first.title, position=6),
        )
        self.assertEqual(response.status_code, 302)
        outline = self.client.get(reverse("review:subject_mindmap", args=[self.subject.pk])).context["outline"]
        self.assertEqual([branch.node for branch in outline.roots], [second, first])

        response = self.client.post(
            reverse("review:edit_node", args=[second.pk]),
            self.node_data(second.title, parent=leaf.pk),
        )
        self.assertContains(response, "上级节点不能形成循环层级。")
        second.refresh_from_db()
        self.assertIsNone(second.parent_id)

    def test_prerequisite_chain_rejects_cycle(self):
        subjects = Subject.objects.create(name="计算机组成原理")
        translation = self.subject.nodes.create(title="地址转换")
        page_table = self.subject.nodes.create(title="页表")
        address = subjects.nodes.create(title="地址表示")
        for node, prerequisite in [(translation, page_table), (page_table, address)]:
            response = self.client.post(
                reverse("review:edit_node", args=[node.pk]),
                self.node_data(node.title, prerequisites=[prerequisite.pk]),
            )
            self.assertEqual(response.status_code, 302)

        detail = self.client.get(reverse("review:knowledge_detail", args=[page_table.pk]))
        self.assertContains(detail, "计算机组成原理 · 地址表示")

        response = self.client.post(
            reverse("review:edit_node", args=[address.pk]),
            self.node_data(address.title, prerequisites=[translation.pk]),
        )
        self.assertContains(response, "这组前置知识点会形成循环依赖。")
        self.assertFalse(address.prerequisites.exists())


class KnowledgeMapTests(TestCase):
    @classmethod
    def setUpTestData(cls):
        cls.subject = Subject.objects.create(name="数据结构")
        cls.chapter = cls.subject.nodes.create(title="绪论", kind=KnowledgeNode.Kind.CHAPTER, position=4)
        cls.another_chapter = cls.subject.nodes.create(title="线性表", kind=KnowledgeNode.Kind.CHAPTER, position=4)
        cls.topic = cls.subject.nodes.create(
            title="算法", parent=cls.chapter, is_focus=True, mastery=KnowledgeNode.Mastery.SHAKY
        )
        cls.child = cls.subject.nodes.create(title="时间复杂度", parent=cls.topic)
        cls.foreign = Subject.objects.create(name="计算机网络").nodes.create(title="传输层")

    def setUp(self):
        self.url = reverse("review:mindmap_edit", args=[self.subject.pk])

    def edit(self, **payload):
        return self.client.post(self.url, payload, content_type="application/json")

    def test_tree_uses_persisted_hierarchy_and_progress(self):
        primary = Task.objects.create(
            title="算法练习", knowledge_node=self.topic, status=Task.Status.DONE, is_primary=True,
        )
        Task.ensure_for_topic(self.child)

        response = self.client.get(reverse("review:subject_mindmap", args=[self.subject.pk]))
        snapshot = response.context["map_data"]
        self.assertEqual(snapshot["subject"], {"id": self.subject.pk, "name": "数据结构"})
        self.assertEqual([node["id"] for node in snapshot["nodes"]], [
            self.topic.pk, self.child.pk, self.chapter.pk, self.another_chapter.pk,
        ])
        self.assertEqual(snapshot["nodes"][0], {
            "id": self.topic.pk,
            "parent_id": self.chapter.pk,
            "title": "算法",
            "kind": "topic",
            "mastery": "shaky",
            "mastery_label": "不牢固",
            "is_focus": True,
            "percent": 100.0,
            "task": {"id": primary.pk, "done": True},
            "detail_url": reverse("review:knowledge_detail", args=[self.topic.pk]),
            "edit_url": reverse("review:edit_node", args=[self.topic.pk]),
            "resource_url": reverse("review:create_linked_resource", args=[self.topic.pk]),
        })
        self.assertEqual(snapshot["nodes"][2]["percent"], 66.7)
        self.assertIsNone(snapshot["nodes"][3]["percent"])
        self.assertEqual(snapshot["progress"], {"percent": 66.7, "done": 1, "total": 2})

    def test_create_and_rename_append_and_preserve_existing_fields(self):
        response = self.edit(action="create", title="  栈与队列  ", parent_id=None)
        self.assertEqual(response.status_code, 200)
        result = response.json()
        root = self.subject.nodes.get(pk=result["node_id"])
        self.assertEqual(root.title, "栈与队列")
        self.assertEqual(root.kind, KnowledgeNode.Kind.CHAPTER)
        self.assertEqual([node["id"] for node in result["map"]["nodes"] if node["parent_id"] is None], [
            self.chapter.pk, self.another_chapter.pk, root.pk,
        ])

        response = self.edit(action="create", title="空间复杂度", parent_id=self.topic.pk)
        self.assertEqual(response.status_code, 200)
        new_child = self.subject.nodes.get(pk=response.json()["node_id"])
        self.assertEqual((new_child.parent_id, new_child.kind), (self.topic.pk, KnowledgeNode.Kind.TOPIC))
        self.assertEqual(list(self.topic.children.all()), [self.child, new_child])
        self.assertEqual(new_child.tasks.get(is_primary=True).title, "空间复杂度")

        response = self.edit(action="rename", node_id=self.topic.pk, title="算法分析")
        self.assertEqual(response.status_code, 200)
        self.topic.refresh_from_db()
        self.assertEqual(self.topic.title, "算法分析")
        self.assertEqual(self.topic.mastery, KnowledgeNode.Mastery.SHAKY)
        self.assertTrue(self.topic.is_focus)

    def test_toggle_updates_the_primary_card_and_timeline(self):
        extra = self.topic.tasks.create(title="旧复习", status=Task.Status.DONE)
        primary = self.topic.tasks.create(title="旧待办", status=Task.Status.IN_PROGRESS)
        self.assertEqual(Task.ensure_for_topic(self.topic), primary)
        Task.ensure_for_topic(self.child)

        response = self.edit(action="set_task_done", node_id=self.topic.pk, done=True)
        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.json()["map"]["nodes"][0]["task"], {"id": primary.pk, "done": True})
        self.assertEqual(response.json()["map"]["progress"], {"percent": 66.7, "done": 1, "total": 2})
        primary.refresh_from_db()
        self.assertIsNotNone(primary.completed_at)
        completed_at = primary.completed_at
        self.assertContains(self.client.get(reverse("review:learning_timeline")), primary.title)

        self.assertEqual(self.edit(action="set_task_done", node_id=self.topic.pk, done=True).status_code, 200)
        primary.refresh_from_db()
        self.assertEqual(primary.completed_at, completed_at)
        self.assertEqual(self.edit(action="set_task_done", node_id=self.topic.pk, done=False).status_code, 200)
        primary.refresh_from_db()
        extra.refresh_from_db()
        self.assertIsNone(primary.completed_at)
        self.assertEqual(primary.status, Task.Status.PENDING)
        self.assertEqual(extra.status, Task.Status.DONE)
        self.assertNotContains(self.client.get(reverse("review:learning_timeline")), primary.title)
        self.assertEqual(self.topic.tasks.count(), 2)

    def test_move_reorders_and_reparents_existing_subtree(self):
        response = self.edit(action="move", node_id=self.another_chapter.pk, target_id=self.chapter.pk, placement="before")
        self.assertEqual(response.status_code, 200)
        self.assertEqual(list(self.subject.nodes.filter(parent=None)), [self.another_chapter, self.chapter])

        response = self.edit(action="move", node_id=self.topic.pk, target_id=self.another_chapter.pk, placement="inside")
        self.assertEqual(response.status_code, 200)
        self.topic.refresh_from_db()
        self.child.refresh_from_db()
        self.assertEqual(self.topic.parent_id, self.another_chapter.pk)
        self.assertEqual(self.child.parent_id, self.topic.pk)

        response = self.edit(action="move", node_id=self.chapter.pk, target_id=self.topic.pk, placement="after")
        self.assertEqual(response.status_code, 200)
        self.assertEqual(list(self.another_chapter.children.all()), [self.topic, self.chapter])

        response = self.edit(action="move", node_id=self.chapter.pk, target_id=None, placement="inside")
        self.assertEqual(response.status_code, 200)
        self.assertEqual(list(self.subject.nodes.filter(parent=None)), [self.another_chapter, self.chapter])

    def test_invalid_edits_leave_tree_unchanged(self):
        for payload in [
            {"action": "move", "node_id": self.chapter.pk, "target_id": self.child.pk, "placement": "inside"},
            {"action": "move", "node_id": self.chapter.pk, "target_id": self.topic.pk, "placement": "before"},
            {"action": "move", "node_id": self.topic.pk, "target_id": self.topic.pk, "placement": "after"},
            {"action": "move", "node_id": self.topic.pk, "target_id": self.foreign.pk, "placement": "inside"},
            {"action": "move", "node_id": self.topic.pk, "target_id": None, "placement": "before"},
            {"action": "create", "title": "误加", "parent_id": self.foreign.pk},
            {"action": "rename", "node_id": self.foreign.pk, "title": "误改"},
            {"action": "rename", "node_id": self.topic.pk, "title": "字" * 121},
            {"action": "set_task_done", "node_id": self.topic.pk, "done": "true"},
            {"action": "delete", "node_id": None},
            {"action": "delete", "node_id": self.foreign.pk},
            {"action": "set_task_done", "node_id": self.chapter.pk, "done": True},
            {"action": "set_task_done", "node_id": self.foreign.pk, "done": True},
        ]:
            with self.subTest(payload=payload):
                response = self.edit(**payload)
                self.assertEqual(response.status_code, 400)
                self.assertTrue(response.json()["error"])

        self.assertEqual(self.client.post(self.url, "{", content_type="application/json").status_code, 400)
        self.assertEqual(self.client.get(self.url).status_code, 405)
        self.assertEqual(self.subject.nodes.count(), 4)
        self.chapter.refresh_from_db()
        self.topic.refresh_from_db()
        self.foreign.refresh_from_db()
        self.assertIsNone(self.chapter.parent_id)
        self.assertEqual((self.topic.parent_id, self.topic.title), (self.chapter.pk, "算法"))
        self.assertEqual(self.foreign.title, "传输层")

    def test_delete_promotes_children_and_preserves_tasks_and_resources(self):
        self.topic.position = 2
        self.topic.save(update_fields=["position"])
        previous = self.subject.nodes.create(title="前一个节点", parent=self.chapter, position=1)
        following = self.subject.nodes.create(title="后一个节点", parent=self.chapter, position=3)
        second_child = self.subject.nodes.create(title="空间复杂度", parent=self.topic, position=1)
        grandchild = self.subject.nodes.create(title="时间上界", parent=self.child)
        completed = self.topic.tasks.create(
            title="算法练习", status=Task.Status.DONE, scheduled_date=date(2026, 2, 1), is_primary=True,
        )
        pending = self.topic.tasks.create(title="复查算法")
        child_card = Task.ensure_for_topic(self.child)
        resource = StudyResource.objects.create(title="算法笔记", kind=StudyResource.Kind.NOTE, body="原文")
        resource.knowledge_nodes.add(self.topic, self.child)

        response = self.edit(action="delete", node_id=self.topic.pk)
        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.json()["node_id"], self.chapter.pk)
        self.assertNotIn(self.topic.pk, {item["id"] for item in response.json()["map"]["nodes"]})
        self.assertFalse(KnowledgeNode.objects.filter(pk=self.topic.pk).exists())
        self.assertEqual(list(self.chapter.children.all()), [previous, self.child, second_child, following])
        grandchild.refresh_from_db()
        self.assertEqual(grandchild.parent, self.child)

        completed_at = completed.completed_at
        completed.refresh_from_db()
        pending.refresh_from_db()
        child_card.refresh_from_db()
        self.assertIsNone(completed.knowledge_node_id)
        self.assertFalse(completed.is_primary)
        self.assertEqual(completed.completed_at, completed_at)
        self.assertEqual(completed.status, Task.Status.DONE)
        self.assertEqual(completed.scheduled_date, date(2026, 2, 1))
        self.assertIsNone(pending.knowledge_node_id)
        self.assertEqual(pending.status, Task.Status.PENDING)
        self.assertTrue(child_card.is_primary)
        self.assertEqual(child_card.knowledge_node, self.child)
        self.assertEqual(list(resource.knowledge_nodes.all()), [self.child])

    def test_delete_top_level_node_selects_subject_root(self):
        response = self.edit(action="delete", node_id=self.chapter.pk)
        self.assertEqual(response.status_code, 200)
        self.assertIsNone(response.json()["node_id"])
        self.assertEqual(list(self.subject.nodes.filter(parent=None)), [self.topic, self.another_chapter])


class TaskAndProgressTests(TestCase):
    def setUp(self):
        subject = Subject.objects.create(name="操作系统")
        self.chapter = subject.nodes.create(title="内存管理", kind=KnowledgeNode.Kind.CHAPTER)
        self.ordinary = subject.nodes.create(title="分段", parent=self.chapter)
        self.focus = subject.nodes.create(
            title="分页", parent=self.chapter, is_focus=True, mastery=KnowledgeNode.Mastery.SHAKY
        )

    def test_cards_round_trip_between_list_and_knowledge_detail(self):
        response = self.client.post(
            reverse("review:create_linked_task", args=[self.focus.pk]),
            {
                "title": "重做地址转换练习",
                "description": "复习页内偏移量。",
                "knowledge_node": self.focus.pk,
                "status": Task.Status.IN_PROGRESS,
                "priority": Task.Priority.HIGH,
            },
        )
        task = Task.objects.get(title="重做地址转换练习")
        detail_url = reverse("review:knowledge_detail", args=[self.focus.pk])
        self.assertRedirects(response, detail_url)
        self.assertContains(self.client.get(detail_url), task.title)
        self.assertContains(self.client.get(reverse("review:task_list")), "操作系统 · 分页")

        status_url = reverse("review:update_task_status", args=[task.pk])
        self.assertEqual(self.client.get(status_url).status_code, 405)
        response = self.client.post(status_url, {"status": Task.Status.DONE, "from_node": 1})
        self.assertRedirects(response, detail_url)
        task.refresh_from_db()
        self.focus.refresh_from_db()
        completed_at = task.completed_at
        self.assertEqual(task.status, Task.Status.DONE)
        self.assertIsNotNone(completed_at)
        self.assertEqual(self.focus.mastery, KnowledgeNode.Mastery.SHAKY)

        self.client.post(status_url, {"status": Task.Status.DONE})
        task.refresh_from_db()
        self.assertEqual(task.completed_at, completed_at)
        self.client.post(status_url, {"status": Task.Status.PENDING})
        task.refresh_from_db()
        self.assertIsNone(task.completed_at)

    def test_weighted_chapter_and_subject_progress_track_completed_cards(self):
        self.ordinary.tasks.create(title="分段一", status=Task.Status.DONE, is_primary=True)
        self.ordinary.tasks.create(title="分段二", status=Task.Status.DONE)
        self.focus.tasks.create(title="分页一", status=Task.Status.DONE)
        remaining = self.focus.tasks.create(title="分页二", is_primary=True)

        tree_url = reverse("review:subject_mindmap", args=[self.chapter.subject_id])
        tree = self.client.get(tree_url)
        outline = tree.context["outline"]
        self.assertEqual(outline.branches[self.ordinary.pk].direct.percent, 100)
        self.assertEqual(outline.branches[self.focus.pk].direct.percent, 0)
        self.assertEqual(outline.branches[self.chapter.pk].progress.percent, 33.3)
        self.assertEqual(outline.progress.percent, 33.3)
        self.assertEqual((outline.progress.completed, outline.progress.total), (1, 2))
        self.assertContains(tree, "33.3%")

        self.focus.is_focus = False
        self.focus.save(update_fields={"is_focus"})
        self.assertEqual(self.client.get(tree_url).context["outline"].progress.percent, 50)

        response = self.client.post(
            reverse("review:update_task_status", args=[remaining.pk]), {"status": Task.Status.DONE}
        )
        self.assertEqual(response.status_code, 302)
        self.assertEqual(self.client.get(tree_url).context["outline"].progress.percent, 100)

    def test_standalone_cards_can_be_edited_linked_and_filtered_by_status(self):
        tasks_url = reverse("review:task_list")
        response = self.client.post(
            reverse("review:create_task"),
            {"title": "稍后整理错题", "status": Task.Status.RESCHEDULE, "priority": Task.Priority.LOW},
        )
        self.assertRedirects(response, tasks_url)
        card = Task.objects.get(title="稍后整理错题")
        self.assertIsNone(card.knowledge_node_id)
        self.assertContains(self.client.get(tasks_url), "暂无关联知识点")

        Task.objects.create(title="优先复习分段", priority=Task.Priority.HIGH)
        response = self.client.get(tasks_url)
        self.assertEqual([task.title for task, _ in response.context["task_cards"]][0], "优先复习分段")
        response = self.client.get(tasks_url, {"status": Task.Status.RESCHEDULE})
        self.assertEqual([task for task, _ in response.context["task_cards"]], [card])

        response = self.client.post(
            reverse("review:edit_task", args=[card.pk]),
            {
                "title": "整理分页错题",
                "knowledge_node": self.focus.pk,
                "status": Task.Status.IN_PROGRESS,
                "priority": Task.Priority.HIGH,
            },
        )
        self.assertRedirects(response, tasks_url)
        card.refresh_from_db()
        self.assertEqual((card.title, card.knowledge_node_id, card.priority), ("整理分页错题", self.focus.pk, Task.Priority.HIGH))
        self.assertTrue(card.is_primary)
        response = self.client.post(reverse("review:create_task"), {
            "title": "重复关联", "knowledge_node": self.focus.pk, "status": Task.Status.PENDING, "priority": Task.Priority.NORMAL,
        })
        self.assertContains(response, "这个知识点已有待办")
        self.assertEqual(self.focus.tasks.count(), 1)
