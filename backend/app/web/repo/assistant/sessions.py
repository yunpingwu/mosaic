"""会话列表的读模型。索引绑定主图的快照，删除线程时由外键清理。"""

from psycopg.rows import dict_row
from psycopg.types.json import Jsonb

from app.engine.infra.postgres_client import assistant_schema, get_assistant_pool


async def setup_sessions() -> None:
    """首次建表并为旧会话、异常退出后未同步的快照登记待补全条目。"""
    schema = assistant_schema()
    async with get_assistant_pool().connection() as conn:
        await conn.execute(f"""
            CREATE TABLE IF NOT EXISTS "{schema}".sessions (
                thread_id text PRIMARY KEY,
                checkpoint_ns text NOT NULL DEFAULT '' CHECK (checkpoint_ns = ''),
                checkpoint_id text NOT NULL,
                updated_at timestamptz NOT NULL,
                summary jsonb,
                FOREIGN KEY (thread_id, checkpoint_ns, checkpoint_id)
                    REFERENCES "{schema}".checkpoints(thread_id, checkpoint_ns, checkpoint_id)
                    ON DELETE CASCADE
            )
        """)
        await conn.execute(f"""
            CREATE INDEX IF NOT EXISTS sessions_owner_updated_idx
            ON "{schema}".sessions (split_part(thread_id, ':', 1), updated_at DESC, thread_id)
        """)
        await conn.execute(f"""
            INSERT INTO "{schema}".sessions AS s (thread_id, checkpoint_id, updated_at)
            SELECT DISTINCT ON (thread_id) thread_id, checkpoint_id, (checkpoint->>'ts')::timestamptz
            FROM "{schema}".checkpoints
            WHERE checkpoint_ns = '' AND thread_id ~ '^[0-9]+:'
            ORDER BY thread_id, checkpoint_id DESC
            ON CONFLICT (thread_id) DO UPDATE SET
                checkpoint_id = excluded.checkpoint_id, updated_at = excluded.updated_at, summary = NULL
            WHERE s.checkpoint_id < excluded.checkpoint_id
        """)


async def save_summary(thread_id: str, checkpoint_id: str, summary: dict) -> None:
    """旧的并发请求不能覆盖新摘要，也不能复活已经删除的线程。"""
    schema = assistant_schema()
    async with get_assistant_pool().connection() as conn:
        await conn.execute(f"""
            INSERT INTO "{schema}".sessions AS s (thread_id, checkpoint_id, updated_at, summary)
            SELECT thread_id, checkpoint_id, (checkpoint->>'ts')::timestamptz, %s
            FROM "{schema}".checkpoints
            WHERE thread_id = %s AND checkpoint_ns = '' AND checkpoint_id = %s
            ON CONFLICT (thread_id) DO UPDATE SET
                checkpoint_id = excluded.checkpoint_id, updated_at = excluded.updated_at,
                summary = excluded.summary
            WHERE s.checkpoint_id <= excluded.checkpoint_id
        """, (Jsonb(summary), thread_id, checkpoint_id))


async def list_threads(prefix: str, limit: int = 50) -> list[dict]:
    schema = assistant_schema()
    async with get_assistant_pool().connection() as conn:
        async with conn.cursor(row_factory=dict_row) as cur:
            await cur.execute(f"""
                SELECT thread_id, updated_at, summary FROM "{schema}".sessions
                WHERE split_part(thread_id, ':', 1) = %s
                ORDER BY updated_at DESC, thread_id LIMIT %s
            """, (prefix.removesuffix(":"), limit))
            return [dict(row, updated_at=row["updated_at"].isoformat()) for row in await cur.fetchall()]


async def stale_threads(after: str, limit: int = 50) -> list[str]:
    """分页查找超过一天未更新且有历史主图快照的 Web 线程。"""
    schema = assistant_schema()
    async with get_assistant_pool().connection() as conn:
        async with conn.cursor(row_factory=dict_row) as cur:
            await cur.execute(
                f"""
                SELECT thread_id FROM "{schema}".checkpoints
                WHERE checkpoint_ns = '' AND thread_id > %s AND thread_id ~ '^[0-9]+:'
                GROUP BY thread_id
                HAVING count(*) > 1
                   AND max((checkpoint->>'ts')::timestamptz) < now() - interval '1 day'
                ORDER BY thread_id LIMIT %s
                """,
                (after, limit),
            )
            return [row["thread_id"] for row in await cur.fetchall()]
