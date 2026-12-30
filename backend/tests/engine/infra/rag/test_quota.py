"""共享限流与档位、入库预留和等待超时。"""

import asyncio
import multiprocessing
from concurrent.futures import ProcessPoolExecutor
from uuid import uuid4

import pytest

from app.engine.config import embedding_config
from app.engine.config.settings import EmbeddingSettings
from app.engine.infra.rag import quota
from app.engine.infra.rag.tokens import ApproxTokenCounter


def test_limits_follow_environment(monkeypatch):
    monkeypatch.setenv("SILICONFLOW_RPM", "8000")
    monkeypatch.setenv("SILICONFLOW_TPM", "4000000")
    monkeypatch.setenv("SILICONFLOW_TPM_PRO", "9000000")
    monkeypatch.setenv("SILICONFLOW_SEARCH_RESERVE_PERCENT", "10")
    monkeypatch.setattr(quota, "embedding_config", EmbeddingSettings())
    assert quota._limits("free") == (8000, 4000000)
    assert quota._limits("pro") == (8000, 9000000)
    with quota.ingestion_quota():
        assert quota._limits("free") == (7200, 3600000)
        assert quota._limits("pro") == (7200, 8100000)
        assert asyncio.run(asyncio.to_thread(quota._limits, "free")) == (7200, 3600000)
    assert quota._limits("free") == (8000, 4000000)


def test_delay_waits_for_both_limits_and_separates_tokens():
    rows = [(100, 3, 20, 90), (105, 1, 80, 0)]
    assert quota._delay(rows, 90, "free", 25, 4, 100) == 15
    assert quota._delay(rows, 90, "pro", 10, 4, 100) == 10
    assert quota._delay(rows, 90, "pro", 10, 5, 100) == 0
    assert quota._delay(rows, 90, "free", 1, 5, 100) == 10


def test_oversize_request_fails_without_waiting(monkeypatch):
    monkeypatch.setattr(embedding_config, "tpm", 100)
    with pytest.raises(quota.QuotaExceededError, match="SILICONFLOW_TPM"):
        quota.reserve(101)


def test_wait_timeout_raises_explicit_error(monkeypatch):
    monkeypatch.setattr(quota, "_QUOTA_WAIT_TIMEOUT", 0.01)

    def always_full() -> float:
        return 0.05

    with pytest.raises(quota.QuotaExceededError, match="等待超过"):
        quota.wait_for_quota(always_full)()


def test_fallback_reserves_utf8_bytes_and_repeated_rerank_queries(monkeypatch):
    monkeypatch.setattr(quota, "get_token_counter", ApproxTokenCounter)
    assert quota.token_cost({"input": ["中", "a"]}) == 8
    assert quota.token_cost({"query": "中", "documents": ["a", "b"]}) == 16


def _ingest_requests(group):
    embedding_config.quota_group = group
    embedding_config.rpm = 20
    embedding_config.tpm = 1800
    embedding_config.search_reserve_percent = 10
    with quota.ingestion_quota():
        return sum(quota.reserve(100) == 0 for _ in range(12))


@pytest.mark.integration
def test_postgres_shared_window(monkeypatch):
    """真实 PostgreSQL，多进程使用随机独立组，无外部模型请求。"""
    group = f"test-{uuid4()}"
    monkeypatch.setattr(embedding_config, "quota_group", group)
    monkeypatch.setattr(embedding_config, "rpm", 20)
    monkeypatch.setattr(embedding_config, "tpm", 1800)
    monkeypatch.setattr(embedding_config, "tpm_pro", 200)
    try:
        with ProcessPoolExecutor(max_workers=4, mp_context=multiprocessing.get_context("spawn")) as pool:
            assert sum(pool.map(_ingest_requests, [group] * 4)) == 16
        assert quota.reserve(200) == 0
        assert quota.reserve(1) > 0
        assert quota.reserve(200, tier="pro") == 0
        assert quota.reserve(1, tier="pro") > 0
        monkeypatch.setattr(embedding_config, "tpm", 5000)
        assert quota.reserve(100) == quota.reserve(100) == 0
        assert quota.reserve(1) > 0
        monkeypatch.setattr(embedding_config, "rpm", 21)
        assert quota.reserve(1) == 0
        with quota._get_pool().connection() as conn:
            conn.execute("UPDATE knowledge.siliconflow_quota SET expires_at = expires_at - 65 WHERE quota_group = %s", (group,))
        assert quota.reserve(5000) == 0
    finally:
        with quota._get_pool().connection() as conn:
            conn.execute("DELETE FROM knowledge.siliconflow_quota WHERE quota_group = %s", (group,))
