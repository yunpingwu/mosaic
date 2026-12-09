"""XLSX 模板：检查工作表/命名区域/占位符，按单元格或命名区域填值。

openpyxl 保留公式与大部分样式，但保存时可能丢形状/图表；这作为 warning 返回，
不假装无损。命名区域优先，其次是 ``Sheet!A1`` 或当前表 ``A1`` 坐标。
"""

from __future__ import annotations

from pathlib import Path
from typing import Any

from openpyxl import load_workbook
from openpyxl.utils.cell import range_boundaries
from openpyxl.worksheet.worksheet import Worksheet

from app.engine.assistant.templates.errors import TemplateError
from app.engine.assistant.templates.placeholders import field_mapping, find_placeholders


def _cell_value(value: Any) -> str:
    return "" if value is None else str(value)


def inspect(path: Path) -> dict[str, Any]:
    workbook = load_workbook(filename=str(path), data_only=False)
    sheets: list[dict[str, Any]] = []
    placeholders: dict[tuple[str, str], dict[str, Any]] = {}
    for sheet in workbook.worksheets:
        headers: list[str] = []
        if sheet.max_row >= 1:
            headers = [
                _cell_value(sheet.cell(row=1, column=column).value)
                for column in range(1, min(sheet.max_column, 20) + 1)
            ]
        for row in sheet.iter_rows():
            for cell in row:
                if not isinstance(cell.value, str):
                    continue
                for item in find_placeholders(cell.value):
                    key = (item["name"], item["syntax"])
                    entry = placeholders.setdefault(key, {**item, "where": []})
                    where = f"{sheet.title}!{cell.coordinate}"
                    if where not in entry["where"]:
                        entry["where"].append(where)
        sheets.append(
            {
                "name": sheet.title,
                "max_row": sheet.max_row,
                "max_column": sheet.max_column,
                "headers": headers,
                "tables": list(sheet.tables.keys()),
            }
        )
    return {
        "kind": "xlsx",
        "sheets": sheets,
        "named_ranges": list(workbook.defined_names.keys()),
        "placeholders": list(placeholders.values()),
    }


def _write_named_range(workbook, name: str, value: Any) -> bool:
    if name not in workbook.defined_names:
        return False
    definition = workbook.defined_names[name]
    written = False
    for sheet_name, cell_range in definition.destinations:
        min_col, min_row, _, _ = range_boundaries(cell_range)
        workbook[sheet_name].cell(row=min_row, column=min_col, value=value)
        written = True
    return written


def _write_cell(workbook, key: str, value: Any) -> None:
    if "!" in key:
        sheet_name, coordinate = key.split("!", 1)
        sheet: Worksheet = workbook[sheet_name]
    else:
        sheet = workbook.active
        coordinate = key
    sheet[coordinate] = value


def fill(path: Path, data: dict[str, Any], output: Path) -> dict[str, Any]:
    warnings: list[str] = []
    try:
        workbook = load_workbook(filename=str(path), data_only=False)
        mapping = field_mapping(data)
        if mapping:
            for sheet in workbook.worksheets:
                for row in sheet.iter_rows():
                    for cell in row:
                        if not isinstance(cell.value, str):
                            continue
                        text = cell.value
                        for token, value in mapping.items():
                            text = text.replace(token, value)
                        if text != cell.value:
                            cell.value = text

        cells = data.get("cells")
        if isinstance(cells, dict):
            for key, value in cells.items():
                try:
                    _write_cell(workbook, str(key), value)
                except (KeyError, ValueError) as exc:
                    warnings.append(f"单元格 {key} 写入失败：{exc}")

        named = data.get("named_ranges")
        if isinstance(named, dict):
            for name, value in named.items():
                if not _write_named_range(workbook, str(name), value):
                    warnings.append(f"命名区域不存在：{name}")

        workbook.save(str(output))
    except Exception as exc:
        raise TemplateError(f"XLSX 模板填充失败: {type(exc).__name__}: {exc}") from exc

    warnings.append("openpyxl 保存可能丢失形状/图表等非单元格内容")
    remaining = inspect(output)["placeholders"]
    if remaining:
        names = "、".join(item["name"] for item in remaining[:8])
        warnings.append(f"填充后仍有占位符：{names}")
    return {"remaining_placeholders": remaining, "warnings": warnings}


__all__ = ["fill", "inspect"]
