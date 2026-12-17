import json
from io import BytesIO
from unittest.mock import patch
from zipfile import ZipFile

from django.core.files.uploadedfile import SimpleUploadedFile, TemporaryUploadedFile
from django.test import Client, SimpleTestCase, TestCase
from django.urls import reverse

from .document_import import DocumentImportError, extract_document, local_outline, validate_outline
from .models import KnowledgeNode, Subject


def office_file(members):
    output = BytesIO()
    with ZipFile(output, "w") as archive:
        for name, xml in members.items():
            archive.writestr(name, xml)
    return output.getvalue()


def pdf_file(contents):
    objects = [
        b"<< /Type /Catalog /Pages 2 0 R >>",
        b"<< /Type /Pages /Kids [3 0 R] /Count 1 >>",
        b"<< /Type /Page /Parent 2 0 R /MediaBox [0 0 612 792] "
        b"/Resources << /Font << /F1 4 0 R >> >> /Contents 5 0 R >>",
        b"<< /Type /Font /Subtype /Type1 /BaseFont /Helvetica >>",
        b"<< /Length " + str(len(contents)).encode() + b" >>\nstream\n" + contents + b"\nendstream",
    ]
    data = bytearray(b"%PDF-1.4\n")
    offsets = []
    for number, definition in enumerate(objects, 1):
        offsets.append(len(data))
        data.extend(f"{number} 0 obj\n".encode() + definition + b"\nendobj\n")
    start = len(data)
    data.extend(b"xref\n0 6\n0000000000 65535 f \n")
    for offset in offsets:
        data.extend(f"{offset:010d} 00000 n \n".encode())
    data.extend(f"trailer\n<< /Size 6 /Root 1 0 R >>\nstartxref\n{start}\n%%EOF\n".encode())
    return bytes(data)


