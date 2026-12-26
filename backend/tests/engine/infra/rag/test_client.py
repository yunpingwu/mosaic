import asyncio

import httpx
import pytest

from app.engine.config import embedding_config
from app.engine.infra.rag import agenerate_embeddings, arerank_scores, client, generate_embeddings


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
    monkeypatch.setattr(client, "reserve", lambda tokens: costs.append(tokens) or 0)
    monkeypatch.setattr(client._client, "post", post)
    result = asyncio.run(agenerate_embeddings(list(map(str, range(33)))))
    assert attempts == costs == [32, 1, 1]
    assert result["dense"] == [[i] for i in range(33)]


def test_quota_wait_is_cancellable(monkeypatch):
    async def run():
        blocked = asyncio.Event()

        def busy(tokens):
            blocked.set()
            return 60

        monkeypatch.setattr(client, "reserve", busy)
        task = asyncio.create_task(client._areserve(100))
        await asyncio.wait_for(blocked.wait(), 1)
        task.cancel()
        with pytest.raises(asyncio.CancelledError):
            await task

    asyncio.run(run())
