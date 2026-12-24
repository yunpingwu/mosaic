"""Markdown 解析与 docx/pptx/xlsx 生成，以及 Office 文档反向抽成 Markdown。

只覆盖智能体常见产出：标题、段落、列表、代码块、简单表格；不追求完整 CommonMark。
"""

from __future__ import annotations

import re
from pathlib import Path
from typing import Any

from docx import Document
from docx.shared import Pt
from openpyxl import Workbook
from pptx import Presentation
from pptx.util import Inches

_HEADING_RE = re.compile(r"^(#{1,6})\s+(.*)$")
_BULLET_RE = re.compile(r"^\s*[-*+]\s+(.*)$")
_NUMBERED_RE = re.compile(r"^\s*\d+[.)]\s+(.*)$")


def parse_markdown(text: str) -> list[dict[str, Any]]:
    """把 Markdown 解析成块：heading/paragraph/bullet/code/table。"""
    blocks: list[dict[str, Any]] = []
    lines = text.splitlines()
    index = 0
    paragraph: list[str] = []

    def flush_paragraph() -> None:
        nonlocal paragraph
        if paragraph:
            blocks.append({"kind": "paragraph", "text": "\n".join(paragraph).strip()})
            paragraph = []

    while index < len(lines):
        line = lines[index]
        stripped = line.strip()
        if stripped.startswith("```"):
            flush_paragraph()
            language = stripped[3:].strip()
            index += 1
            code_lines: list[str] = []
            while index < len(lines) and not lines[index].strip().startswith("```"):
                code_lines.append(lines[index])
                index += 1
            index += 1
            blocks.append({"kind": "code", "language": language, "text": "\n".join(code_lines)})
            continue
        if stripped.startswith("|"):
            flush_paragraph()
            rows: list[list[str]] = []
            while index < len(lines) and lines[index].strip().startswith("|"):
                cells = [cell.strip() for cell in lines[index].strip().strip("|").split("|")]
                if not all(re.fullmatch(r":?-{2,}:?", cell or "-") for cell in cells):
                    rows.append(cells)
                index += 1
            if rows:
                blocks.append({"kind": "table", "rows": rows})
            continue
        match = _HEADING_RE.match(stripped)
        if match:
            flush_paragraph()
            blocks.append(
                {"kind": "heading", "level": len(match.group(1)), "text": match.group(2).strip()}
            )
            index += 1
            continue
        match = _BULLET_RE.match(line) or _NUMBERED_RE.match(line)
        if match:
            flush_paragraph()
            blocks.append({"kind": "bullet", "text": match.group(1).strip()})
            index += 1
            continue
        if not stripped:
            flush_paragraph()
            index += 1
            continue
        paragraph.append(stripped)
        index += 1
    flush_paragraph()
    return blocks


def markdown_to_docx(text: str, output: Path) -> None:
    document = Document()
    for block in parse_markdown(text):
        kind = block["kind"]
        if kind == "heading":
            document.add_heading(block["text"], level=min(block["level"], 4))
        elif kind == "paragraph":
            document.add_paragraph(block["text"])
        elif kind == "bullet":
            document.add_paragraph(block["text"], style="List Bullet")
        elif kind == "code":
            paragraph = document.add_paragraph()
            run = paragraph.add_run(block["text"])
            run.font.name = "Consolas"
            run.font.size = Pt(9)
        elif kind == "table":
            rows = block["rows"]
            columns = max(len(row) for row in rows)
            table = document.add_table(rows=len(rows), cols=columns)
            table.style = "Table Grid"
            for row_index, row in enumerate(rows):
                for column_index, value in enumerate(row):
                    table.cell(row_index, column_index).text = value
    document.save(str(output))


def markdown_to_pptx(text: str, output: Path) -> None:
    blocks = parse_markdown(text)
    presentation = Presentation()
    layout = presentation.slide_layouts[1]  # Title and Content
    groups: list[dict[str, Any]] = []
    current: dict[str, Any] | None = None
    for block in blocks:
        if block["kind"] == "heading" and block["level"] <= 2:
            current = {"title": block["text"], "body": []}
            groups.append(current)
            continue
        if current is None:
            current = {"title": "内容", "body": []}
            groups.append(current)
        current["body"].append(block)
    if not groups:
        groups.append({"title": "内容", "body": []})

    for group in groups:
        slide = presentation.slides.add_slide(layout)
        title_shape = slide.shapes.title
        if title_shape is not None:
            title_shape.text = group["title"]
        title_idx = title_shape.placeholder_format.idx if title_shape is not None else None
        body_shape = next(
            (
                shape
                for shape in slide.placeholders
                if shape.has_text_frame and shape.placeholder_format.idx != title_idx
            ),
            None,
        )
        lines: list[str] = []
        tables: list[list[list[str]]] = []
        for block in group["body"]:
            if block["kind"] in ("paragraph", "bullet"):
                lines.append(block["text"])
            elif block["kind"] == "code":
                lines.extend(block["text"].splitlines()[:8])
            elif block["kind"] == "table":
                tables.append(block["rows"])
        if body_shape is not None:
            if lines:
                body_shape.text_frame.text = "\n".join(lines)
            else:
                body_shape.text_frame.text = ""
        if tables:
            rows = tables[0]
            columns = max(len(row) for row in rows)
            shape = slide.shapes.add_table(
                len(rows), columns, Inches(0.6), Inches(1.6), Inches(8.8), Inches(0.4 * len(rows))
            )
            for row_index, row in enumerate(rows):
                for column_index, value in enumerate(row):
                    shape.table.cell(row_index, column_index).text = value
    presentation.save(str(output))


