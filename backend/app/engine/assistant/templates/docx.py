"""DOCX 模板：检查占位符/章节/表格，按 docxtpl 或段落级占位符填充。

优先 docxtpl（``{{ }}`` / ``{%tr %}`` 等 Jinja2 语法），它保留模板样式与循环；
没有 Jinja 标签时退回段落级替换（保留首个 run 的格式）。任意复杂版式不做承诺，
填充后回读校验并把剩余占位符作为 warning 返回。
"""

from __future__ import annotations

import re
from collections.abc import Iterator
from pathlib import Path
from typing import Any

from docx import Document
from docx.document import Document as DocxDocument
from docx.table import Table
from docx.text.paragraph import Paragraph
from docxtpl import DocxTemplate

from app.engine.assistant.templates.errors import TemplateError
from app.engine.assistant.templates.placeholders import field_mapping, find_placeholders

_HEADING_RE = re.compile(r"^heading\s*(\d)$", re.IGNORECASE)


def _heading_level(paragraph: Paragraph) -> int | None:
    style_name = paragraph.style.name if paragraph.style is not None else ""
    match = _HEADING_RE.match(style_name or "")
    if match:
        return int(match.group(1))
    p_pr = paragraph._p.pPr
    if p_pr is not None and p_pr.outlineLvl is not None:
        return int(p_pr.outlineLvl.val) + 1
    return None


def _iter_tables(container) -> Iterator[Table]:
    for table in container.tables:
        yield table
        for row in table.rows:
            for cell in row.cells:
                yield from _iter_tables(cell)


def _iter_header_footer_paragraphs(document: DocxDocument) -> Iterator[tuple[Paragraph, str]]:
    for section in document.sections:
        for name, part in (("header", section.header), ("footer", section.footer)):
            for paragraph in part.paragraphs:
                yield paragraph, name
            for table in _iter_tables(part):
                for row in table.rows:
                    for cell in row.cells:
                        for paragraph in cell.paragraphs:
                            yield paragraph, name


def _iter_all_paragraphs(document: DocxDocument) -> Iterator[tuple[Paragraph, str]]:
    for paragraph in document.paragraphs:
        yield paragraph, "body"
    for table in _iter_tables(document):
        for row in table.rows:
            for cell in row.cells:
                for paragraph in cell.paragraphs:
                    yield paragraph, "table"
    yield from _iter_header_footer_paragraphs(document)


def inspect(path: Path) -> dict[str, Any]:
    document = Document(str(path))
    placeholders: dict[tuple[str, str], dict[str, Any]] = {}
    for paragraph, where in _iter_all_paragraphs(document):
        for item in find_placeholders(paragraph.text):
            key = (item["name"], item["syntax"])
            entry = placeholders.setdefault(key, {**item, "where": []})
            if where not in entry["where"]:
                entry["where"].append(where)

    sections: list[dict[str, Any]] = []
    for paragraph in document.paragraphs:
        level = _heading_level(paragraph)
        if level and paragraph.text.strip():
            sections.append({"heading": paragraph.text.strip(), "level": level})

    tables: list[dict[str, Any]] = []
    for index, table in enumerate(document.tables):
        rows = [[cell.text.strip() for cell in row.cells] for row in table.rows]
        tables.append(
            {
                "index": index,
                "rows": len(rows),
                "cols": len(rows[0]) if rows else 0,
                "headers": rows[0] if rows else [],
            }
        )

    return {
        "kind": "docx",
        "placeholders": list(placeholders.values()),
        "sections": sections,
        "tables": tables,
        "jinja": any(item["syntax"] == "jinja" for item in placeholders.values()),
    }


def _replace_in_paragraph(paragraph: Paragraph, mapping: dict[str, str]) -> bool:
    """段落级替换：保留首个 run 的格式，清空其余 run。返回是否有改动。"""
    original = paragraph.text
    new_text = original
    for token, value in mapping.items():
        new_text = new_text.replace(token, value)
    if new_text == original:
        return False
    if paragraph.runs:
        paragraph.runs[0].text = new_text
        for run in paragraph.runs[1:]:
            run.text = ""
    else:
        paragraph.text = new_text
    return True


def _fill_sections(document: DocxDocument, sections: Any) -> list[str]:
    """按标题名插入段落；只做段落级大纲填充，表格追加在文末并提示。"""
    warnings: list[str] = []
    if not isinstance(sections, list):
        return warnings
    body = document.paragraphs
    for section in sections:
        if not isinstance(section, dict) or not section.get("heading"):
            continue
        heading = str(section["heading"]).strip()
        index = next(
            (i for i, paragraph in enumerate(body) if paragraph.text.strip() == heading),
            None,
        )
        if index is None:
            warnings.append(f"未找到章节标题《{heading}》，未插入内容")
            continue
        anchor = body[index + 1] if index + 1 < len(body) else None
        texts = section.get("paragraphs") or []
        bullets = section.get("bullets") or []
        if isinstance(texts, str):
            texts = [texts]
        if isinstance(bullets, str):
            bullets = [bullets]
        for text in texts:
            paragraph = anchor.insert_paragraph_before(str(text)) if anchor else document.add_paragraph(str(text))
            paragraph.style = document.styles["Normal"]
        for text in bullets:
            paragraph = (
                anchor.insert_paragraph_before(str(text), style="List Bullet")
                if anchor
                else document.add_paragraph(str(text), style="List Bullet")
            )
            _ = paragraph
        if section.get("tables"):
            warnings.append(f"章节《{heading}》的表格暂未插入；可用模板占位表格或另存文件")
    return warnings


def fill(path: Path, data: dict[str, Any], output: Path) -> dict[str, Any]:
    warnings: list[str] = []
    schema = inspect(path)
    try:
        if schema["jinja"]:
            context = dict(data)
            fields = data.get("fields")
            if isinstance(fields, dict):
                context.update(fields)
            template = DocxTemplate(str(path))
            template.render(context)
            template.save(str(output))
            # 混合模板：Jinja 之外还可能有 [字段]/【字段】，docxtpl 不会处理它们
            mapping = field_mapping(data)
            if mapping or data.get("sections"):
                document = Document(str(output))
                if mapping:
                    _ = sum(
                        _replace_in_paragraph(paragraph, mapping)
                        for paragraph, _ in _iter_all_paragraphs(document)
                    )
                warnings.extend(_fill_sections(document, data.get("sections")))
                document.save(str(output))
        else:
            document = Document(str(path))
            mapping = field_mapping(data)
            changed = sum(_replace_in_paragraph(paragraph, mapping) for paragraph, _ in _iter_all_paragraphs(document))
            warnings.extend(_fill_sections(document, data.get("sections")))
            if not changed and not data.get("sections"):
                warnings.append("没有匹配到可替换的占位符；请先 template_inspect 查看模板字段")
            document.save(str(output))
    except Exception as exc:
        raise TemplateError(f"DOCX 模板填充失败: {type(exc).__name__}: {exc}") from exc

    remaining = inspect(output)["placeholders"]
    if remaining:
        names = "、".join(item["name"] for item in remaining[:8])
        warnings.append(f"填充后仍有占位符：{names}")
    return {"remaining_placeholders": remaining, "warnings": warnings}
