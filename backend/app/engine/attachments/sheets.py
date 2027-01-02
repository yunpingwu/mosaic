"""按原始坐标核对 Excel 预览中缺失的数据。"""

from contextlib import closing
from pathlib import Path

from openpyxl import load_workbook
from openpyxl.utils import get_column_letter, range_boundaries


def read_range(path: Path, sheet: str, cell_range: str) -> str:
    try:
        left, top, right, bottom = range_boundaries(cell_range)
        if not (1 <= left <= right <= 16384 and 1 <= top <= bottom <= 1048576):
            raise ValueError
    except (TypeError, ValueError):
        raise ValueError("请指定有效的单元格范围，例如 A1:C10") from None
    if (right - left + 1) * (bottom - top + 1) > 4096:
        raise ValueError("一次最多读取 4096 个单元格")
    with (
        closing(load_workbook(path, read_only=True)) as formulas,
        closing(load_workbook(path, read_only=True, data_only=True)) as values,
    ):
        sheet = sheet or formulas.sheetnames[0]
        if sheet not in formulas.sheetnames:
            raise ValueError("工作表不存在，请用 attachment_outline 查阅目录")
        bounds = dict(min_row=top, max_row=bottom, min_col=left, max_col=right)
        rows = formulas[sheet].iter_rows(**bounds)
        cached = values[sheet].iter_rows(**bounds, values_only=True)
        ws = formulas[sheet]
        extent = f"工作表声明范围 {ws.calculate_dimension()}，" if ws.max_row and ws.max_column else ""
        lines = [f"{sheet}!{cell_range}（{extent}仅列出所选范围内非空单元格）"]
        size = len(lines[0])
        for r, (row, data) in enumerate(zip(rows, cached, strict=True), top):
            for c, (cell, value) in enumerate(zip(row, data, strict=True), left):
                if cell.value is None:
                    continue
                line = f"{get_column_letter(c)}{r}: {cell.value}"
                if cell.data_type == "f":
                    line += f"（缓存值 {value}）" if value is not None else "（无缓存值）"
                size += len(line) + 1
                if size > 30_000:
                    raise ValueError("结果过长，请缩小单元格范围")
                lines.append(line)
        return "\n".join(lines)
