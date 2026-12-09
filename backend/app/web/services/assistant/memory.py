"""长期记忆 M1：LangGraph Store 的 Web 侧快照、面板 CRUD 与降级。

Namespace 固定 ``(user_id, "memories")``，user_id 来自认证；存储由
``AsyncPostgresStore`` 管理，工具直接经 ``ToolRuntime.store`` 读写，不再经过 state。
"""

from __future__ import annotations

import uuid
from typing import Any

from langgraph.store.base import BaseStore

from app.engine.core import logger
from app.engine.infra.postgres_store import memory_namespace

_KINDS = {"fact", "preference", "goal", "project"}
MAX_CONTENT_CHARS = 1000
SNAPSHOT_LIMIT = 20
PROFILE_MAX_CHARS = 1000


class MemoryValidationError(ValueError):
    """记忆内容/类型不合法（客户端可修正）。"""


def _validate(content: str, kind: str) -> tuple[str, str]:
    content = (content or "").strip()
    if not content:
        raise MemoryValidationError("记忆内容不能为空")
    if len(content) > MAX_CONTENT_CHARS:
        raise MemoryValidationError(f"单条记忆不能超过 {MAX_CONTENT_CHARS} 字符")
    if kind not in _KINDS:
        raise MemoryValidationError(f"未知记忆类型: {kind!r}（可用 fact/preference/goal/project）")
    return content, kind


def _item_dict(item: Any) -> dict[str, Any]:
    value = getattr(item, "value", {}) or {}
    updated = getattr(item, "updated_at", None)
    return {
        "memory_id": getattr(item, "key", ""),
        "kind": value.get("kind", "fact"),
        "content": value.get("content", ""),
        "source": value.get("source", "explicit"),
        "updated_at": updated.isoformat() if updated else "",
    }


class MemoryService:
    """记忆用例；Store 由 lifespan 注入，不随请求创建。"""

    def __init__(self, store: BaseStore) -> None:
        self._store = store

    @staticmethod
    def _namespace(owner_id: int) -> tuple[str, str]:
        return memory_namespace(owner_id)

    async def snapshot(self, owner_id: int) -> dict[str, Any]:
        """轮首快照：profile 是 ≤1k 字符的注入文本，items 供面板/调试使用。"""
        items = await self._store.asearch(self._namespace(owner_id), limit=SNAPSHOT_LIMIT)
        records = [_item_dict(item) for item in items]
        lines: list[str] = []
        used = 0
        for item in records:
            line = f"- [{item['kind']}] {item['content']}"
            if used + len(line) > PROFILE_MAX_CHARS:
                break
            lines.append(line)
            used += len(line) + 1
        return {"profile": "\n".join(lines), "items": records}

    async def snapshot_or_empty(self, owner_id: int) -> dict[str, Any]:
        """对话入口用：Store 未初始化/查询失败时降级为空快照，不阻断聊天。"""
        try:
            return await self.snapshot(owner_id)
        except Exception as exc:
            logger.warning(f"读取长期记忆失败，本轮降级为空快照: {exc}")
            return {"profile": "", "items": []}

    async def list_memories(self, owner_id: int, limit: int = 50) -> list[dict[str, Any]]:
        items = await self._store.asearch(
            self._namespace(owner_id), limit=min(max(limit, 1), 200)
        )
        return [_item_dict(item) for item in items]

    async def create(self, owner_id: int, content: str, kind: str = "fact") -> dict[str, Any]:
        content, kind = _validate(content, kind)
        namespace = self._namespace(owner_id)
        memory_id = f"mem_{uuid.uuid4().hex[:16]}"
        # M1 无语义索引：先按内容精确去重，避免面板/工具重复保存同一条
        existing = await self._store.asearch(namespace, limit=200)
        for item in existing:
            value = getattr(item, "value", {}) or {}
            if value.get("content") == content:
                memory_id = str(getattr(item, "key", "") or memory_id)
                break
        await self._store.aput(
            namespace,
            memory_id,
            {"kind": kind, "content": content, "source": "explicit"},
        )
        item = await self._store.aget(namespace, memory_id)
        if item is not None:
            return _item_dict(item)
        return {
            "memory_id": memory_id,
            "kind": kind,
            "content": content,
            "source": "explicit",
            "updated_at": "",
        }

    async def delete(self, owner_id: int, memory_id: str) -> bool:
        if not memory_id:
            return False
        await self._store.adelete(self._namespace(owner_id), memory_id)
        return True


__all__ = [
    "MAX_CONTENT_CHARS",
    "MemoryService",
    "MemoryValidationError",
    "PROFILE_MAX_CHARS",
    "SNAPSHOT_LIMIT",
]
