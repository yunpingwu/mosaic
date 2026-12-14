"""XLSX parser：工作表标题、Markdown 表格、空表报错与截断标记。"""

from __future__ import annotations

from pathlib import Path

from openpyxl import Workbook

from app.engine.ingestion.ir import load_ir
from app.engine.ingestion.nodes.parsers.xlsx import MAX_ROWS, parse_xlsx


def _make_xlsx(path: Path) -> None:
    workbook = Workbook()
    data = workbook.active
    data.title = "数据"
    data.append(["名称", "数量"])
    data.append(["苹果", 3])
    data.append(["香蕉", 5])
    notes = workbook.create_sheet("备注")
    notes.append(["说明"])
    notes.append(["第二页"])
    workbook.save(path)


def test_xlsx_extracts_sheets_and_tables(upload_dir, work_dir, parser_state) -> None:
    path = upload_dir / "a.xlsx"
    _make_xlsx(path)

    out = parse_xlsx(parser_state(upload_dir, work_dir, [path]))

    assert out["results"][0]["status"] == "ok"
    document = load_ir(Path(out["ir_paths"][0]))
    assert document.source_type == "xlsx"
    assert document.title == "a"
    assert [block.text for block in document.blocks if block.block_type == "title"] == ["数据", "备注"]

    tables = [block for block in document.blocks if block.block_type == "table"]
    assert len(tables) == 2
    assert tables[0].meta["sheet"] == "数据"
    assert "| 名称 | 数量 |" in tables[0].text
    assert "苹果" in tables[0].text
    assert "第二页" in tables[1].text


def test_xlsx_formula_without_cache_is_visible(upload_dir, work_dir, parser_state) -> None:
    path = upload_dir / "formula.xlsx"
    workbook = Workbook()
    sheet = workbook.active
    sheet.title = "公式"
    sheet.append(["名称", "结果"])
    sheet.append(["测试", "=1+1"])
    workbook.save(path)

    out = parse_xlsx(parser_state(upload_dir, work_dir, [path]))

    document = load_ir(Path(out["ir_paths"][0]))
    table = next(block for block in document.blocks if block.block_type == "table")
    assert "=1+1" in table.text


def test_empty_xlsx_fails(upload_dir, work_dir, parser_state) -> None:
    path = upload_dir / "empty.xlsx"
    Workbook().save(path)

    out = parse_xlsx(parser_state(upload_dir, work_dir, [path]))

    assert out["results"][0]["status"] == "failed"
    assert "未解析出内容" in out["results"][0]["error"]


def test_xlsx_truncates_large_sheet(upload_dir, work_dir, parser_state) -> None:
    path = upload_dir / "big.xlsx"
    workbook = Workbook()
    sheet = workbook.active
    sheet.title = "大表"
    for index in range(MAX_ROWS + 5):
        sheet.append([f"行{index}", index])
    workbook.save(path)

    out = parse_xlsx(parser_state(upload_dir, work_dir, [path]))

    document = load_ir(Path(out["ir_paths"][0]))
    table = next(block for block in document.blocks if block.block_type == "table")
    assert table.meta["truncated"] is True
    assert table.meta["rows"] == MAX_ROWS
    assert any("xlsx_truncated_sheet" in warning for warning in document.warnings)
