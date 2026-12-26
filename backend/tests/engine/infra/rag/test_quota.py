from concurrent.futures import ThreadPoolExecutor

import pytest
from limits import RateLimitItemPerMinute
from limits.storage import MemoryStorage
from limits.strategies import MovingWindowRateLimiter

from app.engine.infra.rag import quota
from app.engine.infra.rag.tokens import ApproxTokenCounter


@pytest.mark.parametrize(("rpm", "units", "allowed"), [(5, 100, 5), (100, 8, 4)])
def test_concurrent_requests_obey_both_limits(monkeypatch, rpm, units, allowed):
    monkeypatch.setattr(quota, "_window", MovingWindowRateLimiter(MemoryStorage()))
    monkeypatch.setattr(quota, "_rpm", RateLimitItemPerMinute(rpm))
    monkeypatch.setattr(quota, "_tpm", RateLimitItemPerMinute(units))
    with ThreadPoolExecutor(max_workers=8) as pool:
        delays = list(pool.map(quota.reserve, [65] * 24))
    assert delays.count(0) == allowed
    assert quota._window.get_window_stats(quota._rpm, "rpm").remaining == rpm - allowed
    assert quota._window.get_window_stats(quota._tpm, "tpm").remaining == units - 2 * allowed


def test_oversize_request_fails_without_waiting():
    with pytest.raises(ValueError, match="SILICONFLOW_TPM"):
        quota.reserve(quota._tpm.amount * quota._UNIT + 1)


def test_fallback_reserves_utf8_bytes_and_repeated_rerank_queries(monkeypatch):
    monkeypatch.setattr(quota, "get_token_counter", ApproxTokenCounter)
    assert quota.token_cost({"input": ["中", "a"]}) == 8
    assert quota.token_cost({"query": "中", "documents": ["a", "b"]}) == 16
