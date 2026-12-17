import re
from collections import Counter
from dataclasses import dataclass, replace
from pathlib import Path
from posixpath import normpath
from unicodedata import normalize
from xml.etree import ElementTree
from zipfile import BadZipFile, ZipFile
from zlib import error as ZipDataError


MAX_FILE_BYTES = 100 * 1024**2
MAX_FILES = 10
MAX_BATCH_BYTES = 300 * 1024**2
MAX_NODES = 120
MAX_DOCUMENT_NODES = 480
MAX_DEPTH = 5
SUPPORTED_EXTENSIONS = (".pdf", ".docx", ".pptx", ".txt", ".md", ".markdown")
MAX_TEXT_CHARS = 600_000
# Allow up to four bytes per character and room for Markdown syntax and spacing.
_MAX_TEXT_BYTES = MAX_TEXT_CHARS * 8 + 4
_MAX_PDF_PAGES = 1000
_MAX_PDF_PAGE_BYTES = 8 * 1024**2
_MAX_OFFICE_MEMBERS = 8000
_MAX_OFFICE_EXPANDED_BYTES = 512 * 1024**2
_MAX_XML_BYTES = 24 * 1024**2
_WORD = "{http://schemas.openxmlformats.org/wordprocessingml/2006/main}"
_PRESENTATION = "{http://schemas.openxmlformats.org/presentationml/2006/main}"
_DRAWING = "{http://schemas.openxmlformats.org/drawingml/2006/main}"
_RELATIONSHIP = "{http://schemas.openxmlformats.org/officeDocument/2006/relationships}"
_SLIDE_PATH = re.compile(r"ppt/slides/slide([0-9]+)\.xml\Z")
_MARKDOWN_HEADING = re.compile(r"^(#{1,6})[ \t]+(.+?)\s*#*\s*$")
_WORD_HEADING = re.compile(r"^(?:heading|标题)\s*([1-9])(?:\s.*)?$", re.IGNORECASE)
_CHINESE_NUMBER = "零〇一二两三四五六七八九十百千"
_CHAPTER_HEADING = re.compile(rf"^第\s*[{_CHINESE_NUMBER}0-9]+\s*(?:[编篇部章节课]|单元)")
_CHINESE_LIST = re.compile(rf"^[{_CHINESE_NUMBER}]+[、．.]\s*\S")
_PAREN_LIST = re.compile(rf"^[（(][{_CHINESE_NUMBER}0-9]+[）)]\s*\S")
_NUMBERED_HEADING = re.compile(r"^([0-9]+(?:\.[0-9]+)*)(?:\s+|[、.)．]\s*)(?=[^\W\d_])")
_BULLET = re.compile(r"^(?:[-+*]\s+|[•●▪]\s*)")
_SENTENCE_BOUNDARY = re.compile(r"(?<=[。！？；!?;])\s*|(?<=\.)\s+(?=[A-Z])")
_CONTENTS_TITLE = re.compile(r"(?:目\s*录|(?:table of )?contents)", re.IGNORECASE)
_CONTENTS_ENTRY = re.compile(r"\S.*[.．·…⋯]{2,}\s*\d+\s*$")
_PAGE_NUMBER = re.compile(r"(?:第\s*\d+\s*页|(?:page\s+)?\d+(?:\s*/\s*\d+)?|[—-]\s*\d+\s*[—-])", re.IGNORECASE)
_TERM_DEFINITION = re.compile(
    r"^([^，。！？；、,:：]{2,38}?)(?:\s*[:：]\s*|是指|指的是|定义为|是(?!否)|\s+(?:is defined as|refers to|is an?)\s+).+",
    re.IGNORECASE,
)
_APPENDIX_LABEL = re.compile(r"^(?:例题|举例|示例|练习|提示|注释|答案|说明|e\.g\.|example)(?:[\s:：\d]|$)", re.IGNORECASE)
_EVIDENCE_LENGTH = 240


class DocumentImportError(ValueError):
    pass


@dataclass(frozen=True)
class DocumentLine:
    text: str
    heading: int | None = None
    source: str = ""


@dataclass(frozen=True)
class ParsedDocument:
    name: str
    title: str
    lines: tuple[DocumentLine, ...]


@dataclass(frozen=True)
class DocumentSection:
    path: tuple[DocumentLine, ...]
    body: tuple[DocumentLine, ...]


