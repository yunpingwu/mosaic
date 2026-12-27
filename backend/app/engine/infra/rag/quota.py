"""硅基流动嵌入/精排分钟额度：SQLite 文件事务，跨线程/跨进程协调。

free 档占用 SILICONFLOW_TPM，Pro 档占用 SILICONFLOW_TPM_PRO；RPM 两档共享同一账号窗口。
等待上限抛 QuotaExceededError，由调用方决定切 Pro 还是报错。
shortcut: 只覆盖共享同一文件系统的进程（本机服务与脚本），多主机部署需换 Redis 等集中存储。
"""

from __future__ import annotations

import asyncio
import functools
import math
import os
import random
import sqlite3
import tempfile
import threading
import time
from pathlib import Path

from app.engine.config import embedding_config
from app.engine.core import logger

from .tokens import get_token_counter

_UNIT = 64
_WINDOW_SECONDS = 60.0
_QUOTA_WAIT_TIMEOUT = 300.0
_rpm = embedding_config.rpm
_tpm = embedding_config.tpm // _UNIT
_tpm_pro = embedding_config.tpm_pro // _UNIT
_DB_PATH = Path(tempfile.gettempdir()) / f"mosaic-siliconflow-quota-{getattr(os, 'getuid', lambda: 0)()}.sqlite3"
_lock = threading.Lock()
_initialized: set[str] = set()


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


def _connect(path: Path) -> sqlite3.Connection:
    conn = sqlite3.connect(path, timeout=10, isolation_level=None)
    key = str(path)
    if key not in _initialized:
        conn.execute("PRAGMA journal_mode=WAL")
        conn.execute(
            "CREATE TABLE IF NOT EXISTS events (bucket TEXT NOT NULL, ts REAL NOT NULL, units INTEGER NOT NULL)"
        )
        conn.execute("CREATE INDEX IF NOT EXISTS idx_events_bucket_ts ON events(bucket, ts)")
        _initialized.add(key)
    return conn


def reserve(tokens: int, tier: str = "free") -> float:
    """一次性预留 RPM 与对应档位 TPM 两项额度；未获额度返回等待秒数，不扣任何一项。"""
    if tier not in ("free", "pro"):
        raise ValueError(f"未知额度档位: {tier!r}")
    budget = _tpm if tier == "free" else _tpm_pro
    units = math.ceil(tokens / _UNIT)
    if units > budget:
        label = "SILICONFLOW_TPM" if tier == "free" else "SILICONFLOW_TPM_PRO"
        raise QuotaExceededError(f"单个请求超过 {label} 预算")
    now = time.time()
    cutoff = now - _WINDOW_SECONDS
    checks = (("rpm", 1, _rpm), (f"tpm:{tier}", units, budget))
    with _lock:
        conn = _connect(_DB_PATH)
        try:
            conn.execute("BEGIN IMMEDIATE")
            conn.execute("DELETE FROM events WHERE ts <= ?", (cutoff,))
            for bucket, cost, limit in checks:
                rows = conn.execute(
                    "SELECT ts, units FROM events WHERE bucket = ? ORDER BY ts ASC", (bucket,)
                ).fetchall()
                used = len(rows) if bucket == "rpm" else sum(row[1] for row in rows)
                if used + cost <= limit:
                    continue
                need = used + cost - limit
                freed = 0
                wait_until = now
                for ts, row_units in rows:
                    freed += 1 if bucket == "rpm" else row_units
                    wait_until = ts + _WINDOW_SECONDS
                    if freed >= need:
                        break
                delay = max(0.05, wait_until - now + 0.01)
                conn.execute("ROLLBACK")
                if delay >= 1:
                    label = "TPM" if bucket.startswith("tpm") else "RPM"
                    suffix = " (PRO)" if tier == "pro" and bucket.startswith("tpm") else ""
                    logger.info(f"硅基流动 {label}{suffix} 额度不足，等待 {delay:.1f}s 后重新检查")
                return delay
            conn.execute("INSERT INTO events(bucket, ts, units) VALUES (?, ?, ?)", ("rpm", now, 1))
            conn.execute("INSERT INTO events(bucket, ts, units) VALUES (?, ?, ?)", (f"tpm:{tier}", now, units))
            conn.execute("COMMIT")
            return 0.0
        except Exception:
            if conn.in_transaction:
                conn.execute("ROLLBACK")
            raise
        finally:
            conn.close()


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
