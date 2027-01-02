"""对话分叉：按回答位置截断历史、复制附件/产物目录并写入新线程初始 state。

桩：假图（aget_state/aupdate_state）、thread_archive 假归档与临时目录；
不连接 PostgreSQL，也不真正调用模型。
"""

import asyncio
import json
from datetime import UTC, datetime
from types import SimpleNamespace
from typing import Any

import pytest
from langchain_core.messages import AIMessage, HumanMessage, ToolMessage
from langgraph.graph import START

from app.engine.core.message_sources import SUMMARY_SOURCE
from app.web.exceptions.assistant import InvalidForkTarget, SessionNotFound
from app.web.services.assistant import session_edit as fork_service
from app.web.services.attachments import service as attachment_service


class _FakeGraph:
    def __init__(self, values: dict[str, Any]) -> None:
        self.values = values
        self.updated: list[tuple[dict, dict, Any]] = []

    async def aget_state(self, _config: dict) -> SimpleNamespace:
        return SimpleNamespace(values=self.values, next=None, tasks=())

    async def aupdate_state(self, config: dict, values: dict, *, as_node: Any = None) -> dict:
        self.updated.append((config, values, as_node))
        return {"configurable": {**config["configurable"]}}


def _messages() -> list[Any]:
    return [
        HumanMessage(content="摘要回顾", id="sum", additional_kwargs={"lc_source": SUMMARY_SOURCE}),
        HumanMessage(content="第一问", id="u1"),
        AIMessage(content="", id="a1_call", tool_calls=[{"name": "knowledge_search", "args": {}, "id": "c1"}]),
        ToolMessage(content="检索结果", id="t1", tool_call_id="c1", name="knowledge_search"),
        AIMessage(content="第一答", id="a1"),
        HumanMessage(content="第二问", id="u2"),
        AIMessage(content="第二答", id="a2"),
        HumanMessage(content="第三问", id="u3"),
        AIMessage(content="第三答", id="a3"),
    ]


def _run(monkeypatch, tmp_path, *, values: dict[str, Any], archived: list[Any] | None = None, turn_index: int = 1):
    graph = _FakeGraph(values)
    monkeypatch.setattr(fork_service, "get_graph", lambda: graph)
    monkeypatch.setattr(fork_service.thread_archive, "load_messages", lambda _u, _s: list(archived or []))
    monkeypatch.setattr(fork_service, "MATERIAL_ROOT", tmp_path / "assistant")
    monkeypatch.setattr(attachment_service, "CHAT_UPLOAD_ROOT", tmp_path / "uploads" / "chat")
    result = asyncio.run(fork_service.fork_session("s1", 7, turn_index))
    return result, graph


def test_fork_cuts_at_target_answer_and_copies_context(monkeypatch, tmp_path) -> None:
    """分叉到第 2 个回答：保留截至它的消息（含工具调用），丢掉后续轮次与摘要回顾。"""
    values = {
        "messages": _messages(),
        "kb_catalog": [{"kb_id": "kb_1", "name": "库", "collection_name": "c", "document_count": 1}],
        "default_kb_id": "kb_1",
        "kb_id": "kb_1",
        "kb_name": "库",
        "kb_document_count": 1,
        "workspace": "u7",
        "memory_enabled": False,
        "web_search_enabled": False,
        "requirement": "第三问",
        "compacted_upto": "u1",
    }
    source_task = tmp_path / "assistant" / "u7" / "s1"
    source_task.mkdir(parents=True)
    (source_task / "报告.md").write_text("产物", encoding="utf-8")

    result, graph = _run(monkeypatch, tmp_path, values=values, turn_index=1)

    new_session_id = result["session_id"]
    assert new_session_id != "s1"
    assert len(graph.updated) == 1
    config, state, as_node = graph.updated[0]
    assert config["configurable"]["thread_id"] == f"7:{new_session_id}"
    assert as_node == START
    assert state["task_id"] == new_session_id
    assert state["user_id"] == "7"
    assert state["kb_id"] == "kb_1" and state["kb_name"] == "库"
    assert state["memory_enabled"] is False
    assert state["web_search_enabled"] is False
    assert state["workspace"] == "u7"
    assert state["attachments"] == []
    ids = [m.id for m in state["messages"]]
    assert ids == ["u1", "a1_call", "t1", "a1", "u2", "a2"], "只保留到目标回答，且不含摘要回顾"
    assert "compacted_upto" not in state
    assert (tmp_path / "assistant" / "u7" / new_session_id / "报告.md").read_text(encoding="utf-8") == "产物"


def test_fork_includes_archived_messages_before_state(monkeypatch, tmp_path) -> None:
    """源会话发生过压缩时，归档里的旧问答也能作为分叉内容，不丢历史。"""
    archived = [HumanMessage(content="更早问", id="u0"), AIMessage(content="更早答", id="a0")]
    values = {"messages": _messages()[1:], "workspace": "u7"}

    result, graph = _run(monkeypatch, tmp_path, values=values, archived=archived, turn_index=0)

    _, state, _ = graph.updated[0]
    assert result["session_id"]
    assert [m.id for m in state["messages"]] == ["u0", "a0"]
    assert state["task_id"] == result["session_id"]


def test_fork_clones_attachments_and_rewrites_paths(monkeypatch, tmp_path) -> None:
    """分叉复制附件目录：meta 的 source_path/ir_path 指向新会话，新会话仍可继续用附件。"""
    values = {"messages": _messages()[:3] + [_messages()[4]], "workspace": "u7"}
    source_dir = tmp_path / "uploads" / "chat" / "7" / "s1" / "att_0123456789abcdef"
    source_dir.mkdir(parents=True)
    meta = {
        "attachment_id": "att_0123456789abcdef",
        "session_id": "s1",
        "filename": "论文.pdf",
        "kind": "pdf",
        "status": "ready",
        "pages": 3,
        "ir_path": str(source_dir / "work" / "ir.json"),
        "source_path": str(source_dir / "论文.pdf"),
        "error": None,
        "size": 10,
        "created_at": datetime.now(UTC).isoformat(timespec="seconds"),
    }
    (source_dir / "meta.json").write_text(json.dumps(meta, ensure_ascii=False), encoding="utf-8")

    result, graph = _run(monkeypatch, tmp_path, values=values, turn_index=0)

    new_session_id = result["session_id"]
    _, state, _ = graph.updated[0]
    attachments = state["attachments"]
    assert len(attachments) == 1
    assert attachments[0]["session_id"] == new_session_id
    target_dir = tmp_path / "uploads" / "chat" / "7" / new_session_id / "att_0123456789abcdef"
    assert attachments[0]["source_path"] == str(target_dir / "论文.pdf")
    assert attachments[0]["ir_path"] == str(target_dir / "work" / "ir.json")
    assert attachments[0]["status"] == "ready"


def test_fork_rejects_missing_turn_and_invalid_session(monkeypatch, tmp_path) -> None:
    monkeypatch.setattr(fork_service, "get_graph", lambda: _FakeGraph({"messages": _messages()}))
    monkeypatch.setattr(fork_service.thread_archive, "load_messages", lambda _u, _s: [])
    monkeypatch.setattr(fork_service, "MATERIAL_ROOT", tmp_path)

    with pytest.raises(InvalidForkTarget):
        asyncio.run(fork_service.fork_session("s1", 7, 99))
    with pytest.raises(SessionNotFound):
        asyncio.run(fork_service.fork_session("../bad", 7, 0))
