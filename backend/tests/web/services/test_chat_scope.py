"""对话知识库范围：每轮注入用户全部 KB 目录，请求 kb 只更新默认库，不再锁定会话。"""

from __future__ import annotations

import asyncio
from types import SimpleNamespace

from langchain_core.messages import HumanMessage

from app.web.services.assistant import chat as chat_service


class _Graph:
    """只回答 aget_state：新会话空 state，旧会话带消息与历史默认范围。"""

    def __init__(self, values: dict) -> None:
        self.values = values

    async def aget_state(self, _config: dict) -> SimpleNamespace:
        return SimpleNamespace(values=self.values, next=None, tasks=(), created_at=None)


def _prepare(monkeypatch, values: dict, kb: dict | None, catalog: list[dict] | None = None):
    monkeypatch.setattr(chat_service, "get_graph", lambda: _Graph(values))
    return asyncio.run(
        chat_service.prepare_chat(
            user_id=7,
            session_id="s1",
            kb=kb,
            kb_catalog=catalog,
            query="问题",
            deep=False,
        )
    )


def test_new_session_uses_request_kb_as_default(monkeypatch) -> None:
    kb = {"kb_id": "kb_1", "name": "库A", "collection_name": "kb_coll", "document_count": 3}
    kb2 = {"kb_id": "kb_2", "name": "库B", "collection_name": "kb_coll2", "document_count": 1}

    state, config, session_id = _prepare(monkeypatch, {}, kb, [kb, kb2])

    assert config["configurable"]["thread_id"] == "7:s1"
    assert session_id == "s1"
    assert state["default_kb_id"] == "kb_1"
    assert (state["kb_id"], state["kb_name"]) == ("kb_1", "库A")
    assert state["kb_document_count"] == 3
    assert [entry["kb_id"] for entry in state["kb_catalog"]] == ["kb_1", "kb_2"]
    assert "collection_name" not in state, "物理 collection 只留在目录项里"
    assert state["workspace"] == "u7"
    assert state["user_id"] == "7"


def test_new_session_without_kb_is_simple_chat(monkeypatch) -> None:
    state, _, _ = _prepare(monkeypatch, {}, None, [])

    assert state["default_kb_id"] is None and state["kb_id"] is None
    assert state["kb_catalog"] == []
    assert state["kb_document_count"] == 0
    assert state["workspace"] == "u7"


def test_existing_session_can_switch_default_kb(monkeypatch) -> None:
    """已有消息的线程不再锁定：请求换库时只换默认范围，历史消息保留。"""
    values = {
        "messages": [HumanMessage(content="上一轮")],
        "default_kb_id": "kb_old",
        "kb_id": "kb_old",
        "kb_name": "旧库",
        "kb_document_count": 1,
        "workspace": "u7",
    }
    old = {"kb_id": "kb_old", "name": "旧库", "collection_name": "old_coll", "document_count": 1}
    new = {"kb_id": "kb_new", "name": "新库", "collection_name": "new_coll", "document_count": 9}

    state, _, _ = _prepare(monkeypatch, values, new, [old, new])

    assert state["default_kb_id"] == "kb_new"
    assert (state["kb_id"], state["kb_name"]) == ("kb_new", "新库")
    assert state["kb_document_count"] == 9
    assert {entry["kb_id"] for entry in state["kb_catalog"]} == {"kb_old", "kb_new"}


def test_existing_session_keeps_default_without_request(monkeypatch) -> None:
    values = {
        "messages": [HumanMessage(content="上一轮")],
        "default_kb_id": "kb_old",
        "kb_id": "kb_old",
        "kb_name": "旧库",
        "kb_document_count": 1,
        "workspace": "u7",
    }
    old = {"kb_id": "kb_old", "name": "旧库", "collection_name": "old_coll", "document_count": 2}

    state, _, _ = _prepare(monkeypatch, values, None, [old])

    assert state["default_kb_id"] == "kb_old"
    assert state["kb_document_count"] == 2, "目录是本轮事实源，文档数应刷新"


def test_legacy_thread_with_collection_gets_catalog_entry(monkeypatch) -> None:
    """升级前的线程只有 collection_name：补成目录项，避免历史会话突然检索不到。"""
    values = {
        "messages": [HumanMessage(content="上一轮")],
        "kb_id": "kb_old",
        "kb_name": "旧库",
        "collection_name": "old_coll",
        "kb_document_count": 4,
        "workspace": "u7",
    }

    state, _, _ = _prepare(monkeypatch, values, None, [])

    assert state["default_kb_id"] == "kb_old"
    assert state["kb_catalog"] == [
        {
            "kb_id": "kb_old",
            "name": "旧库",
            "collection_name": "old_coll",
            "document_count": 4,
        }
    ]
