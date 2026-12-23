"""真实 DOCX、源文件与模型视图的边界。"""

import asyncio
from pathlib import Path

import pytest
from docx import Document as Word
from langchain_core.messages import AIMessage, HumanMessage, ToolMessage

from app.engine.assistant import word_source
from app.engine.assistant.context.builder import ContextBuilder
from app.engine.assistant.exporters import Document
from app.engine.assistant.tools import artifacts, exporters, files
from app.engine.assistant.tools.artifacts import Edit
from app.web.services.assistant import artifacts as web

NAME = "reports/活动.docx"
SCOPE = {"workspace": "u1", "task_id": "demo"}


@pytest.fixture
def sample(tmp_path, monkeypatch):
    monkeypatch.setattr(files, "MATERIAL_ROOT", tmp_path)
    monkeypatch.setattr(web, "MATERIAL_ROOT", tmp_path)
    doc = Document.model_validate(
        {
            "title": "活动",
            "toc": False,
            "sections": [
                {
                    "heading": "计划",
                    "level": 1,
                    "blocks": [
                        {"type": "paragraph", "text": "南门集合，12人。"},
                        {"type": "table", "table": {"header": ["位置", "费用"], "rows": [["南门", "300元"]]}},
                    ],
                }
            ],
        }
    )
    _, art = asyncio.run(exporters.document_create.coroutine(document=doc, output_name=NAME, **SCOPE))
    root = tmp_path / "u1/demo"
    return root, ToolMessage(content="完成", artifact=art, name="document_create", tool_call_id="c")


def change(receipt, *edits):
    return asyncio.run(artifacts.artifact_edit.coroutine(filename=NAME, edits=list(edits), messages=[receipt], **SCOPE))


def test_local_edit_and_read(sample):
    root, receipt = sample
    text, ref = asyncio.run(artifacts.artifact_read.coroutine(NAME, "outline", **SCOPE))
    assert "计划" in text and "300元" not in text and ref["revision"] == receipt.artifact["revision"]
    _, art = change(
        receipt,
        Edit(old_string="南门", new_string="北门", replace_all=True),
        Edit(op="delete", old_string="，12人"),
        Edit(op="append", heading="预案", content="延期"),
    )
    assert art["revision"] != receipt.artifact["revision"]
    word = Word(root / NAME)
    assert "北门集合。" in [p.text for p in word.paragraphs] and word.paragraphs[-1].text == "延期"
    assert word.tables[-1].cell(1, 0).text == "北门"
    text, _ = asyncio.run(artifacts.artifact_read.coroutine(NAME, "费用", **SCOPE))
    assert "300元" in text
    assert not change(receipt, Edit(old_string="延期", new_string="取消"))[1]


@pytest.mark.parametrize("target", ["南门", "不存在"])
def test_failed_batch_no_partial_save(sample, target):
    root, receipt = sample
    before = (root / NAME).read_bytes()
    text, art = change(receipt, Edit(old_string="12人", new_string="16人"), Edit(old_string=target, new_string="北门"))
    assert not art and "匹配" in text and (root / NAME).read_bytes() == before
    assert word_source.load_word(root, root / NAME)[1] == receipt.artifact["revision"]


def test_external_change_fails_closed(sample):
    root, receipt = sample
    (root / NAME).write_bytes(b"new")
    assert not change(receipt, Edit(old_string="12人", new_string="16人"))[1]
    assert (root / NAME).read_bytes() == b"new"


def test_rollback_if_publish_fails(sample, monkeypatch):
    root, receipt = sample
    replace = word_source.os.replace

    def fail(src, dest):
        if dest == root / NAME:
            raise OSError("disk")
        replace(src, dest)

    monkeypatch.setattr(word_source.os, "replace", fail)
    assert not change(receipt, Edit(old_string="12人", new_string="16人"))[1]
    assert word_source.load_word(root, root / NAME)[1] == receipt.artifact["revision"]


def test_hidden_sources(sample):
    root, _ = sample
    src = Path(".artifacts") / (NAME + ".json")
    assert (root / src).is_file()
    (root / "alias").symlink_to(root / src)
    for name in [str(src), str(src).upper(), "alias"]:
        with pytest.raises(ValueError):
            files._resolve("u1", "demo", name)
        with pytest.raises(ValueError):
            web.raw_file("demo", 1, name)
    assert [f["rel_path"] for f in web.files("demo", 1)] == [NAME]
    assert ".artifacts" not in asyncio.run(files.list_files.coroutine(**SCOPE))


def test_failure_projection(sample):
    _, success = sample
    q = HumanMessage(content="创建")
    ai = AIMessage(content="", tool_calls=[{"name": "document_create", "args": {"output_name": NAME, "document": {"title": "原稿"}}, "id": "c"}])
    bad = ToolMessage(
        name="document_create",
        tool_call_id="c",
        status="error",
        content="Error invoking tool 'document_create' with kwargs 原稿 with error:\n heading is required",
    )
    build = ContextBuilder().build
    assert "原稿" not in build([q, ai, bad])[-1].text
    assert "heading" in build([q, ai, bad])[-1].text and "原稿" in bad.text
    assert len(build([q, ai, bad, ai, bad, q])) == 4
    view = build([q, ai, bad, ai, success, q])
    assert len(view) == 3 and NAME in view[1].text and "原稿" not in str(view)
    assert "heading" in str(build([q, ai, bad, q, ai, success, q]))
    rejection = bad.model_copy(update={"content": "User rejected the tool call"})
    assert rejection in build([q, ai, rejection, ai, success, q])
    other = success.model_copy(update={"artifact": {**success.artifact, "rel_path": "other.docx"}})
    assert "heading" in str(build([q, ai, bad, ai, other, q]))


def test_rejection_remains_visible_without_raw_document():
    ai = AIMessage(content="", tool_calls=[{"name": "document_create", "args": {"output_name": NAME, "document": {"title": "草稿"}}, "id": "d"}])
    rejection = ToolMessage(
        name="document_create",
        tool_call_id="d",
        status="error",
        content="User rejected the tool call for `document_create` with id d. The tool was not executed.",
    )
    view = ContextBuilder().build([HumanMessage(content="创建"), ai, rejection, HumanMessage(content="继续")])
    assert "拒绝" in view[1].text and NAME in view[1].text and "草稿" not in str(view)


def test_read_paging_and_isolation(sample):
    _, receipt = sample
    text, art = asyncio.run(artifacts.artifact_read.coroutine(NAME, workspace="u1", task_id="different"))
    assert not art and "南门" not in text
    _, art = change(receipt, Edit(op="append", heading="附录", content="正" * 2800 + "最后一行"))
    assert art
    start, _ = asyncio.run(artifacts.artifact_read.coroutine(NAME, **SCOPE))
    end, _ = asyncio.run(artifacts.artifact_read.coroutine(NAME, offset=2400, **SCOPE))
    assert "offset=2400" in start and "最后一行" not in start and "最后一行" in end
