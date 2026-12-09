"""SSE 收尾把 state 里的 memory_writes 落库；无写/无 user_id 不触达 DB。"""

import asyncio
from types import SimpleNamespace

from app.web.services.assistant import chat as chat_service


class _Graph:
    def __init__(self, writes: list[dict]) -> None:
        self.writes = writes

    async def aget_state(self, _config: dict) -> SimpleNamespace:
        return SimpleNamespace(values={"memory_writes": self.writes})


def _run(monkeypatch, writes: list[dict], user_id: int | None) -> list[tuple]:
    persisted: list[tuple] = []

    async def _fake_stream(*_args, **_kwargs):
        yield {"type": "done", "session_id": "s1"}

    async def _fake_persist(owner_id: int, items: list[dict]) -> int:
        persisted.append((owner_id, items))
        return len(items)

    monkeypatch.setattr(chat_service, "stream_assistant", _fake_stream)
    monkeypatch.setattr(chat_service, "persist_memory_writes", _fake_persist)
    monkeypatch.setattr(chat_service, "get_graph", lambda: _Graph(writes))
    monkeypatch.setattr(chat_service, "flush_metrics", lambda: None)
    monkeypatch.setattr(chat_service, "end_request", lambda: None)

    async def _drain() -> None:
        async for _ in chat_service.chat_events({}, {}, "s1", "q", user_id=user_id):
            pass

    asyncio.run(_drain())
    return persisted


def test_turn_memory_writes_are_persisted(monkeypatch) -> None:
    writes = [{"memory_id": "m1", "kind": "goal", "content": "准备考研"}]

    persisted = _run(monkeypatch, writes, user_id=7)

    assert persisted == [(7, writes)]


def test_no_writes_or_user_is_noop(monkeypatch) -> None:
    assert _run(monkeypatch, [], user_id=7) == []
    assert _run(monkeypatch, [{"memory_id": "m1"}], user_id=None) == []