class DocumentExtractionTests(SimpleTestCase):
    def test_text_and_markdown_derive_hierarchy(self):
        text = "第一章 操作系统\n1.1 进程\n进程和线程共享不同范围的资源。"
        document = extract_document(SimpleUploadedFile("系统.TXT", text.encode("gb18030")))
        self.assertEqual(document.name, "系统.TXT")
        self.assertEqual([node["depth"] for node in local_outline(document)], [0, 1, 2])

        markdown = "# 内存管理\n## 页表\n### 多级页表\n- 比较层级和访问次数\n"
        document = extract_document(SimpleUploadedFile("重点.md", markdown.encode()))
        outline = local_outline(document)
        self.assertEqual([node["depth"] for node in outline], [0, 1, 2, 3])
        self.assertEqual([node["title"] for node in outline[:3]], ["内存管理", "页表", "多级页表"])

    def test_docx_and_pptx_use_heading_and_presentation_order(self):
        word = "http://schemas.openxmlformats.org/wordprocessingml/2006/main"
        docx = office_file({
            "word/document.xml": f'<w:document xmlns:w="{word}"><w:body>'
                '<w:p><w:pPr><w:pStyle w:val="Heading1"/></w:pPr><w:r><w:t>网络基础</w:t></w:r></w:p>'
                '<w:p><w:pPr><w:pStyle w:val="Heading2"/></w:pPr><w:r><w:t>分层模型</w:t></w:r></w:p>'
                '<w:p><w:r><w:t>分层需要约定服务接口。</w:t></w:r></w:p></w:body></w:document>',
        })
        outline = local_outline(extract_document(SimpleUploadedFile("网络.docx", docx)))
        self.assertEqual([(item["title"], item["depth"]) for item in outline[:2]], [("网络基础", 0), ("分层模型", 1)])

        presentation = "http://schemas.openxmlformats.org/presentationml/2006/main"
        drawing = "http://schemas.openxmlformats.org/drawingml/2006/main"
        relationship = "http://schemas.openxmlformats.org/officeDocument/2006/relationships"
        second_slide = f'<p:sld xmlns:p="{presentation}" xmlns:a="{drawing}"><p:sp>'
        pptx = office_file({
            "ppt/presentation.xml": f'<p:presentation xmlns:p="{presentation}" xmlns:r="{relationship}">'
                '<p:sldIdLst><p:sldId r:id="slide2"/><p:sldId r:id="slide1"/></p:sldIdLst></p:presentation>',
            "ppt/_rels/presentation.xml.rels": '<Relationships>'
                f'<Relationship Id="slide1" Type="{relationship}/slide" Target="slides/slide1.xml"/>'
                f'<Relationship Id="slide2" Type="{relationship}/slide" Target="slides/slide2.xml"/></Relationships>',
            "ppt/slides/slide1.xml": second_slide + "<a:p><a:r><a:t>队列概念</a:t></a:r></a:p></p:sp></p:sld>",
            "ppt/slides/slide2.xml": second_slide + "<a:p><a:r><a:t>进程调度</a:t></a:r></a:p></p:sp></p:sld>",
        })
        outline = local_outline(extract_document(SimpleUploadedFile("调度.pptx", pptx)))
        self.assertEqual([node["title"] for node in outline], ["进程调度", "队列概念"])

    def test_text_layer_pdf_is_extracted_and_empty_pdf_has_ocr_guidance(self):
        contents = b"BT /F1 12 Tf 36 700 Td (1. Memory management) Tj ET"
        document = extract_document(SimpleUploadedFile("memory.pdf", pdf_file(contents)))
        self.assertIn("Memory management", document.lines[0].text)

        with self.assertRaisesMessage(DocumentImportError, "OCR"):
            extract_document(SimpleUploadedFile("scan.pdf", pdf_file(b"")))

    def test_bad_files_and_untrusted_hierarchy_are_rejected(self):
        for name, data in [("invalid.docx", b"not a document"), ("photo.png", b"not allowed")]:
            with self.subTest(name=name):
                with self.assertRaises(DocumentImportError):
                    extract_document(SimpleUploadedFile(name, data))
        for invalid_depth in (True, 2):
            with self.subTest(depth=invalid_depth):
                with self.assertRaises(DocumentImportError):
                    validate_outline([{"title": "层级错误", "kind": "topic", "depth": invalid_depth}])

    def test_disk_backed_docx_larger_than_the_old_limit_is_read(self):
        word = "http://schemas.openxmlformats.org/wordprocessingml/2006/main"
        with TemporaryUploadedFile("含附图的大资料.docx", "application/octet-stream", 0, None) as upload:
            with ZipFile(upload, "w") as archive:
                archive.writestr(
                    "word/document.xml",
                    f'<w:document xmlns:w="{word}"><w:body><w:p><w:r><w:t>复习并发与并行的差异。'
                    "</w:t></w:r></w:p></w:body></w:document>",
                )
                with archive.open("word/media/unused.bin", "w") as media:
                    megabyte = b"\0" * (1024**2)
                    for _ in range(17):
                        media.write(megabyte)
            upload.size = upload.tell()
            self.assertGreater(upload.size, 16 * 1024**2)
            document = extract_document(upload)
        self.assertEqual(document.lines[0].text, "复习并发与并行的差异。")

    def test_long_local_outline_keeps_later_headings_and_body_points(self):
        text = "# 概念定义\n" + "\n".join(f"- 术语 {index} 的定义。" for index in range(600))
        text += "\n# 最后一章\n- 最后的复习知识点。"
        outline = local_outline(extract_document(SimpleUploadedFile("长文.md", text.encode())))
        self.assertEqual(len(outline), 480)
        self.assertEqual(outline[0]["title"], "概念定义")
        self.assertIn({"title": "最后一章", "kind": "chapter", "depth": 0}, outline)
        self.assertEqual(outline[-1]["title"], "最后的复习知识点。")

    def test_local_outline_prefers_terms_and_skips_contents_entries(self):
        text = (
            "# 目录\n第一章 网络基础 …… 4\n第二章 路由 …… 12\n"
            "# 第一章 网络基础\n示例：打开网络设置。\n协议是通信双方共同遵守的规则。\n"
            "协议是指通信时使用的共同约定。\n# 第二章 路由\n- 路由表：记录目标网段和下一跳。"
        )
        outline = local_outline(extract_document(SimpleUploadedFile("复习.md", text.encode())))
        self.assertEqual([node["title"] for node in outline], ["第一章 网络基础", "协议", "第二章 路由", "路由表"])
        self.assertEqual(outline[1]["source"], "第一章 网络基础")
        self.assertEqual(outline[1]["evidence"], "协议是通信双方共同遵守的规则。")


