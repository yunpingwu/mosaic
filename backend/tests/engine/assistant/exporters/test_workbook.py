"""Workbook 渲染：表头/数字格式/日期/列宽/冻结/筛选/汇总公式与模型约束。"""

import datetime as dt

import pytest
from openpyxl import load_workbook
from pydantic import ValidationError

from app.engine.assistant.exporters.errors import ExportError
from app.engine.assistant.exporters.models import Workbook
from app.engine.assistant.exporters.workbook import render_workbook


def _spec() -> dict:
    return {
        "title": "月度指标",
        "theme": "business-blue",
        "sheets": [
            {
                "name": "指标",
                "columns": [
                    {"header": "指标", "type": "text", "width": 18},
                    {"header": "本月", "type": "number"},
                    {"header": "环比", "type": "percent"},
                    {"header": "日期", "type": "date"},
                ],
                "rows": [
                    ["召回率", 0.92, 0.03, "2026-12-01"],
                    ["延迟", 1.2, -0.1, "2026-12-02"],
                ],
                "footer_rows": [["合计", "=SUM(B2:B3)", "", ""]],
            },
            {
                "name": "明细",
                "columns": [{"header": "名称"}, {"header": "数量", "type": "integer"}],
                "rows": [["苹果", 3]],
                "freeze_header": False,
                "auto_filter": False,
            },
        ],
    }


def test_render_workbook(tmp_path) -> None:
    workbook = Workbook.model_validate(_spec())
    output = tmp_path / "book.xlsx"

    result = render_workbook(workbook, output)

    assert result == {"sheets": 2, "rows": 3, "theme": "business-blue", "warnings": []}
    excel = load_workbook(output)
    assert excel.sheetnames == ["指标", "明细"]

    ws = excel["指标"]
    assert ws["A1"].value == "指标"
    assert str(ws["A1"].fill.fgColor.rgb).endswith("1F3864")
    assert ws["A1"].font.bold is True
    assert ws["B2"].number_format == "#,##0.00"
    assert ws["C2"].number_format == "0.00%"
    assert ws["D2"].number_format == "yyyy-mm-dd"
    assert ws["D2"].value == dt.datetime(2026, 12, 1)
    assert ws.freeze_panes == "A2"
    assert ws.auto_filter.ref == "A1:D3", "筛选范围不包含汇总行"
    assert ws["B4"].value == "=SUM(B2:B3)"
    assert ws.column_dimensions["A"].width == 18
    assert ws["A4"].font.bold is True

    detail = excel["明细"]
    assert detail.freeze_panes is None
    assert detail.auto_filter.ref is None


def test_render_workbook_warns_on_bad_date(tmp_path) -> None:
    spec = _spec()
    spec["sheets"][0]["rows"][0][3] = "不是日期"
    workbook = Workbook.model_validate(spec)

    result = render_workbook(workbook, tmp_path / "book.xlsx")

    assert any("日期无法解析" in warning for warning in result["warnings"])


def test_render_workbook_rejects_other_suffix(tmp_path) -> None:
    workbook = Workbook.model_validate(_spec())
    with pytest.raises(ExportError, match="xlsx"):
        render_workbook(workbook, tmp_path / "book.doc")


def test_validation_rejects_bad_sheets() -> None:
    cases = [
        ({"name": "a/b", "columns": [{"header": "x"}]}, "不能包含"),
        ({"name": "数据", "columns": [{"header": "x"}, {"header": "x"}]}, "列标题重复"),
        (
            {
                "name": "数据",
                "columns": [{"header": "x"}, {"header": "y"}],
                "rows": [["只有一列"]],
            },
            "表头是 2 列",
        ),
        (
            {
                "name": "数据",
                "columns": [{"header": "x"}],
                "footer_rows": [["a", "b"]],
            },
            "汇总第 1 行",
        ),
    ]
    for sheet, message in cases:
        with pytest.raises(ValidationError, match=message):
            Workbook.model_validate({"sheets": [sheet]})


def test_validation_rejects_duplicate_sheet_names_and_limits() -> None:
    sheet = {"name": "同名", "columns": [{"header": "x"}]}
    with pytest.raises(ValidationError, match="工作表名重复"):
        Workbook.model_validate({"sheets": [sheet, {**sheet, "name": "同名"}]})

    with pytest.raises(ValidationError, match="1-10 个"):
        Workbook.model_validate({"sheets": []})
    with pytest.raises(ValidationError, match="1-10 个"):
        Workbook.model_validate({"sheets": [{"name": f"表{i}", "columns": [{"header": "x"}]} for i in range(11)]})
