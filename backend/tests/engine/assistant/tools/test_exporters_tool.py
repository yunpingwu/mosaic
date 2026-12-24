"""deck_create 工具：沙箱落盘、产物元数据与可自愈的参数提示。"""

import asyncio

from PIL import Image

from app.engine.assistant.exporters.models import Deck, Document, Workbook
from app.engine.assistant.tools import exporters as exporter_tools
from app.engine.assistant.tools import files as file_tools


def _deck() -> Deck:
    return Deck.model_validate(
        {
            "title": "测试汇报",
            "slides": [
                {"layout": "cover", "title": "测试汇报", "subtitle": "副标题"},
                {"layout": "bullets", "title": "结论", "bullets": ["要点一", "要点二"]},
            ],
        }
    )


def _document() -> Document:
    return Document.model_validate(
        {
            "title": "测试报告",
            "author": "测试",
            "sections": [
                {"heading": "背景", "level": 1, "blocks": [{"type": "paragraph", "text": "正文。"}]},
            ],
        }
    )


def _workbook() -> Workbook:
    return Workbook.model_validate(
        {
            "title": "测试表格",
            "sheets": [
                {
                    "name": "数据",
                    "columns": [{"header": "名称"}, {"header": "数量", "type": "integer"}],
                    "rows": [["苹果", 3]],
                }
            ],
        }
    )


def test_deck_create_writes_pptx(tmp_path, monkeypatch) -> None:
    monkeypatch.setattr(file_tools, "MATERIAL_ROOT", tmp_path)
    (tmp_path / "u1" / "t1").mkdir(parents=True)

    content, artifact = asyncio.run(
        exporter_tools.deck_create.coroutine(
            deck=_deck(),
            output_name="汇报",
            workspace="u1",
            task_id="t1",
        )
    )

    output = tmp_path / "u1" / "t1" / "汇报.pptx"
    assert output.is_file()
    assert "汇报.pptx" in content and "2 页" in content
    assert artifact["type"] == "artifact"
    assert artifact["format"] == "pptx"
    assert artifact["verification"]["checks"] == {"slides_match": True}
    assert artifact["slides"] == 2
    assert artifact["rel_path"] == "汇报.pptx"
    assert artifact["filename"] == "汇报.pptx"


def test_deck_create_resolves_image_assets_from_task_root(tmp_path, monkeypatch) -> None:
    monkeypatch.setattr(file_tools, "MATERIAL_ROOT", tmp_path)
    root = tmp_path / "u1" / "t1"
    (root / "assets").mkdir(parents=True)
    Image.new("RGB", (200, 100), "steelblue").save(root / "assets" / "a.png")
    deck = Deck.model_validate(
        {
            "title": "配图汇报",
            "slides": [
                {"layout": "cover", "title": "配图汇报"},
                {"layout": "image", "title": "架构", "image": "assets/a.png", "image_caption": "图 1"},
            ],
        }
    )

    content, artifact = asyncio.run(
        exporter_tools.deck_create.coroutine(
            deck=deck,
            output_name="汇报.pptx",
            workspace="u1",
            task_id="t1",
        )
    )

    assert (root / "汇报.pptx").is_file()
    assert "2 页" in content and artifact["slides"] == 2


def test_deck_create_returns_hint_when_image_missing(tmp_path, monkeypatch) -> None:
    monkeypatch.setattr(file_tools, "MATERIAL_ROOT", tmp_path)
    (tmp_path / "u1" / "t1").mkdir(parents=True)
    deck = Deck.model_validate(
        {
            "title": "配图汇报",
            "slides": [{"layout": "image", "title": "架构", "image": "assets/missing.png"}],
        }
    )

    content, artifact = asyncio.run(
        exporter_tools.deck_create.coroutine(
            deck=deck,
            output_name="汇报.pptx",
            workspace="u1",
            task_id="t1",
        )
    )

    assert "图片不存在" in content and "image_import" in content
    assert artifact == {}


def test_deck_create_returns_hint_for_wrong_suffix(tmp_path, monkeypatch) -> None:
    monkeypatch.setattr(file_tools, "MATERIAL_ROOT", tmp_path)
    (tmp_path / "u1" / "t1").mkdir(parents=True)

    content, artifact = asyncio.run(
        exporter_tools.deck_create.coroutine(
            deck=_deck(),
            output_name="汇报.txt",
            workspace="u1",
            task_id="t1",
        )
    )

    assert "pptx" in content
    assert artifact == {}


