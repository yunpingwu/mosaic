"""工作区 Office 快速文本预览。精确处理由脚本读取原件。"""

from __future__ import annotations

import re
from pathlib import Path
from typing import Any

from docx import Document
from pptx import Presentation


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
