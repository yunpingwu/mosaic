"""记忆 M2 回填：给 M1 旧记录补字段并生成 Store 语义向量。

用法（在 backend/ 下）：
    uv run python -m tools.memory_backfill --dry-run
    uv run python -m tools.memory_backfill

前提：PostgreSQL 已安装 pgvector；扩展缺失时 open_store 会降级为无索引 Store，
脚本仍会补字段，但不会生成向量（日志会提示）。
"""

from __future__ import annotations

import argparse
import asyncio
import re

from app.engine.config import postgres_config
from app.engine.infra import postgres_client
from app.engine.infra.postgres_store import close_store, open_store
from app.engine.memory.schema import (
    EPISODE_NAMESPACE,
    MEMORY_NAMESPACE,
    normalize_episode,
    normalize_memory,
)

_SCHEMA_RE = re.compile(r"^[a-z_][a-z0-9_]*$")


def _schema() -> str:
    schema = postgres_config.memory_schema
    if not _SCHEMA_RE.fullmatch(schema):
        raise SystemExit(f"非法 POSTGRES_MEMORY_SCHEMA: {schema!r}")
    return schema


async def _owners(namespace: str) -> list[str]:
    """按 prefix 第一段找有记忆的 owner；只跑实际存在的用户，不扫全库。"""
    schema = _schema()
    async with postgres_client.get_assistant_pool().connection() as conn:
        result = await conn.execute(
            f"SELECT DISTINCT split_part(prefix, '.', 1) AS owner_id "
            f"FROM {schema}.store WHERE prefix LIKE %s",
            (f"%.{namespace}",),
        )
        return [str(row["owner_id"]) for row in await result.fetchall() if row["owner_id"]]


async def _keys(owner_id: str, namespace: str) -> list[str]:
    schema = _schema()
    async with postgres_client.get_assistant_pool().connection() as conn:
        result = await conn.execute(
            f"SELECT key FROM {schema}.store WHERE prefix = %s ORDER BY key",
            (f"{owner_id}.{namespace}",),
        )
        return [str(row["key"]) for row in await result.fetchall()]


async def _restore_updated_at(owner_id: str, namespace: str) -> None:
    """aput 会把表列 updated_at 刷新为 now；按 value.updated_at 还原，避免记忆排序被回填打乱。"""
    schema = _schema()
    async with postgres_client.get_assistant_pool().connection() as conn:
        await conn.execute(
            f"UPDATE {schema}.store SET updated_at = (value->>'updated_at')::timestamptz "
            f"WHERE prefix = %s AND value ? 'updated_at'",
            (f"{owner_id}.{namespace}",),
        )


async def run(*, dry_run: bool) -> int:
    await postgres_client.open_pools()
    store = await open_store()
    total = 0
    try:
        for namespace, normalizer in (
            (MEMORY_NAMESPACE, normalize_memory),
            (EPISODE_NAMESPACE, normalize_episode),
        ):
            for owner_id in await _owners(namespace):
                keys = await _keys(owner_id, namespace)
                for key in keys:
                    item = await store.aget((owner_id, namespace), key)
                    if item is None:
                        continue
                    value = normalizer(
                        getattr(item, "value", {}) or {},
                        key=key,
                        updated_at=getattr(item, "updated_at", None),
                    )
                    value.pop("memory_id", None)
                    total += 1
                    if dry_run:
                        continue
                    # 重放会触发 Store 的 content 向量生成；索引不可用时由 open_store 降级
                    await store.aput((owner_id, namespace), key, value)
                if not dry_run and keys:
                    await _restore_updated_at(owner_id, namespace)
                print(f"{namespace}: owner={owner_id} keys={len(keys)}")
    finally:
        await close_store()
        await postgres_client.close_pools()
    print(f"{'dry-run ' if dry_run else ''}处理记录: {total}")
    return 0


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--dry-run", action="store_true", help="只统计，不写回 Store")
    args = parser.parse_args()
    return asyncio.run(run(dry_run=args.dry_run))


if __name__ == "__main__":
    raise SystemExit(main())