def test_deck_create_rejects_escape_path(tmp_path, monkeypatch) -> None:
    monkeypatch.setattr(file_tools, "MATERIAL_ROOT", tmp_path)
    (tmp_path / "u1" / "t1").mkdir(parents=True)

    content, artifact = asyncio.run(
        exporter_tools.deck_create.coroutine(
            deck=_deck(),
            output_name="../evil.pptx",
            workspace="u1",
            task_id="t1",
        )
    )

    assert "非法" in content
    assert artifact == {}


def test_document_create_writes_docx(tmp_path, monkeypatch) -> None:
    monkeypatch.setattr(file_tools, "MATERIAL_ROOT", tmp_path)
    (tmp_path / "u1" / "t1").mkdir(parents=True)

    content, artifact = asyncio.run(
        exporter_tools.document_create.coroutine(
            document=_document(),
            output_name="报告",
            workspace="u1",
            task_id="t1",
        )
    )

    output = tmp_path / "u1" / "t1" / "报告.docx"
    assert output.is_file()
    assert "报告.docx" in content and "1 章" in content
    assert artifact["type"] == "artifact"
    assert artifact["format"] == "docx"
    assert artifact["verification"]["checks"] == {"headings_match": True}
    assert artifact["sections"] == 1
    assert artifact["rel_path"] == "报告.docx"


def test_document_create_rejects_wrong_suffix(tmp_path, monkeypatch) -> None:
    monkeypatch.setattr(file_tools, "MATERIAL_ROOT", tmp_path)
    (tmp_path / "u1" / "t1").mkdir(parents=True)

    content, artifact = asyncio.run(
        exporter_tools.document_create.coroutine(
            document=_document(),
            output_name="报告.pptx",
            workspace="u1",
            task_id="t1",
        )
    )

    assert "docx" in content
    assert artifact == {}


def test_document_create_rejects_escape_path(tmp_path, monkeypatch) -> None:
    monkeypatch.setattr(file_tools, "MATERIAL_ROOT", tmp_path)
    (tmp_path / "u1" / "t1").mkdir(parents=True)

    content, artifact = asyncio.run(
        exporter_tools.document_create.coroutine(
            document=_document(),
            output_name="../evil.docx",
            workspace="u1",
            task_id="t1",
        )
    )

    assert "非法" in content
    assert artifact == {}


def test_workbook_create_writes_xlsx(tmp_path, monkeypatch) -> None:
    monkeypatch.setattr(file_tools, "MATERIAL_ROOT", tmp_path)
    (tmp_path / "u1" / "t1").mkdir(parents=True)

    content, artifact = asyncio.run(
        exporter_tools.workbook_create.coroutine(
            workbook=_workbook(),
            output_name="表格",
            workspace="u1",
            task_id="t1",
        )
    )

    output = tmp_path / "u1" / "t1" / "表格.xlsx"
    assert output.is_file()
    assert "表格.xlsx" in content and "1 个工作表" in content
    assert artifact["type"] == "artifact"
    assert artifact["format"] == "xlsx"
    assert artifact["verification"]["checks"] == {"workbook_match": True}
    assert artifact["sheets"] == 1
    assert artifact["rel_path"] == "表格.xlsx"


def test_workbook_create_rejects_wrong_suffix(tmp_path, monkeypatch) -> None:
    monkeypatch.setattr(file_tools, "MATERIAL_ROOT", tmp_path)
    (tmp_path / "u1" / "t1").mkdir(parents=True)

    content, artifact = asyncio.run(
        exporter_tools.workbook_create.coroutine(
            workbook=_workbook(),
            output_name="表格.docx",
            workspace="u1",
            task_id="t1",
        )
    )

    assert "xlsx" in content
    assert artifact == {}


