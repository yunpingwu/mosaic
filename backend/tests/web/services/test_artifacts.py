"""产物列表、预览描述、Office→PDF 缓存与二进制流头。"""

import asyncio

import pytest
from openpyxl import Workbook as ExcelWorkbook

from app.engine.assistant.exporters.errors import ExportError
from app.engine.assistant.exporters.models import Workbook
from app.engine.assistant.exporters.workbook import render_workbook
from app.web.exceptions.assistant import ArtifactPreviewUnavailable
from app.web.services.assistant import artifacts


def _task_root(tmp_path, monkeypatch):
    root = tmp_path / "u1" / "t1"
    root.mkdir(parents=True)
    monkeypatch.setattr(artifacts, "MATERIAL_ROOT", tmp_path)
    return root


def test_files_hides_internal_workspaces(tmp_path, monkeypatch) -> None:
    root = tmp_path / "u1" / "t1"
    (root / "scratch").mkdir(parents=True)
    (root / "tool_results").mkdir()
    (root / "assets").mkdir()
    (root / "artifacts").mkdir()
    (root / "scratch" / "笔记.md").write_text("中间稿", encoding="utf-8")
    (root / "tool_results" / "call_1.md").write_text("外溢缓存", encoding="utf-8")
    (root / "assets" / "img_x.png").write_bytes(b"png")
    (root / "artifacts" / "报告.md").write_text("成品", encoding="utf-8")
    (root / "结题报告.docx").write_bytes(b"docx")
    monkeypatch.setattr(artifacts, "MATERIAL_ROOT", tmp_path)

    items = artifacts.files("t1", user_id=1)

    assert [item["rel_path"] for item in items] == ["artifacts/报告.md", "结题报告.docx"]


def test_files_rejects_task_id_escape(tmp_path, monkeypatch) -> None:
    monkeypatch.setattr(artifacts, "MATERIAL_ROOT", tmp_path)
    with pytest.raises(ValueError, match="task_id 非法"):
        artifacts.files("../t2", user_id=1)


def test_preview_text_markdown_and_csv(tmp_path, monkeypatch) -> None:
    root = _task_root(tmp_path, monkeypatch)
    (root / "a.md").write_text("# 标题\n\n正文", encoding="utf-8")
    (root / "b.csv").write_text("名称,数量\n苹果,3\n", encoding="utf-8")

    markdown = asyncio.run(artifacts.preview_file("t1", 1, "a.md"))
    table = asyncio.run(artifacts.preview_file("t1", 1, "b.csv"))

    assert markdown["kind"] == "markdown" and "正文" in markdown["content"]
    assert table["kind"] == "table" and table["rows"] == [["名称", "数量"], ["苹果", "3"]]


def test_preview_xlsx_sheets(tmp_path, monkeypatch) -> None:
    root = _task_root(tmp_path, monkeypatch)
    workbook = ExcelWorkbook()
    workbook.active.title = "数据"
    workbook.active.append(["名称", "数量"])
    workbook.active.append(["苹果", 3])
    workbook.create_sheet("备注").append(["说明"])
    workbook.save(root / "a.xlsx")

    descriptor = asyncio.run(artifacts.preview_file("t1", 1, "a.xlsx"))

    assert descriptor["kind"] == "sheet"
    assert [sheet["name"] for sheet in descriptor["sheets"]] == ["数据", "备注"]
    assert descriptor["sheets"][0]["rows"][1] == ["苹果", "3"]


def test_preview_generated_xlsx_shows_formula_without_cache(tmp_path, monkeypatch) -> None:
    root = _task_root(tmp_path, monkeypatch)
    workbook = Workbook.model_validate(
        {
            "sheets": [
                {
                    "name": "数据",
                    "columns": [{"header": "名称"}, {"header": "数量", "type": "integer"}],
                    "rows": [["苹果", 3], ["香蕉", 5]],
                    "footer_rows": [["合计", "=SUM(B2:B3)"]],
                }
            ]
        }
    )
    render_workbook(workbook, root / "a.xlsx")

    descriptor = asyncio.run(artifacts.preview_file("t1", 1, "a.xlsx"))

    assert descriptor["sheets"][0]["rows"][-1] == ["合计", "=SUM(B2:B3)"]


def test_preview_office_falls_back_to_download(tmp_path, monkeypatch) -> None:
    root = _task_root(tmp_path, monkeypatch)
    (root / "a.docx").write_bytes(b"docx")

    def fail(*_args, **_kwargs):
        raise ExportError("服务器未安装 LibreOffice")

    monkeypatch.setattr(artifacts, "to_pdf", fail)

    descriptor = asyncio.run(artifacts.preview_file("t1", 1, "a.docx"))

    assert descriptor["kind"] == "download"
    assert "LibreOffice" in descriptor["reason"]


def test_preview_office_converts_and_caches(tmp_path, monkeypatch) -> None:
    root = _task_root(tmp_path, monkeypatch)
    (root / "a.docx").write_bytes(b"docx")
    calls = {"n": 0}

    def fake_pdf(source, output, *, profile_dir=None, timeout_seconds=120):
        calls["n"] += 1
        output.parent.mkdir(parents=True, exist_ok=True)
        output.write_bytes(b"%PDF-1.4\n")

    monkeypatch.setattr(artifacts, "to_pdf", fake_pdf)

    descriptor = asyncio.run(artifacts.preview_file("t1", 1, "a.docx"))
    first = asyncio.run(artifacts.preview_pdf("t1", 1, "a.docx"))
    second = asyncio.run(artifacts.preview_pdf("t1", 1, "a.docx"))

    assert descriptor["kind"] == "pdf" and descriptor["url"].startswith("/assistant/file/preview.pdf?")
    assert first == second and first.is_file()
    assert calls["n"] == 1, "同一内容哈希只应转换一次"


def test_preview_pdf_requires_office_and_maps_conversion_error(tmp_path, monkeypatch) -> None:
    root = _task_root(tmp_path, monkeypatch)
    (root / "a.md").write_text("正文", encoding="utf-8")
    with pytest.raises(ValueError, match="不是 Office"):
        asyncio.run(artifacts.preview_pdf("t1", 1, "a.md"))

    (root / "a.docx").write_bytes(b"docx")

    def fail(*_args, **_kwargs):
        raise ExportError("转换失败")

    monkeypatch.setattr(artifacts, "to_pdf", fail)
    with pytest.raises(ArtifactPreviewUnavailable, match="转换失败"):
        asyncio.run(artifacts.preview_pdf("t1", 1, "a.docx"))


def test_raw_file_headers_and_traversal(tmp_path, monkeypatch) -> None:
    root = _task_root(tmp_path, monkeypatch)
    (root / "a.pdf").write_bytes(b"%PDF-1.4")
    (root / "a.html").write_text("<script>alert(1)</script>", encoding="utf-8")

    pdf = artifacts.raw_file("t1", 1, "a.pdf")
    html = artifacts.raw_file("t1", 1, "a.html")
    forced = artifacts.raw_file("t1", 1, "a.pdf", download=True)

    assert pdf["media_type"] == "application/pdf"
    assert pdf["headers"]["Content-Disposition"].startswith("inline")
    assert html["headers"]["Content-Disposition"].startswith("attachment")
    assert forced["headers"]["Content-Disposition"].startswith("attachment")
    assert pdf["headers"]["X-Content-Type-Options"] == "nosniff"

    with pytest.raises(ValueError, match="非法路径片段|越出任务沙箱"):
        artifacts.raw_file("t1", 1, "../t2/a.pdf")
