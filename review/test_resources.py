from django.test import TestCase
from django.urls import reverse

from .models import StudyResource, Subject, Task


class StudyResourceTests(TestCase):
    def setUp(self):
        self.subject = Subject.objects.create(name="操作系统")
        self.first = self.subject.nodes.create(title="分页")
        self.second = self.subject.nodes.create(title="分段")
        self.list_url = reverse("review:resource_list")
        self.create_url = reverse("review:create_resource")

    def test_all_four_resource_types_have_usable_details_and_filters(self):
        examples = [
            (StudyResource.Kind.SLIDES, "内存管理课件", {"url": "https://example.com/slides.pdf"}),
            (StudyResource.Kind.TEXTBOOK, "现代操作系统", {"page_start": 41, "page_end": 50}),
            (StudyResource.Kind.NOTE, "分页笔记", {"body": "地址由页号和页内偏移组成。"}),
            (StudyResource.Kind.QUESTION_BANK, "内存管理习题", {"url": "https://example.com/questions"}),
        ]
        for kind, title, fields in examples:
            with self.subTest(kind=kind):
                response = self.client.post(self.create_url, {"title": title, "kind": kind, **fields})
                resource = StudyResource.objects.get(title=title)
                detail_url = reverse("review:resource_detail", args=[resource.pk])
                self.assertRedirects(response, detail_url)
                detail = self.client.get(detail_url)
                self.assertContains(detail, title)
                if resource.url:
                    self.assertContains(detail, f'href="{resource.url}"')
                if resource.body:
                    self.assertContains(detail, resource.body)
                if kind == StudyResource.Kind.TEXTBOOK:
                    self.assertContains(detail, "第 41–50 页")

                library = self.client.get(self.list_url, {"kind": kind.value})
                self.assertEqual(list(library.context["resources"]), [resource])

        self.assertEqual(len(self.client.get(self.list_url).context["resources"]), 4)

    def test_one_resource_can_be_linked_to_multiple_nodes_and_relinked(self):
        new_url = reverse("review:create_linked_resource", args=[self.first.pk])
        form = self.client.get(new_url).context["form"]
        self.assertEqual(form.initial["knowledge_nodes"], [self.first.pk])
        info = {"title": "共享复习笔记", "kind": StudyResource.Kind.NOTE, "body": "比较两种内存管理方式。"}
        response = self.client.post(new_url, {**info, "knowledge_nodes": [self.first.pk, self.second.pk]})
        resource = StudyResource.objects.get()
        detail_url = reverse("review:resource_detail", args=[resource.pk])
        self.assertRedirects(response, detail_url)
        self.assertCountEqual(resource.knowledge_nodes.all(), [self.first, self.second])

        for node in [self.first, self.second]:
            node_url = reverse("review:knowledge_detail", args=[node.pk])
            self.assertContains(self.client.get(node_url), f'href="{detail_url}"')
            self.assertContains(self.client.get(detail_url), f'href="{node_url}"')

        response = self.client.post(reverse("review:edit_resource", args=[resource.pk]), {
            **info, "knowledge_nodes": [self.second.pk],
        })
        self.assertRedirects(response, detail_url)
        self.assertEqual(list(resource.knowledge_nodes.all()), [self.second])
        self.assertNotContains(self.client.get(reverse("review:knowledge_detail", args=[self.first.pk])), resource.title)
        self.assertEqual(StudyResource.objects.count(), 1)

    def test_node_resource_dialog_validates_and_links_the_selected_node(self):
        new_url = reverse("review:create_linked_resource", args=[self.first.pk])
        dialog_url = f"{new_url}?dialog=1"
        detail_url = reverse("review:knowledge_detail", args=[self.first.pk])
        self.assertContains(self.client.get(detail_url), "data-resource-dialog-trigger")

        response = self.client.get(dialog_url)
        self.assertContains(response, "data-resource-dialog-form")
        self.assertContains(response, self.first.title)
        self.assertNotContains(response, 'name="knowledge_nodes"')
        self.assertFalse(StudyResource.objects.exists())

        data = {"title": "分页教材", "kind": StudyResource.Kind.TEXTBOOK, "knowledge_nodes": [self.second.pk]}
        response = self.client.post(dialog_url, data)
        self.assertContains(response, "请填写教材起始页。", status_code=422)
        self.assertContains(response, data["title"], status_code=422)
        self.assertFalse(StudyResource.objects.exists())

        response = self.client.post(dialog_url, {**data, "page_start": 25, "page_end": 28})
        self.assertEqual(response.status_code, 201)
        saved = StudyResource.objects.get(pk=response.json()["id"])
        self.assertEqual(response.json()["url"], reverse("review:resource_detail", args=[saved.pk]))
        self.assertEqual(response.json()["page_label"], "第 25–28 页")
        self.assertEqual(list(saved.knowledge_nodes.all()), [self.first])
        self.assertContains(self.client.get(detail_url), saved.title)

    def test_required_fields_and_invalid_page_ranges_are_checked(self):
        cases = [
            ({"kind": StudyResource.Kind.SLIDES}, "url"),
            ({"kind": StudyResource.Kind.QUESTION_BANK, "url": "ftp://example.com/questions"}, "url"),
            ({"kind": StudyResource.Kind.NOTE}, "body"),
            ({"kind": StudyResource.Kind.TEXTBOOK}, "page_start"),
            ({"kind": StudyResource.Kind.TEXTBOOK, "page_start": 0}, "page_start"),
            ({"kind": StudyResource.Kind.TEXTBOOK, "page_start": 20, "page_end": 10}, "page_end"),
        ]
        for data, error_field in cases:
            with self.subTest(data=data):
                response = self.client.post(self.create_url, {"title": "复习资料", **data})
                self.assertEqual(response.status_code, 200)
                self.assertIn(error_field, response.context["form"].errors)
        self.assertFalse(StudyResource.objects.exists())

    def test_note_can_use_an_external_link_and_single_page_is_supported(self):
        note = self.client.post(self.create_url, {
            "title": "外部复习笔记", "kind": StudyResource.Kind.NOTE, "url": "https://example.com/notes",
        })
        self.assertContains(self.client.get(note.url), 'href="https://example.com/notes"')
        book = self.client.post(self.create_url, {
            "title": "系统教材", "kind": StudyResource.Kind.TEXTBOOK, "page_start": 15,
        })
        self.assertContains(self.client.get(book.url), "第 15 页")

    def test_search_matches_four_groups_and_links_to_the_existing_pages(self):
        subject = Subject.objects.create(name="CUDA 课程")
        topic = subject.nodes.create(title="CUDA 内存")
        task = Task.objects.create(title="整理课堂练习", description="查找 CUDA 内核中的边界条件", knowledge_node=topic)
        resource = StudyResource.objects.create(title="总结", kind=StudyResource.Kind.NOTE, body="CUDA 编程笔记。")

        search = self.client.get(reverse("review:global_search"), {"q": "  cuda  "})
        self.assertEqual(search.context["query"], "cuda")
        self.assertEqual(search.context["result_count"], 4)
        expected = {
            "科目": reverse("review:subject_mindmap", args=[subject.pk]),
            "知识点": reverse("review:knowledge_detail", args=[topic.pk]),
            "任务": reverse("review:edit_task", args=[task.pk]),
            "资料": reverse("review:resource_detail", args=[resource.pk]),
        }
        for group, items in search.context["groups"]:
            self.assertEqual(len(items), 1)
            self.assertEqual(items[0]["url"], expected[group])
            self.assertContains(search, f'href="{expected[group]}"')
            self.assertEqual(self.client.get(expected[group]).status_code, 200)

    def test_search_empty_and_missing_keywords(self):
        search_url = reverse("review:global_search")
        self.assertContains(self.client.get(search_url, {"q": "  "}), "搜索科目、知识点、任务和资料")
        response = self.client.get(search_url, {"q": "无对应项"})
        self.assertEqual(response.context["result_count"], 0)
        self.assertContains(response, "暂无匹配结果")
