import asyncio
import threading

import httpx
import pytest

from app.engine.config import embedding_config
from app.engine.infra.rag import agenerate_embeddings, arerank_scores, client, embedding, generate_embeddings
from app.engine.infra.rag.tokens import ApproxTokenCounter


@pytest.fixture(autouse=True)
def isolate_quota(monkeypatch):
    monkeypatch.setattr(client, "reserve", lambda tokens, tier: 0)
    monkeypatch.setattr(embedding_config, "pro_fallback", False)


@pytest.fixture
def api(monkeypatch):
    monkeypatch.setattr(embedding_config, "api_key", "test-key")
    monkeypatch.setattr(embedding_config, "dim", 2)

    def respond(body, status=200):
        def post(endpoint, *, json, headers):
            assert headers == {"Authorization": "Bearer test-key"}
            return httpx.Response(status, json=body, request=httpx.Request("POST", "https://example.org"))

        monkeypatch.setattr(client._client, "post", post)

    return respond


def test_restore_rerank_order(api):
    api({"results": [{"index": 1, "relevance_score": 0.9}, {"index": 0, "relevance_score": 0.1}]})
    assert asyncio.run(arerank_scores("苹果", ["钢铁", "水果"])) == [0.1, 0.9]


def test_validate_embedding_response(api):
    api({"data": [{"index": 0, "embedding": [1]}]})
    with pytest.raises(ValueError, match="维度"):
        generate_embeddings(["文本"])
    api({"data": [{"index": 0}, {"index": 0}]})
    with pytest.raises(ValueError, match="索引"):
        generate_embeddings(["甲", "乙"])


def test_invalid_key_does_not_echo_body(api):
    api({"message": "test-key"}, 401)
    with pytest.raises(ValueError, match="401") as exc:
        generate_embeddings(["文本"])
    assert "test-key" not in str(exc.value)


def test_retry_only_failed_batch_and_charge_each_attempt(monkeypatch):
    attempts, costs = [], []

    def post(endpoint, *, json, headers):
        texts = json["input"]
        attempts.append(len(texts))
        request = httpx.Request("POST", "https://example.org")
        if len(attempts) == 2:
            return httpx.Response(429, headers={"Retry-After": "0"}, request=request)
        rows = [{"index": i, "embedding": [float(text)]} for i, text in enumerate(texts)]
        return httpx.Response(200, json={"data": rows}, request=request)

    monkeypatch.setattr(embedding_config, "dim", 1)
    monkeypatch.setattr(embedding_config, "api_key", "test")
    monkeypatch.setattr(client, "token_cost", lambda payload: len(payload["input"]))
    monkeypatch.setattr(client, "reserve", lambda tokens, tier: costs.append(tokens) or 0)
    monkeypatch.setattr(client._client, "post", post)
    result = asyncio.run(agenerate_embeddings(list(map(str, range(33)))))
    assert attempts == costs == [32, 1, 1]
    assert result["dense"] == [[i] for i in range(33)]


def test_quota_wait_is_cancellable(monkeypatch):
    async def run():
        blocked = asyncio.Event()
        loop = asyncio.get_running_loop()
        loop_thread = threading.get_ident()
        workers = []

        def busy(tokens, tier):
            workers.append(threading.get_ident())
            loop.call_soon_threadsafe(blocked.set)
            return 60

        monkeypatch.setattr(client, "reserve", busy)
        task = asyncio.create_task(client._areserve(100))
        await asyncio.wait_for(blocked.wait(), 1)
        assert loop_thread not in workers
        task.cancel()
        with pytest.raises(asyncio.CancelledError):
            await task

    asyncio.run(run())


def test_oversized_input_is_clipped_before_embedding(monkeypatch):
    """完整表格块可能远超模型输入上限，发请求前必须按 token 上限截断。"""
    seen: list[str] = []

    def post(endpoint, *, json, headers):
        seen.extend(json["input"])
        rows = [{"index": i, "embedding": [1.0]} for i, _ in enumerate(json["input"])]
        return httpx.Response(200, json={"data": rows}, request=httpx.Request("POST", "https://example.org"))

    monkeypatch.setattr(embedding_config, "dim", 1)
    monkeypatch.setattr(embedding_config, "api_key", "test")
    monkeypatch.setattr(client, "token_cost", lambda payload: 1)
    monkeypatch.setattr(client, "reserve", lambda tokens, tier: 0)
    monkeypatch.setattr(embedding, "get_token_counter", lambda: ApproxTokenCounter())
    monkeypatch.setattr(client._client, "post", post)
    huge = "英文表格内容" * 2000
    generate_embeddings([huge])
    assert len(seen) == 1
    assert ApproxTokenCounter().count(seen[0]) <= 8192 - 64


def test_retry_transient_400_embedding(monkeypatch):
    """嵌入偶发 400 可重试成功；401 仍然立即失败。"""
    attempts = []

    def post(endpoint, *, json, headers):
        attempts.append(1)
        request = httpx.Request("POST", "https://example.org")
        if len(attempts) == 1:
            return httpx.Response(400, headers={"Retry-After": "0"}, json={"message": "busy"}, request=request)
        rows = [{"index": i, "embedding": [1.0]} for i in range(len(json["input"]))]
        return httpx.Response(200, json={"data": rows}, request=request)

    monkeypatch.setattr(embedding_config, "dim", 1)
    monkeypatch.setattr(embedding_config, "api_key", "test")
    monkeypatch.setattr(client, "token_cost", lambda payload: 1)
    monkeypatch.setattr(client, "reserve", lambda tokens, tier: 0)
    monkeypatch.setattr(client._client, "post", post)
    result = generate_embeddings(["文本"])
    assert len(attempts) == 2
    assert result["dense"] == [[1.0]]


