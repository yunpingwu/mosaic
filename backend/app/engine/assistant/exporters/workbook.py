"""Workbook 模型 → XLSX：表头、列宽、数字格式、冻结、筛选、汇总行。

第一版不生成图表/透视表；公式按字符串原样写入（以 ``=`` 开头），由 Excel/
LibreOffice 打开时计算。预览网格对无缓存值的公式显示公式文本，不做假计算。
"""

from __future__ import annotations

import datetime as dt
from pathlib import Path

from openpyxl import Workbook as ExcelWorkbook
from openpyxl.styles import Alignment, Border, Font, PatternFill, Side
from openpyxl.utils import get_column_letter
from openpyxl.worksheet.properties import PageSetupProperties

from app.engine.assistant.exporters.errors import ExportError
from app.engine.assistant.exporters.models import Sheet, SheetColumn, Workbook
from app.engine.assistant.exporters.themes import THEMES, Theme

_NUMBER_FORMATS = {
    "text": "@",
    "integer": "0",
    "number": "#,##0.00",
    "currency": "¥#,##0.00",
    "percent": "0.00%",
    "date": "yyyy-mm-dd",
}


def _number_format(column: SheetColumn) -> str:
    return column.format or _NUMBER_FORMATS[column.type]


def _coerce(value, column: SheetColumn, warnings: list[str], where: str):
    """日期列把 ISO 字符串转成 datetime；解析失败保留文本并留 warning。"""
    if column.type != "date" or not isinstance(value, str) or not value or value.startswith("="):
        return value
    try:
        parsed = dt.datetime.fromisoformat(value)
    except ValueError:
        warnings.append(f"{where} 日期无法解析，按文本写入：{value!r}")
        return value
    if parsed.tzinfo is not None:
        # Excel 不支持带时区的 datetime；统一转 UTC 后去掉 tzinfo
        parsed = parsed.astimezone(dt.UTC).replace(tzinfo=None)
    return parsed


def _display_width(value) -> int:
    return sum(2 if ord(char) > 127 else 1 for char in str(value))


def _fill(color: str) -> PatternFill:
    return PatternFill(fill_type="solid", fgColor=color)


def _font(theme: Theme, *, size: float, bold: bool = False, color: str) -> Font:
    return Font(name=theme.font_cn, size=size, bold=bold, color=color)


def _border(theme: Theme, *, top: str | None = None) -> Border:
    side = Side(style="thin", color=theme.line)
    top_side = Side(style="medium", color=top) if top else side
    return Border(left=side, right=side, top=top_side, bottom=side)


def _alignment(column: SheetColumn) -> Alignment:
    horizontal = "right" if column.type in {"integer", "number", "currency", "percent", "date"} else "left"
    return Alignment(horizontal=horizontal, vertical="center")


def _render_sheet(ws, sheet: Sheet, theme: Theme, warnings: list[str]) -> None:
    header_font = _font(theme, size=11, bold=True, color=theme.on_primary)
    body_font = _font(theme, size=10, color=theme.text)
    footer_font = _font(theme, size=10, bold=True, color=theme.primary)
    header_fill = _fill(theme.primary)
    alt_fill = _fill(theme.surface)
    footer_fill = _fill(theme.surface)
    header_align = Alignment(horizontal="center", vertical="center")

    for column_index, column in enumerate(sheet.columns, start=1):
        cell = ws.cell(row=1, column=column_index, value=column.header)
        cell.font = header_font
        cell.fill = header_fill
        cell.border = _border(theme)
        cell.alignment = header_align

    for row_index, row in enumerate(sheet.rows, start=2):
        for column_index, (column, value) in enumerate(zip(sheet.columns, row, strict=True), start=1):
            cell = ws.cell(
                row=row_index,
                column=column_index,
                value=_coerce(value, column, warnings, f"第 {row_index} 行第 {column_index} 列"),
            )
            cell.font = body_font
            cell.number_format = _number_format(column)
            cell.border = _border(theme)
            cell.alignment = _alignment(column)
            if row_index % 2 == 0:
                cell.fill = alt_fill

    footer_start = len(sheet.rows) + 2
    for offset, row in enumerate(sheet.footer_rows):
        row_index = footer_start + offset
        for column_index, (column, value) in enumerate(zip(sheet.columns, row, strict=True), start=1):
            cell = ws.cell(
                row=row_index,
                column=column_index,
                value=_coerce(value, column, warnings, f"汇总第 {offset + 1} 行第 {column_index} 列"),
            )
            cell.font = footer_font
            cell.fill = footer_fill
            cell.number_format = _number_format(column)
            cell.border = _border(theme, top=theme.primary if offset == 0 else None)
            cell.alignment = _alignment(column)
        ws.row_dimensions[row_index].height = 22

    for column_index, column in enumerate(sheet.columns, start=1):
        if column.width is not None:
            width = column.width
        else:
            values = [column.header]
            values += [row[column_index - 1] for row in sheet.rows]
            values += [row[column_index - 1] for row in sheet.footer_rows]
            width = min(40, max(10, max(_display_width(value) for value in values) + 2))
        ws.column_dimensions[get_column_letter(column_index)].width = width

    if sheet.freeze_header:
        ws.freeze_panes = "A2"
    if sheet.auto_filter:
        last_row = max(1, len(sheet.rows) + 1)
        ws.auto_filter.ref = f"A1:{get_column_letter(len(sheet.columns))}{last_row}"
    ws.sheet_properties.tabColor = theme.accent

    # 打印版式：横向、按宽缩放、重复表头；导出 PDF 时不至于被切得很难看
    ws.page_setup.orientation = "landscape"
    ws.page_setup.fitToWidth = 1
    ws.page_setup.fitToHeight = 0
    ws.sheet_properties.pageSetUpPr = PageSetupProperties(fitToPage=True)
    ws.print_title_rows = "1:1"
    ws.page_margins.left = ws.page_margins.right = 0.3
    ws.page_margins.top = ws.page_margins.bottom = 0.5


def render_workbook(workbook: Workbook, output: Path) -> dict:
    """把 Workbook 渲染成 XLSX，返回工作表/数据行数与 warnings。"""
    if output.suffix.lower() != ".xlsx":
        raise ExportError(f"Workbook 只能输出为 .xlsx：{output.name}")
    theme = THEMES[workbook.theme]
    excel = ExcelWorkbook()
    excel.remove(excel.active)
    warnings: list[str] = []
    for sheet in workbook.sheets:
        worksheet = excel.create_sheet(title=sheet.name)
        _render_sheet(worksheet, sheet, theme, warnings)
    excel.properties.title = workbook.title or "Mosaic Workbook"
    excel.properties.creator = "Mosaic"
    output.parent.mkdir(parents=True, exist_ok=True)
    excel.save(str(output))
    return {
        "sheets": len(workbook.sheets),
        "rows": sum(len(sheet.rows) for sheet in workbook.sheets),
        "theme": workbook.theme,
        "warnings": warnings,
    }