def test_formula_without_cache_and_actual_footer(tmp_path, monkeypatch):
    from app.engine.assistant.exporters.markdown import xlsx_to_markdown

    monkeypatch.setattr(file_tools, "MATERIAL_ROOT", tmp_path)
    workbook = _workbook()
    workbook.sheets[0].footer_rows = [["合计", "=SUM(B2:B2)"], ["目标", 0]]
    _, artifact = asyncio.run(exporter_tools.workbook_create.coroutine(workbook, workspace="u", task_id="t"))
    verification = artifact["verification"]
    assert verification["checks"]["workbook_match"]
    assert any("数据!B3" in line and "=SUM(B2:B2)（公式未计算）" in line for line in verification["summary"])
    assert any("数据!B4" in line and line.endswith(" 0") for line in verification["summary"])
    markdown = xlsx_to_markdown(tmp_path / "u/t/workbook.xlsx")
    assert "=SUM(B2:B2)" in markdown and "| 目标 | 0 |" in markdown


def test_bad_saved_cell_reports_issue_without_losing_write(tmp_path, monkeypatch):
    from openpyxl import load_workbook

    monkeypatch.setattr(file_tools, "MATERIAL_ROOT", tmp_path)
    render = exporter_tools.render_workbook

    def corrupt(spec, path):
        result = render(spec, path)
        book = load_workbook(path)
        book.active["B3"] = 99
        book.save(path)
        return result

    monkeypatch.setattr(exporter_tools, "render_workbook", corrupt)
    workbook = _workbook()
    workbook.sheets[0].footer_rows = [["合计", 3]]
    args = {"workbook": workbook.model_dump(), "workspace": "u", "task_id": "t"}
    call = {"type": "tool_call", "name": "workbook_create", "args": args, "id": "w"}
    msg = asyncio.run(exporter_tools.workbook_create.ainvoke(call))
    assert msg.status == "success" and msg.artifact["change"] == "created"
    assert "数据!B3 内容不符" in msg.text
    assert msg.artifact["verification"]["summary"][-1].endswith(" 99")
    assert not msg.artifact["verification"]["checks"]["workbook_match"]


def test_workbook_verification_distinguishes_formula_text_and_boolean_numbers(tmp_path):
    from openpyxl import load_workbook

    from app.engine.assistant.verification import verify_office

    spec = _workbook()
    spec.sheets[0].rows = [["甲", 1], ["乙", 0.0], ["丙", True], ["丁", False]]
    spec.sheets[0].footer_rows = [["合计", "=SUM(B2:B5)"]]
    path = tmp_path / "typed.xlsx"
    exporter_tools.render_workbook(spec, path)
    assert verify_office(path, spec)["checks"]["workbook_match"]

    book = load_workbook(path)
    for i, value in enumerate([True, False, 1, 0], 2):
        book.active[f"B{i}"] = value
    book.active["B6"].data_type = "s"
    book.save(path)
    evidence = verify_office(path, spec)
    assert not evidence["checks"]["workbook_match"]
    assert evidence["issues"] == [f"数据!B{i} 内容不符" for i in range(2, 7)]


def test_scratch_word_keeps_revision_without_becoming_a_delivery(tmp_path, monkeypatch):
    from langchain_core.messages import ToolMessage

    from app.engine.assistant.tools.artifacts import Edit, artifact_edit
    from app.engine.assistant.turn_artifacts import collect_artifacts
    from app.engine.assistant.workspace.changes import digest

    monkeypatch.setattr(file_tools, "MATERIAL_ROOT", tmp_path)
    name = "scratch/draft.docx"
    scope = {"workspace": "u", "task_id": "t"}
    _, created = asyncio.run(exporter_tools.document_create.coroutine(_document(), output_name=name, **scope))
    first = ToolMessage("已生成", artifact=created, name="document_create", tool_call_id="c")
    edit = Edit(old_string="正文。", new_string="已修改。")
    _, updated = asyncio.run(artifact_edit.coroutine(filename=name, edits=[edit], messages=[first], **scope))
    path = tmp_path / "u/t" / name
    for result in (created, updated):
        assert result["type"] == "internal_write" and result["rel_path"] == name
        assert result["format"] == "docx" and result["filename"] == path.name
        assert result["verification"]["checks"]["headings_match"]
        assert "path" not in result
    assert created["revision"] != updated["revision"]
    assert updated["sha256"] == digest(path) and updated["size"] == path.stat().st_size
    assert not collect_artifacts([first, ToolMessage("已修改", artifact=updated, name="artifact_edit", tool_call_id="e")])