def test_batches_respect_token_budget(monkeypatch):
    monkeypatch.setattr(embedding, "get_token_counter", lambda: ApproxTokenCounter())
    monkeypatch.setattr(embedding, "EMBEDDING_MAX_BATCH_TOKENS", 100)
    texts = ["字" * 50] * 5
    batches = list(embedding._batches(texts))
    counter = ApproxTokenCounter()
    assert sum(len(b["input"]) for b in batches) == 5
    assert len(batches) >= 3
    for payload in batches:
        assert len(payload["input"]) <= 32
        assert sum(counter.count(t) + 2 for t in payload["input"]) <= 100


def _fallback_post(seen, fail_free=True):
    def post(endpoint, *, json, headers):
        seen.append(json["model"])
        request = httpx.Request("POST", "https://example.org")
        if fail_free and not json["model"].startswith("Pro/"):
            return httpx.Response(500, headers={"Retry-After": "0"}, request=request)
        rows = [{"index": i, "embedding": [1.0]} for i in range(len(json["input"]))]
        return httpx.Response(200, json={"data": rows}, request=request)

    return post


def test_sync_embedding_falls_back_to_pro_after_retries(monkeypatch):
    monkeypatch.setattr(embedding_config, "pro_fallback", True)
    seen, tiers = [], []

    def reserve(tokens, tier="free"):
        tiers.append(tier)
        return 0

    monkeypatch.setattr(embedding_config, "dim", 1)
    monkeypatch.setattr(embedding_config, "api_key", "test")
    monkeypatch.setattr(client, "token_cost", lambda payload: 1)
    monkeypatch.setattr(client, "reserve", reserve)
    monkeypatch.setattr(client._client, "post", _fallback_post(seen))
    assert generate_embeddings(["文本"])["dense"] == [[1.0]]
    model = embedding_config.model_name
    assert seen == [model] * 4 + [f"Pro/{model}"]
    assert tiers[-1] == "pro"


def test_async_embedding_falls_back_to_pro_after_retries(monkeypatch):
    monkeypatch.setattr(embedding_config, "pro_fallback", True)
    seen, tiers = [], []

    def reserve(tokens, tier="free"):
        tiers.append(tier)
        return 0

    monkeypatch.setattr(embedding_config, "dim", 1)
    monkeypatch.setattr(embedding_config, "api_key", "test")
    monkeypatch.setattr(client, "token_cost", lambda payload: 1)
    monkeypatch.setattr(client, "reserve", reserve)
    monkeypatch.setattr(client._client, "post", _fallback_post(seen))
    assert asyncio.run(agenerate_embeddings(["文本"]))["dense"] == [[1.0]]
    model = embedding_config.model_name
    assert seen == [model] * 4 + [f"Pro/{model}"]
    assert tiers[-1] == "pro"


def test_quota_exhausted_falls_back_to_pro(monkeypatch):
    from app.engine.infra.rag.quota import QuotaExceededError

    monkeypatch.setattr(embedding_config, "pro_fallback", True)
    seen, tiers = [], []

    def reserve(tokens, tier="free"):
        tiers.append(tier)
        if tier == "free":
            raise QuotaExceededError("free exhausted")
        return 0

    monkeypatch.setattr(embedding_config, "dim", 1)
    monkeypatch.setattr(embedding_config, "api_key", "test")
    monkeypatch.setattr(client, "token_cost", lambda payload: 1)
    monkeypatch.setattr(client, "reserve", reserve)
    monkeypatch.setattr(client._client, "post", _fallback_post(seen, fail_free=False))
    assert generate_embeddings(["文本"])["dense"] == [[1.0]]
    assert seen == [f"Pro/{embedding_config.model_name}"]
    assert tiers == ["free", "pro"]


def test_explicit_pro_uses_pro_quota_sync_and_async(monkeypatch):
    tiers = []
    monkeypatch.setattr(client, "reserve", lambda tokens, tier: tiers.append(tier) or 0)
    monkeypatch.setattr(client, "_request_rows", lambda endpoint, payload: [])
    payload = {"model": "Pro/BAAI/bge-m3", "input": ["文本"]}
    client.request_rows("embeddings", payload)
    asyncio.run(client.arequest_rows("embeddings", payload))
    assert tiers == ["pro", "pro"]


@pytest.mark.parametrize("use_async", [False, True])
def test_pro_requires_opt_in(monkeypatch, use_async):
    seen = []
    monkeypatch.setattr(embedding_config, "api_key", "test")
    monkeypatch.setattr(client._client, "post", _fallback_post(seen))
    payload = {"model": "BAAI/bge-m3", "input": ["文本"]}
    with pytest.raises(httpx.HTTPStatusError):
        if use_async:
            asyncio.run(client.arequest_rows("embeddings", payload))
        else:
            client.request_rows("embeddings", payload)
    assert seen == [payload["model"]] * 4


def test_bad_input_never_switches_to_pro(monkeypatch):
    monkeypatch.setattr(embedding_config, "pro_fallback", True)
    response = httpx.Response(400, request=httpx.Request("POST", "https://example.org"))
    with pytest.raises(httpx.HTTPStatusError) as exc:
        response.raise_for_status()
    assert client._pro_payload({"model": "BAAI/bge-m3"}, exc.value) is None
