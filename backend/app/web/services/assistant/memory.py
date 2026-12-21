"""记忆面板业务：列表筛选、手动新增、编辑与软删除。

轮首上下文的加载和显式写入规则在 ``engine.assistant.memory``（智能体运行时记忆），
这里负责面向用户的面板用例：状态/类型/项目筛选、分页、编辑校验与软删除；Store
是唯一事实源，namespace 固定 ``(user_id, "memories")``。
"""

from __future__ import annotations

from typing import Any

from langgraph.store.base import BaseStore

from app.engine.assistant.memory import (
    MEMORY_KINDS,
    MEMORY_STATUSES,
    MemoryRuntime,
    MemoryStore,
    MemoryValidationError,
    now_iso,
    validate_memory,
)

_KINDS = set(MEMORY_KINDS)


def _validate_status(status: str | None) -> str | None:
    if status is not None and status != "all" and status not in MEMORY_STATUSES:
        raise MemoryValidationError(f"未知记忆状态: {status!r}")
    return status


class MemoryService:
    """记忆面板用例；Store 由 lifespan 注入，不随请求创建。"""

    def __init__(self, store: BaseStore) -> None:
        self._store = MemoryStore(store)
        self._runtime = MemoryRuntime(store)

    async def context_or_empty(
        self,
        owner_id: int | str,
        query: str = "",
        *,
        enabled: bool = True,
    ) -> dict[str, Any]:
        """对话轮首注入入口：委托运行时记忆加载，异常时降级为空上下文。"""
        return await self._runtime.context_or_empty(owner_id, query, enabled=enabled)

    async def list_memories(
        self,
        owner_id: int | str,
        limit: int = 50,
        *,
        offset: int = 0,
        kind: str | None = None,
        status: str | None = None,
        project_id: str | None = None,
    ) -> list[dict[str, Any]]:
        """面板列表：默认只看生效记忆，支持类型/状态/项目筛选与内存分页。"""
        status = _validate_status(status)
        records = await self._store.records(owner_id, limit=min(max(offset + limit, 100), 500))
        if status is None:
            records = [record for record in records if record["status"] == "active"]
        elif status != "all":
            records = [record for record in records if record["status"] == status]
        if kind:
            records = [record for record in records if record["kind"] == kind]
        if project_id:
            records = [record for record in records if record.get("project_id") == project_id]
        records.sort(key=lambda record: record.get("updated_at") or "", reverse=True)
        return records[offset : offset + limit]

    async def create(
        self,
        owner_id: int | str,
        content: str,
        kind: str = "fact",
        *,
        importance: int = 3,
        project_id: str | None = None,
        tags: list[str] | None = None,
    ) -> dict[str, Any]:
        """手动新增：复用运行时显式写入的去重与版本规则。"""
        return await self._runtime.save(
            owner_id,
            content,
            kind,
            importance=importance,
            project_id=project_id,
            tags=tags,
        )

    async def update(
        self,
        owner_id: int | str,
        memory_id: str,
        *,
        content: str | None = None,
        kind: str | None = None,
        importance: int | None = None,
        status: str | None = None,
        project_id: str | None = None,
    ) -> dict[str, Any] | None:
        record = await self._store.get(owner_id, memory_id)
        if record is None:
            return None
        if content is not None:
            content, _ = validate_memory(content, kind or record["kind"])
            record["content"] = content
        if kind is not None:
            validate_memory(record["content"], kind)
            record["kind"] = kind
        if importance is not None:
            record["importance"] = max(1, min(int(importance), 5))
        if status is not None:
            _validate_status(status)
            if status == "all":
                raise MemoryValidationError("status 不能设为 all")
            record["status"] = status
        if project_id is not None:
            record["project_id"] = project_id or None
        record["updated_at"] = now_iso()
        record["version"] = int(record.get("version") or 1) + 1
        await self._store.put(owner_id, memory_id, record)
        return record

    async def delete(self, owner_id: int | str, memory_id: str) -> bool:
        """面板删除做软删除：不物理抹掉版本链，检索/注入立即看不到。"""
        if not memory_id:
            return False
        return await self.update(owner_id, memory_id, status="archived") is not None


__all__ = ["MemoryService", "MemoryValidationError"]
