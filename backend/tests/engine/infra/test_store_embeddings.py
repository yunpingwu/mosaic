"""BGE-M3 → Store Embeddings 适配器：同步/异步都要走 dense 通道。"""

from __future__ import annotations

import asyncio

from app.engine.infra import store_embeddings


def test_bge_embeddings_use_dense_channel(monkeypatch) -> None:
    calls: list[list[str]] = []

    def fake_sync(texts: list[str]) -> dict:
        calls.append(texts)
        return {"dense": [[0.1, 0.2] for _ in texts], "sparse": []}

    async def fake_async(texts: list[str]) -> dict:
        calls.append(texts)
        return {"dense": [[0.3, 0.4] for _ in texts], "sparse": []}

    monkeypatch.setattr(store_embeddings, "generate_embeddings", fake_sync)
    monkeypatch.setattr(store_embeddings, "agenerate_embeddings", fake_async)
    embeddings = store_embeddings.BgeM3Embeddings()

    assert embeddings.embed_query("q") == [0.1, 0.2]
    assert embeddings.embed_documents(["a", "b"]) == [[0.1, 0.2], [0.1, 0.2]]
    assert asyncio.run(embeddings.aembed_query("q")) == [0.3, 0.4]
    assert asyncio.run(embeddings.aembed_documents(["a"])) == [[0.3, 0.4]]
    assert calls == [["q"], ["a", "b"], ["q"], ["a"]]
