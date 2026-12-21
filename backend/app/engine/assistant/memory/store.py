"""长期记忆的 Store 读写封装：namespace、向量降级与统一去重检索。

工具与 Web 面板都必须经过这里，避免各写一套写入/去重逻辑后口径漂移。
语义索引不可用（index_config 缺失或异常）时退回最近条目 + 关键词过滤。
"""

from __future__ import annotations

from typing import Any

from langgraph.store.base import BaseStore

from app.engine.assistant.memory.schema import MEMORY_NAMESPACE, normalize_memory
from app.engine.config import memory_config
from app.engine.core import logger

# 精确内容去重时的最近扫描条数；语义可用时先用语义 top8 缩小候选
_DEDUPE_SCAN_LIMIT = 200
_DEDUPE_SEARCH_LIMIT = 8


def memory_namespace(user_id: str | int) -> tuple[str, str]:
    """Store 命名空间：第一段必须是服务端可信 user_id，不接受模型输入。"""
    return (str(user_id), MEMORY_NAMESPACE)


class MemoryStore:
    """Store 的薄封装：只认 LangGraph BaseStore 的公共异步接口，便于测试替换。"""

    def __init__(self, store: BaseStore) -> None:
        self._store = store

    @staticmethod
    def _record(item: Any) -> dict[str, Any]:
        value = getattr(item, "value", {}) or {}
        return normalize_memory(
            value,
            key=str(getattr(item, "key", "") or ""),
            updated_at=getattr(item, "updated_at", None),
        )

    @staticmethod
    def _namespace(owner_id: str | int) -> tuple[str, str]:
        return memory_namespace(owner_id)

    async def put(self, owner_id: str | int, key: str, record: dict[str, Any]) -> None:
        """写入优先带语义索引；embedding 不可用时退回无索引，记忆不丢。"""
        # memory_id 是 Store key，不重复写进 JSONB
        payload = {field: item for field, item in record.items() if field != "memory_id"}
        try:
            await self._store.aput(self._namespace(owner_id), key, payload)
        except Exception as exc:
            logger.warning(f"记忆向量写入失败，退回无索引写入: {key}: {exc}")
            await self._store.aput(self._namespace(owner_id), key, payload, index=False)

    async def get(self, owner_id: str | int, key: str) -> dict[str, Any] | None:
        item = await self._store.aget(self._namespace(owner_id), key)
        return self._record(item) if item is not None else None

    async def records(self, owner_id: str | int, limit: int = 200) -> list[dict[str, Any]]:
        items = await self._store.asearch(self._namespace(owner_id), limit=limit)
        return [self._record(item) for item in items]

    async def search(self, owner_id: str | int, query: str, limit: int) -> list[dict[str, Any]]:
        """优先语义检索；索引缺失/不可用时退回最近条目 + 关键词过滤。"""
        query = (query or "").strip()
        namespace = self._namespace(owner_id)
        # 无索引的 Store（含测试用 InMemoryStore）会静默忽略 query 返回全部，
        # 因此必须显式判断 index_config，不能把「没抛异常」当成语义命中。
        has_index = getattr(self._store, "index_config", None) is not None
        if query and memory_config.semantic_enabled and has_index:
            try:
                items = await self._store.asearch(namespace, query=query, limit=limit)
                return [self._record(item) for item in items]
            except Exception as exc:
                logger.info(f"记忆语义检索失败，降级为关键词: {exc}")
        items = await self._store.asearch(namespace, limit=max(limit * 4, 100))
        records = [self._record(item) for item in items]
        if not query:
            return records[:limit]
        keyword = query.lower()
        return [record for record in records if keyword in record["content"].lower()][:limit]

    async def find_same(self, owner_id: str | int, content: str) -> dict[str, Any] | None:
        """精确内容去重；语义搜索只用来缩小候选，是否同一句仍由内容判定。"""
        try:
            candidates = await self.search(owner_id, content, _DEDUPE_SEARCH_LIMIT)
        except Exception:
            candidates = []
        same = next((record for record in candidates if record["content"] == content), None)
        if same is not None:
            return same
        # 语义 top8 没覆盖到时再扫最近条目，避免重复保存同一条旧记忆
        recent = await self.records(owner_id, _DEDUPE_SCAN_LIMIT)
        return next((record for record in recent if record["content"] == content), None)


__all__ = ["MemoryStore", "memory_namespace"]
