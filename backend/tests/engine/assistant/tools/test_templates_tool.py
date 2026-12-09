"""模板/导出工具：附件解析 → inspect → fill → export 的落盘闭环。"""

import asyncio
import json

from docx import Document

from app.engine.assistant.tools import files as file_tools
from app.engine.assistant.tools import templates as template_tools

_AID = "att_0123456789abcdef"


def _template(tmp_path):
    source = tmp_path / "report.docx"
    document = Document()
    document.add_heading("报告", level=1)
    document.add_paragraph("标题：{{ title }}")
    document.save(str(source))
    ir = tmp_path / "ir.json"
    ir.write_text(json.dumps({"blocks": [], "heading_tree": {}}), encoding="utf-8")
    return source, ir


def _ref(source, ir) -> dict:
    return {
        "attachment_id": _AID,
        "filename": "report.docx",
        "kind": "docx",
        "status": "ready",
        "pages": 1,
        "ir_path": str(ir),
        "source_path": str(source),
        "error": None,
    }


def test_inspect_fill_export_roundtrip(tmp_path, monkeypatch) -> None:
    source, ir = _template(tmp_path)
    ref = _ref(source, ir)
    monkeypatch.setattr(file_tools, "MATERIAL_ROOT", tmp_path)
    (tmp_path / "u1" / "t1").mkdir(parents=True)

    content, artifact = asyncio.run(
        template_tools.template_inspect.coroutine(attachment_id=_AID, attachments=[ref])
    )
    assert "report.docx" in content and "title" in content
    assert artifact["type"] == "template_schema"

    filled_content, filled_artifact = asyncio.run(
        template_tools.template_fill.coroutine(
            attachment_id=_AID,
            data={"fields": {"title": "毕业论文"}},
            output_name="filled.docx",
            attachments=[ref],
            workspace="u1",
            task_id="t1",
        )
    )
    output = tmp_path / "u1" / "t1" / "filled.docx"
    assert output.is_file()
    assert "filled.docx" in filled_content
    assert filled_artifact["type"] == "artifact"
    assert "毕业论文" in "\n".join(p.text for p in Document(str(output)).paragraphs)

    exported_content, exported_artifact = asyncio.run(
        template_tools.artifact_export.coroutine(
            source="filled.docx",
            format="md",
            workspace="u1",
            task_id="t1",
        )
    )
    exported = tmp_path / "u1" / "t1" / "filled_export.md"
    assert exported.is_file()
    assert "毕业论文" in exported.read_text(encoding="utf-8")
    assert "filled_export.md" in exported_content
    assert exported_artifact["format"] == "md"


def test_fill_rejects_unready_attachment() -> None:
    ref = {
        "attachment_id": _AID,
        "filename": "report.docx",
        "kind": "docx",
        "status": "parsing",
    }

    content, artifact = asyncio.run(
        template_tools.template_fill.coroutine(
            attachment_id=_AID,
            data={},
            attachments=[ref],
            workspace="u1",
            task_id="t1",
        )
    )
    assert "还在解析" in content and artifact == {}
