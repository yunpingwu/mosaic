"""XLSX 并行解析节点：openpyxl 只读流式读取，每个工作表一个表格块。

聊天附件与知识库共用同一份 IR：同时读取缓存值和公式，不保留
样式与图表。大表按行列上限截断并写 warning，避免把几万行灌进 IR 与模型上下文。
"""

from __future__ import annotations

from pathlib import Path
from zipfile import BadZipFile

from lxml.etree import XMLSyntaxError
from openpyxl import load_workbook
from openpyxl.utils.exceptions import InvalidFileException

from app.engine.core import logger
from app.engine.ingestion.ir import (
    DocumentBuilder,
    IngestionError,
    doc_id_for,
    failed_result,
    ok_result,
    write_ir,
)
from app.engine.ingestion.pipeline.state import ParserState
from app.engine.ingestion.utils.table_text import rows_to_markdown

# 单表上限：200 行 × 30 列足够覆盖“看一眼数据”的场景，超出部分只标 truncated
MAX_ROWS = 200
MAX_COLS = 30
MAX_CELL_CHARS = 200


def parse_xlsx(state: ParserState) -> dict:
    work_dir = Path(state["work_dir"])
    upload_dir = Path(state["upload_dir"])
    kb_id = state.get("kb_id", "")
    ir_paths: list[str] = []
    results: list[dict] = []

    for raw_path in state["paths"]:
        path = Path(raw_path)
        doc_id = doc_id_for(path, upload_dir, kb_id)
        try:
            builder = DocumentBuilder(
                doc_id=doc_id,
                source_path=str(path),
                source_type="xlsx",
                title=path.stem,
                parser="xlsx",
            )
            _extract_xlsx(path, builder)
            document = builder.build()
            ir_path = write_ir(document, work_dir / doc_id / "ir.json")
        except (IngestionError, OSError, ValueError, KeyError, InvalidFileException, BadZipFile, XMLSyntaxError) as exc:
            logger.warning(f"XLSX 解析失败: {path}: {exc}")
            results.append(failed_result(str(path), doc_id, f"XLSX 解析失败: {exc}"))
            continue
        ir_paths.append(str(ir_path))
        results.append(ok_result(str(path), doc_id, ir_path))

    return {"ir_paths": ir_paths, "results": results}


def _extract_xlsx(path: Path, builder: DocumentBuilder) -> None:
    values = load_workbook(filename=str(path), read_only=True, data_only=True)
    formulas = load_workbook(filename=str(path), read_only=True, data_only=False)
    try:
        for value_sheet, formula_sheet in zip(values.worksheets, formulas.worksheets, strict=True):
            rows, width, truncated = _sheet_rows(value_sheet, formula_sheet)
            if not rows and not truncated:
                builder.warnings.append(f"xlsx_empty_sheet:{value_sheet.title}")
                continue
            if truncated:
                builder.warnings.append(f"xlsx_truncated_sheet:{value_sheet.title}")
            builder.heading(value_sheet.title, 1)
            builder.table(
                rows_to_markdown(rows) or "预览范围内无数据",
                meta={
                    "format": "markdown",
                    "sheet": value_sheet.title,
                    "rows": len(rows),
                    "cols": width,
                    "truncated": truncated,
                },
            )
    finally:
        values.close()
        formulas.close()
    if not builder.blocks:
        raise IngestionError(f"XLSX 未解析出内容: {path}")


def _sheet_rows(value_sheet, formula_sheet) -> tuple[list[list[str]], int, bool]:
    """读单表：同时展示公式和可用缓存值；跳过空行、截断超限。"""
    rows: list[list[str]] = []
    truncated = False
    value_rows = value_sheet.iter_rows(values_only=True)
    formula_rows = formula_sheet.iter_rows(values_only=True)
    for index, (value_row, formula_row) in enumerate(zip(value_rows, formula_rows, strict=False), start=1):
        if index > MAX_ROWS:
            truncated = True
            break
        if len(value_row) > MAX_COLS:
            truncated = True
        values: list[str] = []
        for value, formula in zip(value_row[:MAX_COLS], formula_row[:MAX_COLS], strict=False):
            if isinstance(formula, str) and formula.startswith("="):
                values.append(_cell_text(formula) + (f"（缓存值 {_cell_text(value)}）" if value is not None else ""))
            else:
                values.append(_cell_text(value))
        if any(values):
            rows.append(values)
    if not rows:
        return [], 0, truncated

    width = max(len(row) for row in rows)
    for row in rows:
        row.extend([""] * (width - len(row)))
    while width and all(not row[width - 1] for row in rows):
        width -= 1
    return [row[:width] for row in rows], width, truncated


def _cell_text(value: object) -> str:
    if value is None:
        return ""
    text = str(value).replace("\r\n", " ").replace("\n", " ").strip()
    if len(text) > MAX_CELL_CHARS:
        return text[:MAX_CELL_CHARS] + "…"
    return text


__all__ = ["parse_xlsx"]
