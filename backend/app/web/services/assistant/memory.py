"""长期记忆 M1：显式保存、轮首注入快照、面板增删。

写路径：对话中的 ``save_memory`` 先写 state（``memory_writes``），Web 在 SSE 结束后
用独立会话落库，避免 engine 直连业务表；读路径在 ``prepare_chat`` 前取快照注入 state。
"""

from __future__ import annotations

import uuid
from typing import Any

from app.engine.core import logger
from app.web.db.postgres import get_session_factory
from app.web.models.assistant import UserMemory
from app.web.repo.assistant import MemoryRepository

_KINDS = {"fact", "preference", "goal", "project"}
MAX_CONTENT_CHARS = 1000
# 注入上限：太多记忆会稀释注意力；M1 先按更新时间取最近 N 条
SNAPSHOT_LIMIT = 20
PROFILE_MAX_CHARS = 1000


class MemoryValidationError(ValueError):
    """记忆内容/类型不合法（客户端可修正）。"""


def _memory_dict(memory: UserMemory) -> dict[str, Any]:
    return {
        "memory_id": memory.memory_id,
        "kind": memory.kind,
        "content": memory.content,
        "source": memory.source,
        "updated_at": memory.updated_at.isoformat() if memory.updated_at else "",
    }


def _validate(content: str, kind: str) -> tuple[str, str]:
    content = (content or "").strip()
    if not content:
        raise MemoryValidationError("记忆内容不能为空")
    if len(content) > MAX_CONTENT_CHARS:
        raise MemoryValidationError(f"单条记忆不能超过 {MAX_CONTENT_CHARS} 字符")
    if kind not in _KINDS:
        raise MemoryValidationError(f"未知记忆类型: {kind!r}（可用 fact/preference/goal/project）")
    return content, kind


class MemoryService:
    """记忆用例；一个请求一个实例，由 FastAPI 依赖按请求创建。"""

    def __init__(self, repository: MemoryRepository) -> None:
        self._repository = repository

    async def snapshot(self, owner_id: int) -> dict[str, Any]:
        """轮首快照：profile 是 ≤1k 字符的注入文本，items 供 recall_memory 工具使用。"""
        rows = await self._repository.list(owner_id, SNAPSHOT_LIMIT)
        items = [_memory_dict(row) for row in rows]
        lines: list[str] = []
        used = 0
        for item in items:
            line = f"- [{item['kind']}] {item['content']}"
            if used + len(line) > PROFILE_MAX_CHARS:
                break
            lines.append(line)
            used += len(line) + 1
        return {"profile": "\n".join(lines), "items": items}

    async def snapshot_or_empty(self, owner_id: int) -> dict[str, Any]:
        """对话入口用：记忆表未迁移/查询失败时降级为空快照，不阻断聊天。"""
        try:
            return await self.snapshot(owner_id)
        except Exception as exc:
            logger.warning(f"读取长期记忆失败，本轮降级为空快照: {exc}")
            return {"profile": "", "items": []}

    async def list_memories(self, owner_id: int, limit: int = 50) -> list[dict[str, Any]]:
        rows = await self._repository.list(owner_id, min(max(limit, 1), 200))
        return [_memory_dict(row) for row in rows]

    async def create(self, owner_id: int, content: str, kind: str = "fact") -> dict[str, Any]:
        content, kind = _validate(content, kind)
        memory = await self._repository.upsert(
            owner_id,
            f"mem_{uuid.uuid4().hex[:16]}",
            kind,
            content,
            source="explicit",
        )
        await self._repository.commit()
        return _memory_dict(memory)

    async def delete(self, owner_id: int, memory_id: str) -> bool:
        deleted = await self._repository.delete(owner_id, memory_id)
        await self._repository.commit()
        return deleted

    async def save_many(self, owner_id: int, writes: list[dict[str, Any]]) -> int:
        """持久化工具产生的记忆写；坏条目跳过，不影响其它条目。"""
        saved = 0
        for write in writes:
            try:
                content, kind = _validate(str(write.get("content") or ""), str(write.get("kind") or "fact"))
            except MemoryValidationError as exc:
                logger.warning(f"记忆写入跳过: {exc}")
                continue
            memory_id = str(write.get("memory_id") or "") or f"mem_{uuid.uuid4().hex[:16]}"
            await self._repository.upsert(owner_id, memory_id, kind, content, source="explicit")
            saved += 1
        await self._repository.commit()
        return saved


async def persist_memory_writes(owner_id: int, writes: list[dict[str, Any]]) -> int:
    """SSE 结束后用独立会话落库；失败只告警，不影响已经生成的回答。"""
    if not writes:
        return 0
    try:
        async with get_session_factory()() as session:
            service = MemoryService(MemoryRepository(session))
            saved = await service.save_many(owner_id, writes)
            if saved:
                logger.info(f"长期记忆落库: user={owner_id} 写入 {saved} 条")
            return saved
    except Exception as exc:
        logger.warning(f"长期记忆落库失败（回答已返回，不影响本轮）: {exc}")
        return 0


__all__ = [
    "MAX_CONTENT_CHARS",
    "MemoryService",
    "MemoryValidationError",
    "persist_memory_writes",
]
