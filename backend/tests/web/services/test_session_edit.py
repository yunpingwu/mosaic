"""会话编辑：按轮切分、选择轮次另存新对话、原地截断尾部。

桩：假图记录 aupdate_state、假 checkpointer 记录 adelete_thread、归档写入用
内存记录；临时目录承载任务产物；不连接 PostgreSQL。
"""

import asyncio
from types import SimpleNamespace
from typing import Any

import pytest
from langchain_core.messages import AIMessage, HumanMessage, ToolMessage
from langgraph.graph import START

from app.engine.core.message_sources import SUMMARY_SOURCE
from app.web.exceptions.assistant import (
    InvalidTrimSelection,
    SessionBusy,
    SessionNotFound,
)
from app.web.services.assistant import session_edit


class _FakeGraph:
    def __init__(self, snapshot: SimpleNamespace) -> None:
        self.snapshot = snapshot
        self.updated: list[tuple[dict, dict, Any]] = []

    async def aget_state(self, _config: dict) -> SimpleNamespace:
        return self.snapshot

    async def aupdate_state(self, config: dict, values: dict, *, as_node: Any = None) -> dict:
        self.updated.append((config, values, as_node))
        return {"configurable": {**config["configurable"]}}


class _FakeCheckpointer:
    def __init__(self) -> None:
        self.deleted: list[str] = []

    async def adelete_thread(self, thread_id: str) -> None:
        self.deleted.append(thread_id)


def _snapshot(*, next_value: Any = None) -> SimpleNamespace:
    return SimpleNamespace(values={"messages": _messages(), "workspace": "u7"}, next=next_value, tasks=())


def _messages() -> list[Any]:
    return [
        HumanMessage(content="摘要", id="sum", additional_kwargs={"lc_source": SUMMARY_SOURCE}),
        HumanMessage(content="Q1", id="u1"),
        AIMessage(content="", id="a1_call", tool_calls=[{"name": "write_file", "args": {}, "id": "c1"}]),
        ToolMessage(content="工具结果", id="t1", tool_call_id="c1", name="write_file"),
        AIMessage(content="A1", id="a1"),
        HumanMessage(content="Q2", id="u2"),
        AIMessage(content="A2", id="a2"),
        HumanMessage(content="Q3", id="u3"),
        AIMessage(content="A3", id="a3"),
        HumanMessage(content="末尾未回答的问题", id="u4"),
    ]


def _patch(monkeypatch, tmp_path, *, snapshot: SimpleNamespace, archived: list | None = None):
    graph = _FakeGraph(snapshot)
    checkpointer = _FakeCheckpointer()
    deleted_archives: list[str] = []
    monkeypatch.setattr(session_edit, "get_graph", lambda: graph)
    monkeypatch.setattr(session_edit, "get_checkpointer", lambda: checkpointer)
    monkeypatch.setattr(session_edit, "MATERIAL_ROOT", tmp_path / "assistant")
    monkeypatch.setattr(session_edit.thread_archive, "load_messages", lambda _u, _s: list(archived or []))
    monkeypatch.setattr(
        session_edit.thread_archive,
        "delete_archive",
        lambda _u, session_id: deleted_archives.append(session_id),
    )
    return graph, checkpointer, deleted_archives


def test_split_turns_groups_tool_messages_and_drops_summary_and_tail() -> None:
    turns = session_edit.split_turns(_messages())

    assert [[m.id for m in turn] for turn in turns] == [["u1", "a1_call", "t1", "a1"], ["u2", "a2"], ["u3", "a3"]]


def test_trim_session_keeps_selected_turns_in_new_thread(monkeypatch, tmp_path) -> None:
    graph, checkpointer, _ = _patch(monkeypatch, tmp_path, snapshot=_snapshot())
    source_task = tmp_path / "assistant" / "u7" / "s1"
    source_task.mkdir(parents=True)
    (source_task / "报告.md").write_text("产物", encoding="utf-8")

    result = asyncio.run(session_edit.trim_session("s1", 7, [2, 0]))

    new_id = result["session_id"]
    assert new_id != "s1"
    assert len(graph.updated) == 1
    config, state, as_node = graph.updated[0]
    assert config["configurable"]["thread_id"] == f"7:{new_id}"
    assert as_node == START
    assert state["task_id"] == new_id
    assert [m.id for m in state["messages"]] == ["u1", "a1_call", "t1", "a1", "u3", "a3"]
    assert (tmp_path / "assistant" / "u7" / new_id / "报告.md").read_text(encoding="utf-8") == "产物"
    assert checkpointer.deleted == [], "另存新对话不能改原会话"


def test_truncate_session_rewrites_same_thread_and_clears_archive(monkeypatch, tmp_path) -> None:
    graph, checkpointer, deleted_archives = _patch(monkeypatch, tmp_path, snapshot=_snapshot())

    result = asyncio.run(session_edit.truncate_session("s1", 7, 2))

    assert result == {"session_id": "s1", "kept_turns": 2}
    assert checkpointer.deleted == ["7:s1"]
    assert deleted_archives == ["s1"]
    config, state, as_node = graph.updated[0]
    assert config["configurable"]["thread_id"] == "7:s1"
    assert as_node == START
    assert state["task_id"] == "s1"
    assert [m.id for m in state["messages"]] == ["u1", "a1_call", "t1", "a1", "u2", "a2"]


def test_truncate_rejects_busy_session_and_invalid_range(monkeypatch, tmp_path) -> None:
    _patch(monkeypatch, tmp_path, snapshot=_snapshot(next_value=("model",)))
    with pytest.raises(SessionBusy):
        asyncio.run(session_edit.truncate_session("s1", 7, 1))

    _patch(monkeypatch, tmp_path, snapshot=_snapshot())
    with pytest.raises(InvalidTrimSelection):
        asyncio.run(session_edit.truncate_session("s1", 7, 0))
    with pytest.raises(InvalidTrimSelection):
        asyncio.run(session_edit.truncate_session("s1", 7, 9))
    with pytest.raises(InvalidTrimSelection):
        asyncio.run(session_edit.trim_session("s1", 7, [5]))


def test_missing_session_raises_not_found(monkeypatch, tmp_path) -> None:
    _patch(monkeypatch, tmp_path, snapshot=SimpleNamespace(values={}, next=None, tasks=()))
    with pytest.raises(SessionNotFound):
        asyncio.run(session_edit.trim_session("s1", 7, [0]))


def test_branch_copies_only_selected_tool_results(monkeypatch, tmp_path):
    snapshot = _snapshot()
    snapshot.values["messages"][3].artifact = {"full_path": "/legacy/tool_results/selected.md"}
    _patch(monkeypatch, tmp_path, snapshot=snapshot)
    root = tmp_path / "assistant/u7/s1/tool_results"
    root.mkdir(parents=True)
    (root / "selected.md").write_text("保留")
    (root / "later.md").write_text("后续未选中")
    branch = asyncio.run(session_edit.fork_session("s1", 7, 0))
    cloned = tmp_path / "assistant/u7" / branch["session_id"] / "tool_results"
    assert [p.name for p in cloned.iterdir()] == ["selected.md"]
    assert (cloned / "selected.md").read_text() == "保留"
    assert (root / "later.md").is_file()
