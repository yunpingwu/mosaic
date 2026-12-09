"""LangGraph 长期记忆 Store：AsyncPostgresStore 生命周期。

与 checkpoint 分开：checkpoint 是线程内状态，Store 是跨会话长期记忆。Store 使用
独立连接池与 ``memory_store`` schema；``setup()`` 由本模块在 lifespan 内调用建表。
"""

from __future__ import annotations

import re
from contextlib import AbstractAsyncContextManager

from langgraph.store.postgres.aio import AsyncPostgresStore

from app.engine.config import postgres_config
from app.engine.core import logger
from app.engine.infra import postgres_client

_SCHEMA_RE = re.compile(r"^[a-z_][a-z0-9_]*$")
_store: AsyncPostgresStore | None = None
_store_cm: AbstractAsyncContextManager[AsyncPostgresStore] | None = None


def _schema() -> str:
    value = postgres_config.memory_schema
    if not _SCHEMA_RE.fullmatch(value):
        raise ValueError(f"非法 PostgreSQL schema 名: {value!r}")
    return value


async def open_store() -> AsyncPostgresStore:
    """创建并打开 Store（幂等）；需在 checkpoint 连接池初始化之后调用。"""
    global _store, _store_cm
    if _store is not None:
        return _store

    schema = _schema()
    async with postgres_client.get_assistant_pool().connection() as conn:
        await conn.execute(f'CREATE SCHEMA IF NOT EXISTS "{schema}"')

    cm = AsyncPostgresStore.from_conn_string(
        postgres_config.uri,
        pool_config={
            "min_size": postgres_config.pool_min_size,
            "max_size": postgres_config.pool_max_size,
            "name": "memory-store",
            "kwargs": {
                "application_name": "grad_assist_memory_store",
                "options": f"-c search_path={schema},public",
            },
        },
    )
    store = await cm.__aenter__()
    try:
        await store.setup()
    except Exception:
        await cm.__aexit__(None, None, None)
        raise
    _store, _store_cm = store, cm
    logger.info(f"PostgreSQL Store 已就绪（schema: {schema}）")
    return store


async def close_store() -> None:
    """关闭 Store 连接池（幂等）。"""
    global _store, _store_cm
    if _store_cm is not None:
        await _store_cm.__aexit__(None, None, None)
    _store = None
    _store_cm = None
    logger.info("PostgreSQL Store 已关闭")


def get_store() -> AsyncPostgresStore:
    """取 Store；未初始化时给出明确错误。"""
    if _store is None:
        raise RuntimeError("长期记忆 Store 尚未初始化（应在 FastAPI lifespan 中调用 open_store）")
    return _store


def memory_namespace(user_id: str | int) -> tuple[str, str]:
    """Store 命名空间：第一段必须是服务端可信 user_id，不接受模型输入。"""
    return (str(user_id), "memories")


__all__ = ["close_store", "get_store", "memory_namespace", "open_store"]
