"""LangGraph 长期记忆 Store：AsyncPostgresStore 生命周期。

与 checkpoint 分开：checkpoint 是线程内状态，Store 是跨会话长期记忆。Store 使用
独立连接池与 ``memory_store`` schema；``setup()`` 由本模块在 lifespan 内调用建表。
"""

from __future__ import annotations

import re
from contextlib import AbstractAsyncContextManager

from langgraph.store.postgres.aio import AsyncPostgresStore

from app.engine.config import embedding_config, memory_config, postgres_config
from app.engine.core import logger
from app.engine.infra import postgres_client
from app.engine.infra.store_embeddings import BgeM3Embeddings

_SCHEMA_RE = re.compile(r"^[a-z_][a-z0-9_]*$")
_store: AsyncPostgresStore | None = None
_store_cm: AbstractAsyncContextManager[AsyncPostgresStore] | None = None

# Store 自带 prefix 主键索引；这些是记忆面板/情节查询的补充表达式索引。
# 建表由 Store.setup() 负责，这里只做幂等追加，失败不阻断启动。
_MEMORY_INDEX_DDL = (
    """
    CREATE INDEX IF NOT EXISTS idx_store_memory_status_kind
    ON {schema}.store ((value->>'status'), (value->>'kind'), updated_at DESC)
    """,
    """
    CREATE INDEX IF NOT EXISTS idx_store_memory_project
    ON {schema}.store ((value->>'project_id'), updated_at DESC)
    WHERE value ? 'project_id'
    """,
    """
    CREATE INDEX IF NOT EXISTS idx_store_memory_tags
    ON {schema}.store USING gin ((value->'tags'))
    """,
    """
    CREATE INDEX IF NOT EXISTS idx_store_episode_session
    ON {schema}.store ((value->>'session_id'), updated_at DESC)
    WHERE prefix LIKE '%.episodes'
    """,
)


def _schema() -> str:
    value = postgres_config.memory_schema
    if not _SCHEMA_RE.fullmatch(value):
        raise ValueError(f"非法 PostgreSQL schema 名: {value!r}")
    return value


def _index_config() -> dict | None:
    """记忆语义索引配置；关闭时返回 None，Store 只做普通 KV。"""
    if not memory_config.semantic_enabled:
        return None
    return {
        "dims": embedding_config.dim,
        "embed": BgeM3Embeddings(),
        "fields": ["content"],
        "distance_type": "cosine",
        "ann_index_config": {
            "kind": "hnsw",
            "m": 16,
            "ef_construction": 64,
        },
    }


def _store_context(index_config: dict | None) -> AbstractAsyncContextManager[AsyncPostgresStore]:
    """同一连接池配置，按是否带索引创建 Store 上下文。"""
    schema = _schema()
    return AsyncPostgresStore.from_conn_string(
        postgres_config.uri,
        index=index_config,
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


async def _ensure_memory_indexes() -> None:
    """在 Store 建表后补记忆查询索引；数据库权限不足只告警，不阻断聊天。"""
    schema = _schema()
    async with postgres_client.get_assistant_pool().connection() as conn:
        for statement in _MEMORY_INDEX_DDL:
            try:
                await conn.execute(statement.format(schema=schema))
            except Exception as exc:
                logger.warning(f"记忆索引创建失败（{schema}）：{exc}")


async def open_store() -> AsyncPostgresStore:
    """创建并打开 Store（幂等）；需在 checkpoint 连接池初始化之后调用。

    语义索引依赖 pgvector；镜像/扩展缺失时降级为无索引 Store——记忆仍可读写，
    检索退回关键词/最近条目，不能因为向量能力不可用而让整个服务起不来。
    """
    global _store, _store_cm
    if _store is not None:
        return _store

    schema = _schema()
    async with postgres_client.get_assistant_pool().connection() as conn:
        await conn.execute(f'CREATE SCHEMA IF NOT EXISTS "{schema}"')

    index_config = _index_config()
    cm = _store_context(index_config)
    store: AsyncPostgresStore | None = None
    try:
        store = await cm.__aenter__()
        await store.setup()
    except Exception as exc:
        if index_config is None:
            raise
        logger.warning(f"记忆语义索引初始化失败，降级为无索引 Store: {exc}")
        if store is not None:
            await cm.__aexit__(None, None, None)
        cm = _store_context(None)
        store = await cm.__aenter__()
        await store.setup()

    await _ensure_memory_indexes()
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