def _inferred_heading(text):
    if len(text) > 90 or text.endswith(("。", "！", "？", "；", ";")):
        return None
    chapter = _CHAPTER_HEADING.match(text)
    if chapter:
        return 2 if chapter.group().endswith("节") else 1
    if _CHINESE_LIST.match(text):
        return 1
    if _PAREN_LIST.match(text):
        return 2
    numbered = _NUMBERED_HEADING.match(text)
    if numbered:
        return numbered.group(1).count(".") + 1
    return None


def _line(text, heading=None):
    text = " ".join("".join(ch for ch in text if ch.isprintable() or ch.isspace()).split())
    return DocumentLine(text, heading if heading is not None else _inferred_heading(text))


def _text_lines(text, markdown=False):
    lines = text.splitlines()
    index = 0
    fence = ""
    while index < len(lines):
        text = lines[index].strip()
        index += 1
        if markdown and text.startswith(("\x60\x60\x60", "~~~")):
            marker = text[:3]
            fence = "" if fence == marker else (fence or marker)
            continue
        if fence:
            yield DocumentLine(text)
            continue
        heading = _MARKDOWN_HEADING.match(text) if markdown else None
        if heading:
            yield _line(heading.group(2), len(heading.group(1)))
        elif markdown and text and index < len(lines) and re.fullmatch(r"=+|-{2,}", lines[index].strip()):
            yield _line(text, 1 if lines[index].strip().startswith("=") else 2)
            index += 1
        else:
            yield _line(text)


def _decode_text(data):
    encodings = ("utf-16",) if data.startswith((b"\xff\xfe", b"\xfe\xff")) else ("utf-8-sig", "gb18030")
    for encoding in encodings:
        try:
            text = data.decode(encoding)
        except UnicodeError:
            continue
        if "\0" not in text:
            return text
    raise DocumentImportError("无法读取文本编码，请将文件保存为 UTF-8 或常用中文编码后再上传。")


