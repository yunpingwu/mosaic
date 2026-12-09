"""长期记忆服务 M1：快照注入、显式新增、批量写与删除（假仓储，不连 PG）。"""

from __future__ import annotations

import asyncio
from datetime import UTC, datetime
from types import SimpleNamespace

import pytest

from app.web.services.assistant.memory import MemoryService, MemoryValidationError


class _Repo:
    """按 owner 存的假仓储；记录 commit 次数，验证事务边界。"""

    def __init__(self) -> None:
        self.rows: dict[str, SimpleNamespace] = {}
        self.commits = 0

    async def list(self, owner_id: int, limit: int = 50) -> list:
        return [row for row in self.rows.values() if row.owner_id == owner_id][:limit]

    async def find_by_content(self, owner_id: int, content: str):
        return next(
            (row for row in self.rows.values() if row.owner_id == owner_id and row.content == content),
            None,
        )

    async def upsert(self, owner_id: int, memory_id: str, kind: str, content: str, source: str = "explicit"):
        for row in self.rows.values():
            if row.owner_id == owner_id and row.content == content:
                return row
        row = SimpleNamespace(
            memory_id=memory_id,
            owner_id=owner_id,
            kind=kind,
            content=content,
            source=source,
            updated_at=datetime.now(UTC),
        )
        self.rows[memory_id] = row
        return row

    async def delete(self, owner_id: int, memory_id: str) -> bool:
        row = self.rows.get(memory_id)
        if row is None or row.owner_id != owner_id:
            return False
        del self.rows[memory_id]
        return True

    async def commit(self) -> None:
        self.commits += 1

    async def rollback(self) -> None:
        pass


def test_snapshot_and_create() -> None:
    repo = _Repo()
    service = MemoryService(repo)
    asyncio.run(service.create(7, "准备考研", "goal"))
    asyncio.run(service.create(7, "喜欢先看例子", "preference"))

    snapshot = asyncio.run(service.snapshot(7))

    assert "准备考研" in snapshot["profile"] and "[goal]" in snapshot["profile"]
    assert len(snapshot["items"]) == 2
    assert repo.commits == 2


def test_snapshot_profile_is_bounded() -> None:
    repo = _Repo()
    service = MemoryService(repo)
    for index in range(30):
        asyncio.run(service.create(7, f"记忆{index}" + "x" * 80, "fact"))

    snapshot = asyncio.run(service.snapshot(7))

    assert len(snapshot["profile"]) <= 1000
    assert len(snapshot["items"]) == 20, "快照只取最近 N 条，避免无限注入"


def test_save_many_skips_invalid_and_dedupes() -> None:
    repo = _Repo()
    service = MemoryService(repo)
    writes = [
        {"memory_id": "m1", "kind": "goal", "content": "准备考研"},
        {"memory_id": "m2", "kind": "goal", "content": "准备考研"},  # 重复内容
        {"memory_id": "m3", "kind": "unknown", "content": "坏类型"},
        {"memory_id": "m4", "kind": "fact", "content": ""},
    ]

    saved = asyncio.run(service.save_many(7, writes))

    assert saved == 2, "坏条目跳过；重复内容 upsert 到同一行"
    assert len(asyncio.run(service.list_memories(7))) == 1


def test_create_rejects_invalid() -> None:
    service = MemoryService(_Repo())
    with pytest.raises(MemoryValidationError):
        asyncio.run(service.create(7, "", "fact"))
    with pytest.raises(MemoryValidationError):
        asyncio.run(service.create(7, "x" * 2000, "fact"))
    with pytest.raises(MemoryValidationError):
        asyncio.run(service.create(7, "内容", "unknown"))


def test_delete_is_owner_scoped() -> None:
    repo = _Repo()
    service = MemoryService(repo)
    row = asyncio.run(service.create(7, "准备考研", "goal"))

    assert asyncio.run(service.delete(8, row["memory_id"])) is False
    assert asyncio.run(service.delete(7, row["memory_id"])) is True
    assert asyncio.run(service.list_memories(7)) == []
