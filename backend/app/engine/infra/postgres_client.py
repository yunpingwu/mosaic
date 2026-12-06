"""PostgreSQL checkpoint 连接池与 schema 管理。

当前只有对话图挂 ``AsyncPostgresSaver``，使用独立的 ``assistant`` schema；
摄入图不挂 checkpointer（产物在 work_dir），因此启动时不再为它维护连接池。
"""

from __future__ import annotations

import re

from psycopg.rows import dict_row
from psycopg_pool import AsyncConnectionPool

from app.engine.config import postgres_config
from app.engine.core import logger

# schema 名只允许小写标识符：search_path 里不带引号，大小写会被 PostgreSQL 折叠
_SCHEMA_RE = re.compile(r"^[a-z_][a-z0-9_]*$")

_assistant_pool: AsyncConnectionPool | None = None


def _schema_name(value: str) -> str:
    """校验并返回 schema 名；配置写错时尽早报错，避免拼进 SQL 后才发现。"""
    if not _SCHEMA_RE.fullmatch(value):
        raise ValueError(f"非法 PostgreSQL schema 名: {value!r}（只允许小写字母/数字/下划线）")
    return value


def _pool_kwargs(schema: str) -> dict:
    """连接参数：autocommit 是 checkpoint 迁移里 CREATE INDEX CONCURRENTLY 的前提。"""
    return {
        "autocommit": True,
        "prepare_threshold": 0,
        "row_factory": dict_row,
        # pg_stat_activity 里能直接看出连接属于哪条流水线
        "application_name": f"grad_assist_checkpoint_{schema}",
        # 每条连接进入目标 schema；public 兜底，避免扩展/函数找不到
        "options": f"-c search_path={schema},public",
    }


async def _open_pool(schema: str) -> AsyncConnectionPool:
    """创建并打开一个连接池；open=False + 显式 open() 是 psycopg_pool 3.2 的推荐写法。

    ``check`` 在每次取连接时做一次轻量探活，避免把已被服务端/网络断开的连接交给
    LangGraph；``max_idle``/``max_lifetime`` 让空闲与长命连接定期退役，防止连接泄漏
    和长时间事务残留。
    """
    pool = AsyncConnectionPool(
        conninfo=postgres_config.uri,
        open=False,
        min_size=postgres_config.pool_min_size,
        max_size=postgres_config.pool_max_size,
        timeout=postgres_config.pool_timeout,
        max_idle=postgres_config.pool_max_idle,
        max_lifetime=postgres_config.pool_max_lifetime,
        check=AsyncConnectionPool.check_connection,
        name=f"checkpoint-{schema}",
        kwargs=_pool_kwargs(schema),
    )
    await pool.open(wait=True)
    return pool


async def _ensure_schema(pool: AsyncConnectionPool, schema: str) -> None:
    """建 schema（幂等）；表由 AsyncPostgresSaver.setup() 负责。"""
    async with pool.connection() as conn:
        await conn.execute(f'CREATE SCHEMA IF NOT EXISTS "{schema}"')


async def open_pools() -> None:
    """初始化 checkpoint 连接池与 assistant schema（幂等；应用 lifespan 启动时调用）。"""
    global _assistant_pool
    if _assistant_pool is not None:
        return

    assistant_schema = _schema_name(postgres_config.assistant_schema)
    try:
        _assistant_pool = await _open_pool(assistant_schema)
        await _ensure_schema(_assistant_pool, assistant_schema)
    except Exception:
        await close_pools()
        raise

    logger.info(f"PostgreSQL 连接池已就绪（schema: {assistant_schema}）")


async def close_pools() -> None:
    """关闭连接池（幂等）。"""
    global _assistant_pool
    if _assistant_pool is not None:
        await _assistant_pool.close()
        _assistant_pool = None
    logger.info("PostgreSQL 连接池已关闭")


def get_assistant_pool() -> AsyncConnectionPool:
    """取对话图的连接池；未初始化时给出明确错误（而不是 None 上的属性错误）。"""
    if _assistant_pool is None:
        raise RuntimeError("PostgreSQL 连接池尚未初始化（应在 FastAPI lifespan 中调用 open_pools）")
    return _assistant_pool


def assistant_schema() -> str:
    """校验并返回对话图 schema 名；业务查询用它拼受限标识符。"""
    return _schema_name(postgres_config.assistant_schema)