def _pdf_lines(upload):
    try:
        from pypdf import PdfReader
    except ImportError as error:
        raise DocumentImportError("PDF 解析依赖尚未安装，请先安装项目依赖。") from error

    try:
        reader = PdfReader(upload)
        if reader.is_encrypted:
            raise DocumentImportError("请上传已解除密码保护的 PDF。")
        if len(reader.pages) > _MAX_PDF_PAGES:
            raise DocumentImportError(f"PDF 超过 {_MAX_PDF_PAGES} 页，请按章节拆分后导入。")
        pages = []
        size = 0
        for page in reader.pages:
            contents = page.get_contents()
            if contents is not None and len(contents.get_data()) > _MAX_PDF_PAGE_BYTES:
                raise DocumentImportError("PDF 的单页内容过大，请简化页面后导入。")
            text = page.extract_text(extraction_mode="layout") or page.extract_text() or ""
            lines = list(_text_lines(text))
            size += sum(len(line.text) + 1 for line in lines)
            if size > MAX_TEXT_CHARS:
                raise DocumentImportError(f"PDF 文字超过 {MAX_TEXT_CHARS:,} 个字符，请按章节拆分后导入。")
            pages.append(lines)

        # Repeat only within the same margin so equal titles in the body survive.
        margins = Counter()
        edges = []
        for lines in pages:
            nonempty = [index for index, line in enumerate(lines) if line.text]
            indices = (nonempty[0], nonempty[-1]) if len(nonempty) >= 3 else ()
            edges.append(indices)
            for edge, index in enumerate(indices):
                margins[edge, lines[index].text] += 1
        threshold = max(3, (len(pages) + 1) // 2)
        for page_number, (lines, indices) in enumerate(zip(pages, edges), 1):
            discard = {
                index for edge, index in enumerate(indices)
                if margins[edge, lines[index].text] >= threshold or _PAGE_NUMBER.fullmatch(lines[index].text)
            }
            for index, line in enumerate(lines):
                if index not in discard:
                    yield replace(line, source=f"第 {page_number} 页")
            yield DocumentLine("")
    except DocumentImportError:
        raise
    except Exception as error:
        raise DocumentImportError("无法读取 PDF，请检查文件是否完整。") from error


def _office_xml(archive, name):
    member = archive.getinfo(name)
    if member.file_size > _MAX_XML_BYTES:
        raise DocumentImportError("Office 资料内容过大，请按章节拆分后导入。")
    with archive.open(member) as source:
        data = source.read(_MAX_XML_BYTES + 1)
    if len(data) > _MAX_XML_BYTES:
        raise DocumentImportError("Office 资料内容过大，请按章节拆分后导入。")
    xml_check = data.replace(b"\0", b"").upper()
    if b"<!DOCTYPE" in xml_check or b"<!ENTITY" in xml_check:
        raise DocumentImportError("Office 文件包含无法导入的 XML 声明。")
    return ElementTree.fromstring(data)


def _word_level(outline, style_name=""):
    value = outline.get(_WORD + "val", "") if outline is not None else ""
    if len(value) == 1 and value in "012345678":
        return int(value) + 1
    match = _WORD_HEADING.match(style_name)
    return int(match.group(1)) if match else None


def _docx_lines(archive):
    styles = {}
    if "word/styles.xml" in archive.namelist():
        for style in _office_xml(archive, "word/styles.xml").iter(_WORD + "style"):
            name = style.find(_WORD + "name")
            style_id = style.get(_WORD + "styleId", "")
            style_name = name.get(_WORD + "val", "") if name is not None else style_id
            level = _word_level(style.find(f"{_WORD}pPr/{_WORD}outlineLvl"), style_name)
            if level is not None:
                styles[style_id] = level

    for paragraph in _office_xml(archive, "word/document.xml").iter(_WORD + "p"):
        properties = paragraph.find(_WORD + "pPr")
        level = None
        if properties is not None:
            style = properties.find(_WORD + "pStyle")
            style_id = style.get(_WORD + "val", "") if style is not None else ""
            level = (
                _word_level(properties.find(_WORD + "outlineLvl"))
                or styles.get(style_id)
                or _word_level(None, style_id)
            )
        pieces = []
        for part in paragraph.iter():
            if part.tag == _WORD + "t":
                pieces.append(part.text or "")
            elif part.tag in (_WORD + "tab", _WORD + "br"):
                pieces.append(" ")
        if pieces:
            line = _line("".join(pieces), level)
            yield line
            if line.heading is None:
                yield DocumentLine("")


def _slide_paths(archive):
    names = set(archive.namelist())
    slides = [name for name in names if _SLIDE_PATH.fullmatch(name)]
    if "ppt/presentation.xml" not in names or "ppt/_rels/presentation.xml.rels" not in names:
        return sorted(slides, key=lambda name: int(_SLIDE_PATH.fullmatch(name).group(1)))

    relations = {}
    for relation in _office_xml(archive, "ppt/_rels/presentation.xml.rels"):
        if relation.get("TargetMode") == "External" or not relation.get("Type", "").endswith("/slide"):
            continue
        target = relation.get("Target", "")
        path = normpath(target.lstrip("/") if target.startswith("/") else "ppt/" + target)
        if _SLIDE_PATH.fullmatch(path) and path in names:
            relations[relation.get("Id")] = path
    ordered = []
    for slide in _office_xml(archive, "ppt/presentation.xml").iter(_PRESENTATION + "sldId"):
        path = relations.get(slide.get(_RELATIONSHIP + "id"))
        if path is None:
            raise DocumentImportError("PPTX 的幻灯片顺序不完整，请重新保存后上传。")
        ordered.append(path)
    return ordered


def _pptx_lines(archive):
    for index, name in enumerate(_slide_paths(archive), start=1):
        root = _office_xml(archive, name)
        paragraphs = {
            part: " ".join("".join(node.text or "" for node in part.iter(_DRAWING + "t")).split())
            for part in root.iter(_DRAWING + "p")
        }
        title_parts = []
        for shape in root.iter(_PRESENTATION + "sp"):
            placeholder = shape.find(".//" + _PRESENTATION + "ph")
            if placeholder is not None and placeholder.get("type") in ("title", "ctrTitle"):
                title_parts.extend(shape.iter(_DRAWING + "p"))
        title = " ".join(paragraphs.pop(part, "") for part in title_parts).strip()
        if not title:
            first = next((part for part, text in paragraphs.items() if text), None)
            if first is None:
                continue
            title = paragraphs.pop(first) if len(paragraphs[first]) <= 120 else f"幻灯片 {index}"
        source = f"第 {index} 张幻灯片"
        yield DocumentLine(title, 1, source)
        for text in paragraphs.values():
            if text:
                yield DocumentLine(text, source=source)
                yield DocumentLine("")


def _office_lines(upload, extension):
    try:
        with ZipFile(upload) as archive:
            # Check directory metadata without inflating embedded media.
            members = archive.infolist()
            if len(members) > _MAX_OFFICE_MEMBERS or sum(part.file_size for part in members) > _MAX_OFFICE_EXPANDED_BYTES:
                raise DocumentImportError("Office 文件的内部内容过大，请按章节拆分后导入。")
            if extension == ".docx":
                yield from _docx_lines(archive)
            else:
                yield from _pptx_lines(archive)
    except DocumentImportError:
        raise
    except (BadZipFile, KeyError, ElementTree.ParseError, RuntimeError, OSError, NotImplementedError, ZipDataError) as error:
        raise DocumentImportError("无法读取 Office 文件，请检查文件格式和完整性。") from error


def extract_document(upload):
    name = "".join(ch for ch in str(upload.name).replace("\\", "/").rsplit("/", 1)[-1] if ch.isprintable()).strip()
    extension = Path(name).suffix.lower()
    if extension not in SUPPORTED_EXTENSIONS:
        raise DocumentImportError("请选择 PDF、DOCX、PPTX、TXT 或 Markdown 文件。")
    try:
        upload.seek(0, 2)
        file_size = upload.tell()
        upload.seek(0)
    except (OSError, ValueError) as error:
        raise DocumentImportError("无法读取上传的资料，请重新上传。") from error
    if not file_size:
        raise DocumentImportError("请选择有内容的文件。")
    if file_size > MAX_FILE_BYTES:
        raise DocumentImportError(f"资料超过 {MAX_FILE_BYTES // 1024**2} MB，请按章节拆分后上传。")
    if extension == ".pdf":
        source = _pdf_lines(upload)
    elif extension in (".docx", ".pptx"):
        source = _office_lines(upload, extension)
    else:
        if file_size > _MAX_TEXT_BYTES:
            raise DocumentImportError("纯文本资料内容过多，请按章节拆分后导入。")
        data = upload.read(file_size)
        source = _text_lines(_decode_text(data), markdown=True)

    records = []
    size = 0
    for line in source:
        if line.text or (records and records[-1].text):
            size += len(line.text) + bool(records)
            if size > MAX_TEXT_CHARS:
                raise DocumentImportError(f"资料文字超过 {MAX_TEXT_CHARS:,} 个字符，请按章节拆分后导入。")
            records.append(line)
    if not records:
        if extension == ".pdf":
            raise DocumentImportError("没有提取到 PDF 文字。扫描件请先做 OCR，或上传有文字层的 PDF。")
        raise DocumentImportError("没有提取到可用的资料文字。")
    return ParsedDocument(name, Path(name).stem or "导入资料", tuple(records))


def validate_outline(items, *, limit=MAX_NODES):
    if not isinstance(items, list) or not items or len(items) > limit:
        raise DocumentImportError(f"知识树草稿需包含 1 至 {limit} 个节点。")
    normalized = []
    previous_depth = -1
    for item in items:
        if not isinstance(item, dict) or set(item) - {"evidence", "source"} != {"title", "kind", "depth"}:
            raise DocumentImportError("知识树草稿的节点格式有误。")
        title, kind, depth = item["title"], item["kind"], item["depth"]
        if (
            not isinstance(title, str)
            or not 1 <= len(title.strip()) <= 120
            or not all(ch.isprintable() for ch in title)
        ):
            raise DocumentImportError("知识树节点名称应为 1 至 120 个可显示字符。")
        if kind not in ("chapter", "topic"):
            raise DocumentImportError("知识树节点类型有误。")
        if type(depth) is not int or not 0 <= depth <= min(MAX_DEPTH, previous_depth + 1):
            raise DocumentImportError("知识树草稿的层级不连续。")
        node = {"title": title.strip(), "kind": kind, "depth": depth}
        for field in ("evidence", "source"):
            if field in item:
                value = item[field]
                if not isinstance(value, str) or len(value) > _EVIDENCE_LENGTH or not all(ch.isprintable() for ch in value):
                    raise DocumentImportError("知识树草稿的原文依据格式有误。")
                if value.strip():
                    node[field] = value.strip()
        normalized.append(node)
        previous_depth = depth
    return normalized


def _title(text):
    return text if len(text) <= 120 else text[:119].rstrip() + "…"


def document_sections(document):
    path = []
    body = []
    for index, line in enumerate(document.lines):
        if _CONTENTS_ENTRY.search(line.text) or (
            _CONTENTS_TITLE.fullmatch(line.text)
            and any(_CONTENTS_ENTRY.search(item.text) for item in document.lines[index + 1:index + 9])
        ):
            continue
        if line.heading is None:
            body.append(line)
            continue
        if path or any(item.text for item in body):
            yield DocumentSection(tuple(path), tuple(body))
        while path and path[-1].heading >= line.heading:
            path.pop()
        path.append(line)
        body = []
    if path or any(item.text for item in body):
        yield DocumentSection(tuple(path), tuple(body))


def outline_key(text):
    return " ".join(normalize("NFKC", text).casefold().split()).strip("。.!！?？;；:：")


def source_label(path, locator=""):
    return locator or " / ".join(line.text for line in path)[-_EVIDENCE_LENGTH:]


def _body_paragraphs(lines, join_wrapped_lines):
    if not join_wrapped_lines:
        yield from (line for line in lines if line.text)
        return
    grouped = []
    length = 0
    for line in lines:
        bullet = _BULLET.match(line.text)
        if not line.text or bullet or length + len(line.text) > 430 or (grouped and grouped[0].source != line.source):
            if grouped:
                yield replace(grouped[0], text=" ".join(item.text for item in grouped))
                grouped = []
                length = 0
        if bullet:
            yield line
        elif line.text:
            grouped.append(line)
            length += len(line.text) + 1
    if grouped:
        yield replace(grouped[0], text=" ".join(item.text for item in grouped))


def _local_points(section, join_wrapped_lines):
    strong = []
    fallback = []
    for paragraph in _body_paragraphs(section.body, join_wrapped_lines):
        bullet = _BULLET.match(paragraph.text)
        content = paragraph.text[bullet.end():] if bullet else paragraph.text
        sentence = _SENTENCE_BOUNDARY.split(content, maxsplit=1)[0].strip()
        if (
            not sentence or sentence.isdecimal() or _APPENDIX_LABEL.match(sentence)
            or not any(ch.isalnum() for ch in sentence)
        ):
            continue
        term = _TERM_DEFINITION.match(sentence)
        title = term.group(1).strip() if term else sentence
        point = {"title": _title(title), "kind": "topic", "depth": 0, "evidence": content[:_EVIDENCE_LENGTH]}
        locator = source_label(section.path, paragraph.source)
        if locator:
            point["source"] = locator
        (strong if term or bullet else fallback).append(point)

    points = []
    seen = {outline_key(section.path[-1].text)} if section.path else set()
    for point in strong or fallback:
        key = outline_key(point["title"])
        if key not in seen:
            points.append(point)
            seen.add(key)
    return points


def assemble_outline(document, sections, points_by_section):
    outline = []
    for index, (section, points) in enumerate(zip(sections, points_by_section)):
        path = section.path
        if not path and not points:
            continue
        heading = path[-1] if path else DocumentLine(document.title)
        depth = max(0, min(len(path) - 1, MAX_DEPTH))
        has_subsection = path and index + 1 < len(sections) and len(sections[index + 1].path) > len(path)
        kind = "chapter" if depth == 0 or points or has_subsection else "topic"
        node = {"title": _title(heading.text), "kind": kind, "depth": depth}
        if heading.source:
            node["source"] = heading.source
        elif kind == "topic" and len(path) > 1:
            node["source"] = source_label(path[:-1])
        outline.append((True, node))

        for point_index, point in enumerate(points):
            branch = point_index + 1 < len(points) and points[point_index + 1]["depth"] > point["depth"]
            outline.append((branch, {**point, "depth": min(depth + 1 + point["depth"], MAX_DEPTH)}))

    if len(outline) <= MAX_DOCUMENT_NODES:
        return validate_outline([node for _, node in outline], limit=MAX_DOCUMENT_NODES)

    # Retain parents while sampling leaves throughout the document.
    heading_count = sum(is_heading for is_heading, _ in outline)
    if heading_count > MAX_DOCUMENT_NODES:
        raise DocumentImportError(f"资料标题超过 {MAX_DOCUMENT_NODES} 个，请按章节拆分后导入。")
    body_count = len(outline) - heading_count
    body_slots = MAX_DOCUMENT_NODES - heading_count
    if body_slots == 1:
        sampled = {body_count // 2}
    else:
        sampled = {index * (body_count - 1) // (body_slots - 1) for index in range(body_slots)}
    nodes = []
    body_index = 0
    for heading, node in outline:
        if heading:
            nodes.append(node)
        else:
            if body_index in sampled:
                nodes.append(node)
            body_index += 1
    return validate_outline(nodes, limit=MAX_DOCUMENT_NODES)


def local_outline(document):
    sections = list(document_sections(document))
    join_wrapped_lines = Path(document.name).suffix.lower() == ".pdf"
    return assemble_outline(document, sections, [_local_points(section, join_wrapped_lines) for section in sections])
