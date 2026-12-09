"""记忆服务 M1（Store 版）：快照注入、面板新增/删除与降级。"""

from __future__ import annotations

import asyncio

import pytest
from langgraph.store.memory import InMemoryStore

from app.web.services.assistant.memory import MemoryService, MemoryValidationError


def _service() -> MemoryService:
    return MemoryService(InMemoryStore())


def test_snapshot_and_create() -> None:
    service = _service()
    asyncio.run(service.create(7, "准备考研", "goal"))
    asyncio.run(service.create(7, "喜欢先看例子", "preference"))

    snapshot = asyncio.run(service.snapshot(7))

    assert "准备考研" in snapshot["profile"] and "[goal]" in snapshot["profile"]
    assert len(snapshot["items"]) == 2
    assert all(item["memory_id"].startswith("mem_") for item in snapshot["items"])


def test_snapshot_profile_is_bounded() -> None:
    service = _service()
    for index in range(30):
        asyncio.run(service.create(7, f"记忆{index}" + "x" * 80, "fact"))

    snapshot = asyncio.run(service.snapshot(7))

    assert len(snapshot["profile"]) <= 1000
    assert len(snapshot["items"]) == 20, "快照只取最近 N 条，避免无限注入"


def test_create_dedupes_same_content() -> None:
    service = _service()
    asyncio.run(service.create(7, "准备考研", "goal"))
    asyncio.run(service.create(7, "准备考研", "goal"))

    assert len(asyncio.run(service.list_memories(7))) == 1


def test_create_rejects_invalid() -> None:
    service = _service()
    with pytest.raises(MemoryValidationError):
        asyncio.run(service.create(7, "", "fact"))
    with pytest.raises(MemoryValidationError):
        asyncio.run(service.create(7, "x" * 2000, "fact"))
    with pytest.raises(MemoryValidationError):
        asyncio.run(service.create(7, "内容", "unknown"))


def test_delete_is_owner_scoped() -> None:
    service = _service()
    row = asyncio.run(service.create(7, "准备考研", "goal"))

    assert asyncio.run(service.delete(7, row["memory_id"])) is True
    assert asyncio.run(service.list_memories(7)) == []


def test_snapshot_or_empty_degrades_when_store_missing() -> None:
    class _Broken:
        async def asearch(self, *_args, **_kwargs):
            raise RuntimeError("store down")

    service = MemoryService(_Broken())  # type: ignore[arg-type]
    assert asyncio.run(service.snapshot_or_empty(7)) == {"profile": "", "items": []}
