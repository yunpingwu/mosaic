"""走真实 ToolCall 路径，检查执行状态、业务结果和 Trace，而非只断言提示文字。"""

import asyncio
import hashlib
from contextlib import asynccontextmanager
from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest
from langchain_core.messages import ToolMessage

from app.engine.assistant.tools import attachments, files, images, knowledge, web
from app.engine.assistant.tools.receipts import tool_outcome
from app.engine.trace import llm_usage


def invoke(tool, **args):
    llm_usage.attach_handler()
    msg = asyncio.run(tool.ainvoke({"type": "tool_call", "name": tool.name, "id": "one", "args": args}))
    step = llm_usage.get_handler().steps[-1]
    assert isinstance(msg, ToolMessage)
    assert step.tool_call_id == msg.tool_call_id == "one"
    assert step.meta["outcome"] == tool_outcome(msg)
    assert step.status == ("ok" if msg.status == "success" else "error")
    return msg


@pytest.mark.parametrize(
    ("tool", "args"),
    [
        (attachments.attachment_read, {"attachment_id": "a", "attachments": [{"attachment_id": "a", "status": "failed"}]}),
        (attachments.attachment_outline, {"attachment_id": "missing"}),
        (knowledge.knowledge_search, {"query": "q", "kb_id": "missing"}),
        (web.web_fetch, {"url": "file:///invalid"}),
        (images.image_import, {"source": "missing"}),
    ],
)
def test_business_failures_reach_trace(tool, args):
    msg = invoke(tool, **args)
    assert msg.status == tool_outcome(msg) == "error"
    assert msg.text


def test_empty_search_is_not_failure(monkeypatch):
    monkeypatch.setattr(knowledge, "search_by_query_in_collection", AsyncMock(return_value=[]))
    catalog = [{"kb_id": "a", "name": "A", "document_count": 1, "collection_name": "test"}]
    for msg in [
        invoke(knowledge.knowledge_search, query="q", kb_catalog=catalog),
        invoke(knowledge.knowledge_list, kb_catalog=[]),
        invoke(attachments.attachment_list, attachments=[]),
    ]:
        assert msg.status == "success" and tool_outcome(msg) == "empty"
        assert msg.artifact["count"] == 0


def test_file_read_evidence_matches_raw_bytes(monkeypatch, tmp_path):
    monkeypatch.setattr(files, "MATERIAL_ROOT", tmp_path)
    path = tmp_path / "u/t/test.txt"
    path.parent.mkdir(parents=True)
    path.write_bytes(b"A\r\nB\r\nC")
    args = dict(workspace="u", task_id="t", filename="test.txt")
    msg = invoke(files.read_file, **args, offset=2, limit=1)
    assert msg.artifact == {
        "type": "file_read",
        "rel_path": "test.txt",
        "sha256": hashlib.sha256(path.read_bytes()).hexdigest(),
        "total_lines": 3,
        "start_line": 2,
        "end_line": 2,
    }
    assert tool_outcome(invoke(files.write_file, **args, content="A\r\nB\r\nC")) == "unchanged"


@pytest.mark.parametrize(
    ("kind", "status", "outcome"),
    [
        ({"type": "python_pending"}, "success", "pending"),
        ({"type": "python_rejected"}, "error", "rejected"),
        ({"type": "python_cancelled"}, "error", "cancelled"),
        ({"type": "cancelled"}, "error", "cancelled"),
        ({"type": "artifacts", "partial": True}, "success", "partial"),
        ({"empty": True}, "error", "error"),
        ({"type": "unknown"}, "error", "unknown"),
        (None, "success", "success"),
    ],
)
def test_outcome_uses_evidence_not_text(kind, status, outcome):
    msg = ToolMessage("未检索到 或 失败", status=status, artifact=kind, tool_call_id="t")
    assert tool_outcome(msg) == outcome


@pytest.mark.parametrize(("failed", "expected"), [(True, "error"), (False, "empty")])
def test_mcp_error_cannot_masquerade_as_empty(monkeypatch, failed, expected):
    @asynccontextmanager
    async def streams(*a, **kw):
        yield (None, None)

    @asynccontextmanager
    async def session(*a):
        result = SimpleNamespace(isError=failed, content=[], structuredContent={"pages": []})
        yield SimpleNamespace(initialize=AsyncMock(), call_tool=AsyncMock(return_value=result))

    monkeypatch.setattr(web.llm_config, "api_key", "test")
    monkeypatch.setattr(web, "streamable_http_client", streams)
    monkeypatch.setattr(web, "ClientSession", session)
    assert tool_outcome(invoke(web.web_search, query="q")) == expected
