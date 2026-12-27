"""对话分享：问答配对、快照落库与公开读取隔离。

桩：假历史（走 build_history 同构消息）、内存分享仓储；不连 PostgreSQL。
"""

import asyncio
from typing import Any

import pytest

from app.web.exceptions.assistant import InvalidShareSelection, SessionNotFound, ShareNotFound
from app.web.models import Share
from app.web.services.assistant import shares as shares_service
from app.web.services.assistant.shares import ShareService, pair_turns


class _FakeShareRepository:
    def __init__(self) -> None:
        self.items: dict[str, Share] = {}
        self.commit_count = 0
        self.added_rows: list[dict[str, Any]] = []

    async def add(self, row: dict[str, Any]) -> Share:
        self.added_rows.append(row)
        share = Share(**row)
        self.items[share.share_id] = share
        return share

    async def get(self, share_id: str) -> Share | None:
        return self.items.get(share_id)

    async def commit(self) -> None:
        self.commit_count += 1

    async def rollback(self) -> None:
        pass


def _messages() -> list[dict[str, Any]]:
    return [
        {"role": "user", "content": "第一问"},
        {
            "role": "assistant",
            "content": "第一答",
            "citations": [{"id": "ch_1", "kind": "kb", "snippet": "来源"}],
            "steps": [{"type": "tool", "name": "knowledge_search", "content": "内部过程"}],
        },
        {"role": "user", "content": "第二问"},
        {"role": "assistant", "content": "第二答", "citations": []},
        {"role": "user", "content": "还没回答的第三问"},
    ]


def _run(coro):
    return asyncio.run(coro)


def test_pair_turns_uses_qa_unit_and_ignores_trailing_question() -> None:
    turns = pair_turns(_messages())

    assert turns == [
        {
            "question": "第一问",
            "answer": "第一答",
            "citations": [{"id": "ch_1", "kind": "kb", "snippet": "来源"}],
        },
        {"question": "第二问", "answer": "第二答", "citations": []},
    ]


def test_create_share_snapshots_only_selected_turns(monkeypatch) -> None:
    async def fake_history(session_id: str, user_id: int) -> dict:
        assert (session_id, user_id) == ("s1", 7)
        return {"messages": _messages()}

    monkeypatch.setattr(shares_service, "history", fake_history)
    repo = _FakeShareRepository()
    service = ShareService(repo)  # type: ignore[arg-type]

    created = _run(service.create(7, "s1", [1]))

    assert created["title"] == "第二问"
    assert len(created["share_id"]) == 16
    assert repo.commit_count == 1
    row = repo.added_rows[0]
    assert row["owner_id"] == 7 and row["session_id"] == "s1"
    payload = row["payload"]
    assert payload["title"] == "第二问"
    assert payload["turns"] == [{"question": "第二问", "answer": "第二答", "citations": []}]
    assert "内部过程" not in str(payload), "只分享问答内容，不把思考/工具步骤带出去"

    public = _run(service.get_public(created["share_id"]))
    assert public["share_id"] == created["share_id"]
    assert public["title"] == "第二问"
    assert public["turns"] == payload["turns"]
    assert "owner_id" not in public and "session_id" not in public


def test_create_share_rejects_invalid_short_and_empty_history(monkeypatch) -> None:
    async def fake_history(_session_id: str, _user_id: int) -> dict:
        return {"messages": _messages()}

    monkeypatch.setattr(shares_service, "history", fake_history)
    service = ShareService(_FakeShareRepository())  # type: ignore[arg-type]

    with pytest.raises(InvalidShareSelection):
        _run(service.create(1, "s1", []))
    with pytest.raises(InvalidShareSelection):
        _run(service.create(1, "s1", [2]))
    with pytest.raises(InvalidShareSelection):
        _run(service.create(1, "s1", [-1]))

    async def empty_history(_session_id: str, _user_id: int) -> dict:
        return {"messages": []}

    monkeypatch.setattr(shares_service, "history", empty_history)
    with pytest.raises(SessionNotFound):
        _run(service.create(1, "s1", [0]))


def test_get_public_missing_share_raises_404() -> None:
    service = ShareService(_FakeShareRepository())  # type: ignore[arg-type]

    with pytest.raises(ShareNotFound):
        _run(service.get_public("not-exist"))


def test_share_payload_is_independent_from_source_messages(monkeypatch) -> None:
    """快照按值保存：源会话消息后续变化不影响已创建分享。"""
    messages: list[dict[str, Any]] = [
        {"role": "user", "content": "旧问题"},
        {"role": "assistant", "content": "旧回答", "citations": []},
    ]

    async def fake_history(_session_id: str, _user_id: int) -> dict:
        return {"messages": messages}

    monkeypatch.setattr(shares_service, "history", fake_history)
    service = ShareService(_FakeShareRepository())  # type: ignore[arg-type]
    created = _run(service.create(1, "s1", [0]))

    messages[1]["content"] = "被改写的回答"
    public = _run(service.get_public(created["share_id"]))

    assert public["turns"][0]["answer"] == "旧回答"


def test_shared_citations_omit_private_filename():
    citation = {"id": "c1", "filename": "internal.pdf", "location": "Section 4"}
    messages = [{"role": "user", "content": "q"}, {"role": "assistant", "citations": [citation]}]
    assert pair_turns(messages)[0]["citations"] == [{"id": "c1", "location": "Section 4"}]
    assert citation["filename"] == "internal.pdf"
