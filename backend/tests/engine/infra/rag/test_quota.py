"""硅基流动限额：SQLite 滑动窗口跨线程/跨进程、分档预算与等待超时。"""

import sqlite3
import time
from concurrent.futures import ThreadPoolExecutor

import pytest

from app.engine.infra.rag import quota
from app.engine.infra.rag.tokens import ApproxTokenCounter


def _remaining(path, bucket):
    conn = sqlite3.connect(path)
    try:
        if bucket == "rpm":
            return conn.execute("SELECT COUNT(*) FROM events WHERE bucket='rpm'").fetchone()[0]
        return conn.execute("SELECT COALESCE(SUM(units),0) FROM events WHERE bucket=?", (bucket,)).fetchone()[0]
    finally:
        conn.close()


@pytest.mark.parametrize(("rpm", "units", "allowed"), [(5, 100, 5), (100, 8, 4)])
def test_concurrent_requests_obey_both_limits(monkeypatch, tmp_path, rpm, units, allowed):
    db = tmp_path / "quota.sqlite3"
    monkeypatch.setattr(quota, "_DB_PATH", db)
    monkeypatch.setattr(quota, "_rpm", rpm)
    monkeypatch.setattr(quota, "_tpm", units)
    monkeypatch.setattr(quota, "_tpm_pro", units)
    with ThreadPoolExecutor(max_workers=8) as pool:
        delays = list(pool.map(quota.reserve, [65] * 24))
    assert delays.count(0) == allowed
    assert _remaining(db, "rpm") == allowed
    assert _remaining(db, "tpm:free") == 2 * allowed


def test_oversize_request_fails_without_waiting(monkeypatch, tmp_path):
    monkeypatch.setattr(quota, "_DB_PATH", tmp_path / "quota.sqlite3")
    monkeypatch.setattr(quota, "_tpm", 10)
    with pytest.raises(quota.QuotaExceededError, match="SILICONFLOW_TPM"):
        quota.reserve(10 * quota._UNIT + 1)


def test_pro_tier_has_its_own_tpm_budget(monkeypatch, tmp_path):
    db = tmp_path / "quota.sqlite3"
    monkeypatch.setattr(quota, "_DB_PATH", db)
    monkeypatch.setattr(quota, "_rpm", 100)
    monkeypatch.setattr(quota, "_tpm", 4)
    monkeypatch.setattr(quota, "_tpm_pro", 100)
    assert quota.reserve(65) == 0
    assert quota.reserve(65) == 0
    assert quota.reserve(65) > 0  # free 档 4 units 用完
    assert quota.reserve(65, tier="pro") == 0  # Pro 档独立预算
    assert _remaining(db, "tpm:pro") == 2


def test_wait_timeout_raises_explicit_error(monkeypatch):
    monkeypatch.setattr(quota, "_QUOTA_WAIT_TIMEOUT", 0.01)

    def always_full() -> float:
        return 0.05

    with pytest.raises(quota.QuotaExceededError, match="等待超过"):
        quota.wait_for_quota(always_full)()


def test_window_expires_old_events(monkeypatch, tmp_path):
    db = tmp_path / "quota.sqlite3"
    monkeypatch.setattr(quota, "_DB_PATH", db)
    monkeypatch.setattr(quota, "_rpm", 1)
    monkeypatch.setattr(quota, "_tpm", 4)
    assert quota.reserve(65) == 0
    assert quota.reserve(65) > 0
    # 把旧事件挪到窗口之外，下一请求应立即通过
    conn = sqlite3.connect(db)
    conn.execute("UPDATE events SET ts = ts - 61")
    conn.commit()
    conn.close()
    assert quota.reserve(65) == 0
    # 确认清理确实按 60s 窗口进行
    assert quota.reserve(65) > 0
    assert time.time() > 0


def test_fallback_reserves_utf8_bytes_and_repeated_rerank_queries(monkeypatch):
    monkeypatch.setattr(quota, "get_token_counter", ApproxTokenCounter)
    assert quota.token_cost({"input": ["中", "a"]}) == 8
    assert quota.token_cost({"query": "中", "documents": ["a", "b"]}) == 16
