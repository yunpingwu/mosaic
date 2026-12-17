"""分享路由：创建需要登录态依赖（测试里覆写），公开读取不挂登录依赖。"""

from __future__ import annotations

from typing import Any

from fastapi import FastAPI
from fastapi.testclient import TestClient

from app.web.api.assistant.shares import router as shares_router
from app.web.core.dependencies import get_current_user_id, get_share_service, verify_csrf
from app.web.exceptions.handlers import register_exception_handlers
from app.web.models import Share
from app.web.services.assistant import shares as shares_service
from app.web.services.assistant.shares import ShareService


class _FakeShareRepository:
    def __init__(self) -> None:
        self.items: dict[str, Share] = {}

    async def add(self, row: dict[str, Any]) -> Share:
        share = Share(**row)
        self.items[share.share_id] = share
        return share

    async def get(self, share_id: str) -> Share | None:
        return self.items.get(share_id)

    async def commit(self) -> None:
        pass

    async def rollback(self) -> None:
        pass


def _client(monkeypatch, history_messages: list[dict]) -> TestClient:
    async def fake_history(_session_id: str, _user_id: int) -> dict:
        return {"messages": history_messages}

    monkeypatch.setattr(shares_service, "history", fake_history)
    service = ShareService(_FakeShareRepository())  # type: ignore[arg-type]
    app = FastAPI()
    register_exception_handlers(app)
    app.include_router(shares_router)
    app.dependency_overrides[get_share_service] = lambda: service
    app.dependency_overrides[get_current_user_id] = lambda: 7
    app.dependency_overrides[verify_csrf] = lambda: None
    return TestClient(app)


def test_create_then_public_get_without_auth(monkeypatch) -> None:
    messages = [
        {"role": "user", "content": "第一问"},
        {"role": "assistant", "content": "第一答", "citations": []},
        {"role": "user", "content": "第二问"},
        {"role": "assistant", "content": "第二答", "citations": []},
    ]
    client = _client(monkeypatch, messages)

    created = client.post(
        "/assistant/shares",
        json={"session_id": "s1", "turn_indexes": [1]},
    )
    assert created.status_code == 200, created.text
    share_id = created.json()["share_id"]

    public = client.get(f"/shares/{share_id}")

    assert public.status_code == 200, public.text
    body = public.json()
    assert body["title"] == "第二问"
    assert body["turns"] == [{"question": "第二问", "answer": "第二答", "citations": []}]
    assert "owner_id" not in body and "session_id" not in body


def test_invalid_selection_and_missing_share_returns_error_codes(monkeypatch) -> None:
    client = _client(
        monkeypatch,
        [
            {"role": "user", "content": "问"},
            {"role": "assistant", "content": "答", "citations": []},
        ],
    )

    bad = client.post("/assistant/shares", json={"session_id": "s1", "turn_indexes": [9]})
    missing = client.get("/shares/not-exist")

    assert bad.status_code == 400 and bad.json()["code"] == "invalid_share_selection"
    assert missing.status_code == 404 and missing.json()["code"] == "share_not_found"
