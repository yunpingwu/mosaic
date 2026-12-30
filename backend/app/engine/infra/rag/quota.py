"""硅基流动嵌入与精排共用 PostgreSQL 滑动窗口。每秒一行，按数据库时间过期。"""

from __future__ import annotations

import asyncio
import atexit
import functools
import math
import os
import random
import threading
import time
from contextlib import contextmanager
from contextvars import ContextVar

from psycopg_pool import ConnectionPool

from app.engine.config import embedding_config, postgres_config
from app.engine.core import logger

from .tokens import get_token_counter

_WINDOW_SECONDS = 60
_QUOTA_WAIT_TIMEOUT = 300.0
_ingesting = ContextVar("siliconflow_ingestion", default=False)
_pool_lock = threading.Lock()
_pool: ConnectionPool | None = None
_pool_pid: int | None = None


def _get_pool() -> ConnectionPool:
    # 兼容同步脚本和多个事件循环。每个进程仅在第一次请求时打开一个同步连接池。
    global _pool, _pool_pid
    with _pool_lock:
        if _pool is None or _pool_pid != os.getpid():
            _pool = ConnectionPool(
                postgres_config.uri,
                min_size=0,
                max_size=1,
                open=True,
                timeout=postgres_config.pool_timeout,
                max_idle=postgres_config.pool_max_idle,
                max_lifetime=postgres_config.pool_max_lifetime,
            )
            _pool_pid = os.getpid()
            atexit.register(_pool.close)
        return _pool


@contextmanager
def ingestion_quota():
    """仅对当前索引任务保留搜索余量，asyncio.to_thread 会继承此上下文。"""
    token = _ingesting.set(True)
    try:
        yield
    finally:
        _ingesting.reset(token)


class QuotaExceededError(RuntimeError):
    """等待本地 TPM/RPM 额度超过 300s；或单个请求超过整分钟预算。"""


def token_cost(payload: dict) -> int:
    counter = get_token_counter()

    def count(text: str) -> int:
        # 切分的近似系数可能低估代码和数字。没有 tokenizer 时用 UTF-8 字节保守预留。
        return (counter.count(text) if counter.name == "bge-m3" else len(text.encode())) + 2

    if "input" in payload:
        return sum(map(count, payload["input"]))
    return sum(map(count, payload["documents"])) + count(payload["query"]) * len(payload["documents"])


def _limits(tier: str) -> tuple[int, int]:
    if tier not in ("free", "pro"):
        raise ValueError(f"未知额度档位: {tier!r}")
    rpm = embedding_config.rpm
    tpm = embedding_config.tpm if tier == "free" else embedding_config.tpm_pro
    if _ingesting.get():
        percent = 100 - embedding_config.search_reserve_percent
        return max(1, rpm * percent // 100), max(1, tpm * percent // 100)
    return rpm, tpm


def _delay(rows, now: float, tier: str, tokens: int, rpm: int, tpm: int) -> float:
    """从最早过期的桶开始释放，找到两项额度同时满足的时间。"""
    column = 2 if tier == "free" else 3
    need_requests = sum(row[1] for row in rows) + 1 - rpm
    need_tokens = sum(row[column] for row in rows) + tokens - tpm
    if need_requests <= 0 and need_tokens <= 0:
        return 0.0
    for row in rows:
        need_requests -= row[1]
        need_tokens -= row[column]
        if need_requests <= 0 and need_tokens <= 0:
            return max(0.05, row[0] - now)
    raise ValueError("单个请求超过限流窗口")


def reserve(tokens: int, tier: str = "free") -> float:
    """原子预留共享 RPM 和对应档位的 TPM。等待期间不持有连接或事务锁。"""
    rpm, tpm = _limits(tier)
    if tokens > tpm:
        label = "SILICONFLOW_TPM" if tier == "free" else "SILICONFLOW_TPM_PRO"
        raise QuotaExceededError(f"单个请求超过 {label} 可用预算 {tpm}")
    group = embedding_config.quota_group
    with _get_pool().connection() as conn:
        # 同组进程串行检查和记账。锁在事务提交或回滚时自动释放。
        conn.execute("SELECT pg_advisory_xact_lock(724513, hashtext(%s))", (group,))
        now = conn.execute("SELECT extract(epoch FROM clock_timestamp())::float8").fetchone()[0]
        conn.execute(
            "DELETE FROM knowledge.siliconflow_quota WHERE quota_group = %s AND expires_at <= %s",
            (group, int(now)),
        )
        rows = conn.execute(
            "SELECT expires_at, requests, free_tokens, pro_tokens FROM knowledge.siliconflow_quota WHERE quota_group = %s ORDER BY expires_at",
            (group,),
        ).fetchall()
        delay = _delay(rows, now, tier, tokens, rpm, tpm)
        if not delay:
            # 向上取整到秒，最多多等不到一秒，避免提前释放。
            conn.execute(
                """
                INSERT INTO knowledge.siliconflow_quota AS q
                    (quota_group, expires_at, requests, free_tokens, pro_tokens)
                VALUES (%s, %s, 1, %s, %s)
                ON CONFLICT (quota_group, expires_at) DO UPDATE SET
                    requests = q.requests + 1,
                    free_tokens = q.free_tokens + excluded.free_tokens,
                    pro_tokens = q.pro_tokens + excluded.pro_tokens
                """,
                (group, math.ceil(now) + _WINDOW_SECONDS, tokens if tier == "free" else 0, tokens if tier == "pro" else 0),
            )
    if delay >= 1:
        logger.info(f"硅基流动 {tier} 额度不足，等待 {delay:.1f}s 后重新检查")
    return delay


def wait_for_quota(fn):
    """轮询 reserve 直到拿到额度；超时抛 QuotaExceededError，并加抖动避免并发惊群。"""
    if asyncio.iscoroutinefunction(fn):

        @functools.wraps(fn)
        async def async_wrapper(*args, **kwargs):
            deadline = time.monotonic() + _QUOTA_WAIT_TIMEOUT
            while True:
                delay = await fn(*args, **kwargs)
                if not delay:
                    return 0.0
                if time.monotonic() + delay > deadline:
                    raise QuotaExceededError(f"硅基流动额度等待超过 {_QUOTA_WAIT_TIMEOUT:.0f}s")
                await asyncio.sleep(delay + random.uniform(0.0, min(0.5, delay * 0.05)))

        return async_wrapper

    @functools.wraps(fn)
    def sync_wrapper(*args, **kwargs):
        deadline = time.monotonic() + _QUOTA_WAIT_TIMEOUT
        while True:
            delay = fn(*args, **kwargs)
            if not delay:
                return 0.0
            if time.monotonic() + delay > deadline:
                raise QuotaExceededError(f"硅基流动额度等待超过 {_QUOTA_WAIT_TIMEOUT:.0f}s")
            time.sleep(delay + random.uniform(0.0, min(0.5, delay * 0.05)))

    return sync_wrapper
