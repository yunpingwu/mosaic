"""线程归档中间件：水位线前的消息先归档再 RemoveMessage；失败不删。"""

import asyncio

from langchain_core.messages import AIMessage, HumanMessage, RemoveMessage

from app.engine.assistant.middleware.thread_archive import StateArchiveMiddleware
from app.engine.core import thread_archive
from app.engine.core.message_sources import SUMMARY_SOURCE


def _state(messages, bookmark="a1") -> dict:
    return {
        "messages": messages,
        "compacted_upto": bookmark,
        "user_id": "7",
        "task_id": "s1",
    }


def test_archive_then_remove(monkeypatch, tmp_path) -> None:
    monkeypatch.setattr(thread_archive, "ARCHIVE_ROOT", tmp_path)
    middleware = StateArchiveMiddleware()
    summary = HumanMessage(id="sum", content="旧回顾", additional_kwargs={"lc_source": SUMMARY_SOURCE})
    messages = [
        summary,
        HumanMessage(id="h1", content="旧问题"),
        AIMessage(id="a1", content="旧回答"),
        HumanMessage(id="h2", content="新问题"),
    ]

    update = asyncio.run(middleware.abefore_agent(_state(messages), None))

    assert update is not None
    removed = [item.id for item in update["messages"] if isinstance(item, RemoveMessage)]
    assert removed == ["sum", "h1", "a1"], "水位线及之前的消息都应移出 checkpoint"
    archived = thread_archive.load_messages(7, "s1")
    assert [m.id for m in archived] == ["h1", "a1"], "回顾不进归档"
    assert [m.content for m in archived] == ["旧问题", "旧回答"]


def test_no_bookmark_is_noop() -> None:
    middleware = StateArchiveMiddleware()
    state = _state([HumanMessage(id="h1", content="问题")], bookmark="")
    assert asyncio.run(middleware.abefore_agent(state, None)) is None


def test_archive_failure_keeps_state(monkeypatch) -> None:
    def _boom(*_args, **_kwargs):
        raise OSError("磁盘满")

    monkeypatch.setattr(thread_archive, "append_messages", _boom)
    middleware = StateArchiveMiddleware()
    messages = [HumanMessage(id="h1", content="问题"), AIMessage(id="a1", content="回答")]
    assert asyncio.run(middleware.abefore_agent(_state(messages), None)) is None


def test_missing_identity_is_noop() -> None:
    middleware = StateArchiveMiddleware()
    state = {
        "messages": [HumanMessage(id="h1", content="问题"), AIMessage(id="a1", content="回答")],
        "compacted_upto": "a1",
    }
    assert asyncio.run(middleware.abefore_agent(state, None)) is None