def markdown_to_xlsx(text: str, output: Path) -> None:
    blocks = parse_markdown(text)
    workbook = Workbook()
    default = workbook.active
    tables = [block["rows"] for block in blocks if block["kind"] == "table"]
    if not tables:
        default.title = "内容"
        for row_index, block in enumerate(blocks, start=1):
            default.cell(row=row_index, column=1, value=block.get("text", ""))
    else:
        workbook.remove(default)
        for index, rows in enumerate(tables, start=1):
            sheet = workbook.create_sheet(f"表{index}")
            for row_index, row in enumerate(rows, start=1):
                for column_index, value in enumerate(row, start=1):
                    sheet.cell(row=row_index, column=column_index, value=value)
    workbook.save(str(output))


def docx_to_markdown(path: Path) -> str:
    document = Document(str(path))
    lines: list[str] = []
    for paragraph in document.paragraphs:
        text = paragraph.text.strip()
        if not text:
            continue
        style = paragraph.style.name if paragraph.style is not None else ""
        match = re.match(r"Heading\s*(\d)", style or "", re.IGNORECASE)
        if match:
            lines.append(f"{'#' * int(match.group(1))} {text}")
        else:
            lines.append(text)
    for table in document.tables:
        rows = [[cell.text.strip() for cell in row.cells] for row in table.rows]
        if rows:
            lines.append("")
            lines.append("| " + " | ".join(rows[0]) + " |")
            lines.append("| " + " | ".join("---" for _ in rows[0]) + " |")
            for row in rows[1:]:
                lines.append("| " + " | ".join(row) + " |")
    return "\n\n".join(lines)


def pptx_to_markdown(path: Path) -> str:
    presentation = Presentation(str(path))
    lines: list[str] = []
    for index, slide in enumerate(presentation.slides, start=1):
        title = slide.shapes.title.text.strip() if slide.shapes.title is not None else f"Slide {index}"
        lines.append(f"## {title}")
        for shape in slide.shapes:
            if shape.has_text_frame and shape is not slide.shapes.title:
                text = shape.text_frame.text.strip()
                if text:
                    lines.extend(f"- {line}" for line in text.splitlines() if line.strip())
            if getattr(shape, "has_table", False):
                rows = [[cell.text.strip() for cell in row.cells] for row in shape.table.rows]
                if rows:
                    lines.append("")
                    lines.append("| " + " | ".join(rows[0]) + " |")
                    lines.append("| " + " | ".join("---" for _ in rows[0]) + " |")
                    for row in rows[1:]:
                        lines.append("| " + " | ".join(row) + " |")
    return "\n\n".join(lines)


def xlsx_to_markdown(path: Path) -> str:
    from contextlib import closing

    from openpyxl import load_workbook

    lines: list[str] = []
    with (
        closing(load_workbook(path, read_only=True, data_only=True)) as cached,
        closing(load_workbook(path, read_only=True)) as formulas,
    ):
        for sheet, source in zip(cached.worksheets, formulas.worksheets, strict=True):
            lines.append(f"## {sheet.title}")
            rows = sheet.iter_rows(max_row=200, values_only=True)
            originals = source.iter_rows(max_row=200, values_only=True)
            for i, (values, raw) in enumerate(zip(rows, originals, strict=True)):
                cells = [_cell_text(v if v is not None else original) for v, original in zip(values, raw, strict=True)]
                lines.append("| " + " | ".join(cells) + " |")
                if i == 0:
                    lines.append("| " + " | ".join("---" for _ in cells) + " |")
    return "\n\n".join(lines)


def _cell_text(value: Any) -> str:
    return "" if value is None else str(value).replace("\n", " ")


__all__ = [
    "docx_to_markdown",
    "markdown_to_docx",
    "markdown_to_pptx",
    "markdown_to_xlsx",
    "parse_markdown",
    "pptx_to_markdown",
    "xlsx_to_markdown",
]