class DocumentImportViewTests(TestCase):
    def setUp(self):
        self.url = reverse("review:resource_import")

    def preview(self, *, subject=None, new_subject="", mode="local", text="# 新章节\n## 新知识点", files=None):
        return self.client.post(self.url, {
            "action": "preview",
            "mode": mode,
            "subject": subject.pk if subject else "",
            "new_subject": new_subject,
            "document": files if files is not None else SimpleUploadedFile("复习提纲.md", text.encode()),
        })

    def test_previews_existing_subject_then_appends_tree_once(self):
        subject = Subject.objects.create(name="操作系统")
        existing = subject.nodes.create(title="已有章节", position=12)
        mindmap_url = reverse("review:subject_mindmap", args=[subject.pk])
        self.assertContains(self.client.get(mindmap_url), f'href="{self.url}?subject={subject.pk}"')
        form_page = self.client.get(self.url, {"subject": subject.pk})
        self.assertEqual(str(subject.pk), form_page.context["form"].initial["subject"])
        response = self.preview(subject=subject)
        self.assertRedirects(response, f"{self.url}#import-preview")

        form_page = self.client.get(self.url)
        self.assertContains(form_page, "知识树草稿")
        self.assertContains(form_page, "操作系统")
        draft = form_page.context["draft"]
        self.assertEqual([node["depth"] for node in draft["files"][0]["nodes"]], [0, 1])
        self.assertEqual(list(subject.nodes.all()), [existing])

        self.client.post(self.url, {"action": "confirm", "draft_token": "stale"})
        self.assertEqual(subject.nodes.count(), 1)
        response = self.client.post(self.url, {"action": "confirm", "draft_token": draft["token"]})
        self.assertRedirects(response, mindmap_url)
        root, child = [subject.nodes.get(title=title) for title in ("新章节", "新知识点")]
        self.assertEqual(list(subject.nodes.filter(parent__isnull=True)), [existing, root])
        self.assertEqual(child.parent, root)
        self.assertEqual(child.mastery, KnowledgeNode.Mastery.NEW)
        self.assertEqual(child.tasks.get(is_primary=True).title, child.title)
        self.assertFalse(root.tasks.exists())
        self.assertIsNone(self.client.get(self.url).context["draft"])

        self.client.post(self.url, {"action": "confirm", "draft_token": draft["token"]})
        self.assertEqual(subject.nodes.count(), 3)

    def test_new_subject_is_created_only_by_the_preview_session(self):
        self.assertEqual(self.preview(new_subject="计算机网络").status_code, 302)
        draft = self.client.get(self.url).context["draft"]
        self.assertEqual(Subject.objects.count(), 0)
        Client().post(self.url, {"action": "confirm", "draft_token": draft["token"]})
        self.assertEqual(Subject.objects.count(), 0)
        self.client.post(self.url, {"action": "confirm", "draft_token": draft["token"]})
        self.assertEqual(Subject.objects.get(name="计算机网络").nodes.count(), 2)

    def test_rejects_ambiguous_target_and_invalid_document(self):
        subject = Subject.objects.create(name="数学")
        response = self.preview(subject=subject, new_subject="物理")
        self.assertIn("new_subject", response.context["form"].errors)
        response = self.client.post(self.url, {
            "action": "preview", "mode": "local", "subject": subject.pk,
            "document": SimpleUploadedFile("错误.docx", b"invalid"),
        })
        self.assertIn("document", response.context["form"].errors)
        self.assertIsNone(response.context["draft"])
        self.assertFalse(subject.nodes.exists())

    def test_uploads_multiple_files_and_imports_successes_even_if_one_fails(self):
        subject = Subject.objects.create(name="计算机基础")
        page = self.client.get(self.url)
        self.assertContains(page, "multiple")
        self.assertContains(page, "100 MB")
        self.assertContains(page, "300 MB")
        response = self.preview(subject=subject, files=[
            SimpleUploadedFile("进程.md", "# 进程\n## 进程状态".encode()),
            SimpleUploadedFile("损坏.docx", b"not an office document"),
            SimpleUploadedFile("内存.md", "# 内存\n## 页表".encode()),
        ])
        self.assertRedirects(response, f"{self.url}#import-preview")
        response = self.client.get(self.url)
        draft = response.context["draft"]
        self.assertEqual((draft["success_count"], draft["node_count"]), (2, 4))
        self.assertEqual([entry["source_name"] for entry in draft["files"]], ["进程.md", "损坏.docx", "内存.md"])
        self.assertTrue(draft["files"][1]["error"])
        self.assertContains(response, "损坏.docx")
        self.assertContains(response, "页表")
        self.assertFalse(subject.nodes.exists())

        data = {"action": "confirm", "draft_token": draft["token"]}
        self.assertRedirects(self.client.post(self.url, data), reverse("review:subject_mindmap", args=[subject.pk]))
        self.assertEqual(list(subject.nodes.filter(parent__isnull=True).values_list("title", flat=True)), ["进程", "内存"])
        self.assertEqual(subject.nodes.get(title="页表").parent.title, "内存")
        self.client.post(self.url, data)
        self.assertEqual(subject.nodes.count(), 4)

    def test_count_total_size_and_single_file_limits(self):
        subject = Subject.objects.create(name="数学")
        many = [SimpleUploadedFile(f"片段{i}.txt", b"text") for i in range(11)]
        self.assertContains(self.preview(subject=subject, files=many), "一次最多上传 10 份")

        with patch("review.forms.MAX_BATCH_BYTES", 12):
            response = self.preview(subject=subject, files=[
                SimpleUploadedFile("part1.txt", b"first text"),
                SimpleUploadedFile("part2.txt", b"second text"),
            ])
        self.assertIn("合计不能超过", response.context["form"].errors["document"][0])

        with patch("review.document_import.MAX_FILE_BYTES", 1024**2):
            response = self.preview(subject=subject, files=[
                SimpleUploadedFile("过大.txt", b"A" * (1024**2 + 1)),
                SimpleUploadedFile("少量.md", "# 可正常导入".encode()),
            ])
        self.assertRedirects(response, f"{self.url}#import-preview")
        draft = self.client.get(self.url).context["draft"]
        self.assertEqual(draft["success_count"], 1)
        self.assertIn("超过 1 MB", draft["files"][0]["error"])
        self.assertFalse(subject.nodes.exists())

    def test_legacy_single_document_draft_can_still_be_confirmed(self):
        subject = Subject.objects.create(name="测试旧版预览")
        session = self.client.session
        session["document_tree_preview"] = {
            "token": "legacy-preview", "source_name": "原来的资料.md", "subject_id": subject.pk,
            "subject_name": subject.name, "mode": "local",
            "nodes": [{"title": "保留的草稿", "kind": "chapter", "depth": 0}],
        }
        session.save()
        self.assertContains(self.client.get(self.url), "原来的资料.md")
        response = self.client.post(self.url, {"action": "confirm", "draft_token": "legacy-preview"})
        self.assertRedirects(response, reverse("review:subject_mindmap", args=[subject.pk]))
        self.assertEqual(subject.nodes.get().title, "保留的草稿")

    @patch.dict("os.environ", {"DEEPSEEK_API_KEY": "test-key", "DEEPSEEK_MODEL": " deepseek-v4-pro "})
    @patch("review.ai_client.urlopen")
    def test_only_explicit_ai_mode_sends_extracted_text_and_rejects_invalid_hierarchy(self, api):
        subject = Subject.objects.create(name="数学")
        self.assertEqual(self.preview(subject=subject).status_code, 302)
        api.assert_not_called()

        def model_response(depth, evidence="收敛数列的极限具有唯一性。"):
            return BytesIO(json.dumps({
                "status": "completed", "output": [{"type": "message", "content": [{
                    "type": "output_text",
                    "text": json.dumps({"nodes": [{
                        "title": "极限的唯一性", "kind": "topic", "depth": depth, "section": 0, "evidence": evidence,
                    }]}),
                }]}],
            }).encode())

        material = "# 数列极限\n收敛数列的极限具有唯一性。"
        api.return_value = model_response(0)
        response = self.preview(subject=subject, mode="ai", text=material)
        self.assertEqual(response.status_code, 302)
        request = api.call_args.args[0]
        payload = json.loads(request.data)
        self.assertEqual(request.full_url, "https://api.deepseek.com/responses")
        self.assertEqual(payload["model"], "deepseek-v4-pro")
        self.assertEqual(json.loads(payload["input"])["sections"], [{
            "section": 0, "path": ["数列极限"], "text": "收敛数列的极限具有唯一性。",
        }])
        self.assertEqual(payload["text"]["format"]["name"], "study_document_outline")
        self.assertNotIn("store", payload)
        preview = self.client.get(self.url)
        self.assertContains(preview, "收敛数列的极限具有唯一性。")
        draft = preview.context["draft"]
        self.assertEqual(draft["mode"], "ai")
        self.assertEqual([node["title"] for node in draft["files"][0]["nodes"]], ["数列极限", "极限的唯一性"])

        api.return_value = model_response(2)
        response = self.preview(subject=subject, mode="ai", text=material)
        self.assertContains(response, "层级不连续")
        self.assertEqual(response.context["draft"]["token"], draft["token"])

        api.return_value = model_response(0, "文档从未提过的错误结论")
        response = self.preview(subject=subject, mode="ai", text=material)
        self.assertContains(response, "未能在资料原文中核实")
        self.assertEqual(response.context["draft"]["token"], draft["token"])
        self.assertFalse(subject.nodes.exists())

    @patch.dict("os.environ", {"DEEPSEEK_API_KEY": "test-key", "DEEPSEEK_MODEL": ""})
    @patch("review.ai_client._OUTLINE_SECTION_CHARS", 50)
    @patch("review.ai_client.urlopen")
    def test_long_text_is_sent_in_ordered_parts_and_results_join_in_one_file(self, api):
        subject = Subject.objects.create(name="长文复习")
        text = "# 第一章\n" + "甲" * 35 + "\n" + "甲" * 40 + "\n# 第二章\n" + "乙" * 30

        def response(section, evidence):
            return BytesIO(json.dumps({
                "status": "completed", "output": [{"type": "message", "content": [{
                    "type": "output_text",
                    "text": json.dumps({"nodes": [{
                        "title": "共同术语", "kind": "topic", "depth": 0, "section": section, "evidence": evidence,
                    }]}),
                }]}],
            }).encode())

        api.side_effect = [response(0, "甲" * 10), response(0, "甲" * 10), response(1, "乙" * 10)]
        result = self.preview(subject=subject, mode="ai", text=text)
        self.assertRedirects(result, f"{self.url}#import-preview")
        parts = [json.loads(json.loads(call.args[0].data)["input"]) for call in api.call_args_list]
        self.assertEqual([(part["part"], part["parts"]) for part in parts], [(1, 3), (2, 3), (3, 3)])
        self.assertEqual([part["sections"][0]["path"] for part in parts], [["第一章"], ["第一章"], ["第二章"]])
        preview = self.client.get(self.url).context["draft"]
        self.assertEqual(preview["success_count"], 1)
        self.assertEqual(
            [(item["title"], item["depth"]) for item in preview["files"][0]["nodes"]],
            [("第一章", 0), ("共同术语", 1), ("第二章", 0), ("共同术语", 1)],
        )
