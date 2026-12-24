"""只记录落盘后实际核对的事实，不改变写入状态。"""

from contextlib import closing
from math import isclose
from pathlib import Path

from .exporters.models import Deck, Document, Workbook


def verify_content(result: dict, expected: str, text: str | None = None) -> None:
    if "sha256" in result:
        match = result["sha256"] == expected
        evidence = {"checks": {"content_match": match}, "issues": [] if match else ["文件内容与预期写入不一致"]}
        if match and text is not None and result.get("type") == "artifact":
            evidence["summary"] = ["本次写入摘录：" + (text if len(text) <= 400 else text[:200] + "…" + text[-200:])]
        result["verification"] = evidence


def verify_office(path: Path, spec: Deck | Document | Workbook) -> dict:
    try:
        if isinstance(spec, Workbook):
            return _workbook(path, spec)
        if isinstance(spec, Deck):
            from pptx import Presentation

            slides = Presentation(path).slides
            match = len(slides) == len(spec.slides) and all(
                not item.title or any(shape.has_text_frame and shape.text == item.title for shape in slide.shapes)
                for slide, item in zip(slides, spec.slides, strict=True)
            )
            return {"checks": {"slides_match": match}, "summary": [f"{len(slides)} 页"], "issues": [] if match else ["页数或页面标题不符"]}

        from docx import Document as read_docx

        doc = read_docx(path)
        headings = [p.text for p in doc.paragraphs if p.style.name in {"Heading 1", "Heading 2", "Heading 3"}]
        match = headings == [section.heading for section in spec.sections]
        return {
            "checks": {"headings_match": match},
            "summary": [f"{len(headings)} 章", *[h[:80] for h in headings[:5]]],
            "issues": [] if match else ["章节标题不符"],
        }
    except Exception:
        # 写入已完成，解析异常不能让调用方误以为可以安全重做。
        return {"checks": {}, "issues": ["无法回读文件，内容尚未确认"]}


def _workbook(path: Path, spec: Workbook) -> dict:
    from openpyxl import load_workbook
    from openpyxl.utils import get_column_letter

    from .exporters.workbook import _coerce

    issues, summary = [], []
    with closing(load_workbook(path, read_only=True)) as book:
        if book.sheetnames != [s.name for s in spec.sheets]:
            issues.append("工作表名称或顺序不符")
        for sheet in spec.sheets:
            if sheet.name not in book:
                continue
            ws = book[sheet.name]
            header = [col.header for col in sheet.columns]
            expected = [header, *sheet.rows, *sheet.footer_rows]
            if ws.max_row != len(expected) or ws.max_column != len(header):
                issues.append(f"{sheet.name} 行列数不符")
                continue
            if len(summary) < 12:
                summary.append(f"{sheet.name} 数据行数 {len(sheet.rows)}（第 2 行起）")
            for i, (cells, row) in enumerate(zip(ws.rows, expected, strict=True), 1):
                for j, (cell, value, col) in enumerate(zip(cells, row, sheet.columns, strict=True), 1):
                    actual = cell.value
                    target = _coerce(value, col, [], "") if i > 1 else value
                    match = actual == target or (actual is None and target == "")
                    if isinstance(target, bool) or isinstance(actual, bool):
                        match = actual is target
                    elif isinstance(target, str) and target.startswith("=") and len(target) > 1:
                        match = match and cell.data_type == "f"
                    elif isinstance(target, float) and isinstance(actual, (int, float)):
                        match = isclose(target, actual, rel_tol=1e-15)
                    address = f"{sheet.name}!{get_column_letter(j)}{i}"
                    if not match and len(issues) < 5:
                        issues.append(f"{address} 内容不符")
                    if i > len(sheet.rows) + 1 and actual is not None and len(summary) < 12:
                        # openpyxl 新写入的公式没有计算缓存。
                        suffix = "（公式未计算）" if cell.data_type == "f" else ""
                        summary.append(f"{address} {col.header} [{cell.number_format}] {str(actual)[:100]}{suffix}")
    return {"checks": {"workbook_match": not issues}, "summary": summary, "issues": issues[:5]}
