"""PPTX 模板：检查占位符/表格，按 slide 索引填标题、正文、占位符与表格。

python-pptx 只能可靠地改文本与表格内容，复杂版式、图表、动画不承诺保真。
文本替换尽量保留 run 级格式；填充后回读校验剩余占位符。
"""

from __future__ import annotations

from collections.abc import Iterator
from pathlib import Path
from typing import Any

from pptx import Presentation
from pptx.shapes.base import BaseShape
from pptx.slide import Slide

from app.engine.assistant.templates.errors import TemplateError
from app.engine.assistant.templates.placeholders import field_mapping, find_placeholders


def _iter_text_frames(slide: Slide) -> Iterator[Any]:
    for shape in slide.shapes:
        if shape.has_text_frame:
            yield shape.text_frame
        if getattr(shape, "has_table", False):
            for row in shape.table.rows:
                for cell in row.cells:
                    yield cell.text_frame


def _placeholder_kind(shape: BaseShape) -> str:
    fmt = getattr(shape, "placeholder_format", None)
    if fmt is None:
        return ""
    kind = getattr(fmt, "type", None)
    return getattr(kind, "name", str(kind))


def inspect(path: Path) -> dict[str, Any]:
    presentation = Presentation(str(path))
    slides: list[dict[str, Any]] = []
    all_placeholders: dict[tuple[str, str], dict[str, Any]] = {}
    for index, slide in enumerate(presentation.slides):
        title = slide.shapes.title.text.strip() if slide.shapes.title is not None else ""
        placeholders: list[dict[str, Any]] = []
        for shape in slide.placeholders:
            text = shape.text_frame.text.strip() if shape.has_text_frame else ""
            placeholders.append(
                {
                    "idx": shape.placeholder_format.idx,
                    "name": shape.name,
                    "type": _placeholder_kind(shape),
                    "text": text,
                }
            )
        tables: list[dict[str, Any]] = []
        for shape in slide.shapes:
            if not getattr(shape, "has_table", False):
                continue
            rows = [[cell.text.strip() for cell in row.cells] for row in shape.table.rows]
            tables.append(
                {
                    "index": len(tables),
                    "rows": len(rows),
                    "cols": len(rows[0]) if rows else 0,
                    "headers": rows[0] if rows else [],
                }
            )
        for frame in _iter_text_frames(slide):
            for item in find_placeholders(frame.text):
                key = (item["name"], item["syntax"])
                entry = all_placeholders.setdefault(key, {**item, "where": []})
                where = f"slide_{index}"
                if where not in entry["where"]:
                    entry["where"].append(where)
        slides.append(
            {
                "index": index,
                "title": title,
                "placeholders": placeholders,
                "tables": tables,
            }
        )
    return {
        "kind": "pptx",
        "slides": slides,
        "placeholders": list(all_placeholders.values()),
    }


def _set_text_frame(text_frame: Any, value: Any) -> None:
    """保留首段首个 run 的格式，清掉多余 run；列表值按行拼接。"""
    if value is None:
        return
    text = "\n".join(str(item) for item in value) if isinstance(value, (list, tuple)) else str(value)
    paragraphs = list(text_frame.paragraphs)
    if not paragraphs:
        text_frame.text = text
        return
    first = paragraphs[0]
    if first.runs:
        first.runs[0].text = text
        for run in first.runs[1:]:
            run.text = ""
    else:
        first.text = text
    for paragraph in paragraphs[1:]:
        paragraph._p.getparent().remove(paragraph._p)


def _find_placeholder(slide: Slide, key: str):
    for shape in slide.placeholders:
        if str(shape.placeholder_format.idx) == str(key) or shape.name == key:
            return shape
    return None


def _fill_table(shape: Any, rows: Any) -> list[str]:
    warnings: list[str] = []
    if not isinstance(rows, list) or not rows:
        return warnings
    table = shape.table
    if len(rows) > len(table.rows) or any(len(row) > len(table.columns) for row in rows if isinstance(row, list)):
        warnings.append("表格行数/列数超过模板容量，超出部分未写入")
    for row_index, row in enumerate(rows[: len(table.rows)]):
        if not isinstance(row, list):
            continue
        for col_index, value in enumerate(row[: len(table.columns)]):
            table.cell(row_index, col_index).text = str(value)
    return warnings


def fill(path: Path, data: dict[str, Any], output: Path) -> dict[str, Any]:
    warnings: list[str] = []
    try:
        presentation = Presentation(str(path))
        mapping = field_mapping(data)
        if mapping:
            for slide in presentation.slides:
                for frame in _iter_text_frames(slide):
                    original = frame.text
                    text = original
                    for token, value in mapping.items():
                        text = text.replace(token, value)
                    if text != original:
                        _set_text_frame(frame, text)

        slides_data = data.get("slides")
        if isinstance(slides_data, list):
            for spec in slides_data:
                if not isinstance(spec, dict):
                    continue
                index = spec.get("index", spec.get("slide_index"))
                if not isinstance(index, int) or not 0 <= index < len(presentation.slides):
                    warnings.append(f"幻灯片索引无效：{index}，已跳过")
                    continue
                slide = presentation.slides[index]
                if spec.get("title") is not None and slide.shapes.title is not None:
                    _set_text_frame(slide.shapes.title.text_frame, spec["title"])
                if spec.get("body") is not None:
                    title_shape = slide.shapes.title
                    title_idx = (
                        title_shape.placeholder_format.idx if title_shape is not None else None
                    )
                    body_shape = next(
                        (
                            shape
                            for shape in slide.placeholders
                            if shape.has_text_frame
                            and shape.placeholder_format.idx != title_idx
                        ),
                        None,
                    )
                    if body_shape is not None:
                        _set_text_frame(body_shape.text_frame, spec["body"])
                placeholders = spec.get("placeholders")
                if isinstance(placeholders, dict):
                    for key, value in placeholders.items():
                        shape = _find_placeholder(slide, str(key))
                        if shape is None or not shape.has_text_frame:
                            warnings.append(f"slide {index} 没有占位符 {key}")
                            continue
                        _set_text_frame(shape.text_frame, value)
                table_spec = spec.get("table")
                if table_spec is not None:
                    table_shape = next(
                        (shape for shape in slide.shapes if getattr(shape, "has_table", False)),
                        None,
                    )
                    if table_shape is None:
                        warnings.append(f"slide {index} 没有可填充的表格")
                    else:
                        warnings.extend(_fill_table(table_shape, table_spec))
        presentation.save(str(output))
    except Exception as exc:
        raise TemplateError(f"PPTX 模板填充失败: {type(exc).__name__}: {exc}") from exc

    remaining = inspect(output)["placeholders"]
    if remaining:
        names = "、".join(item["name"] for item in remaining[:8])
        warnings.append(f"填充后仍有占位符：{names}")
    return {"remaining_placeholders": remaining, "warnings": warnings}


__all__ = ["fill", "inspect"]
