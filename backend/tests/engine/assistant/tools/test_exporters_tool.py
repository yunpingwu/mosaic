"""deck_create 工具：沙箱落盘、产物元数据与可自愈的参数提示。"""

import asyncio

from app.engine.assistant.exporters.models import Deck, Document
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
    assert artifact["slides"] == 2
    assert artifact["rel_path"] == "汇报.pptx"
    assert artifact["filename"] == "汇报.pptx"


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
