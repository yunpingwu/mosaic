"""运行时记忆：轮首加载、语义/关键词降级、按需召回与显式写入。

语义检索用 InMemoryStore + 假 embedding 钉住 query 通道；无索引路径同时覆盖
关键词降级，避免把 InMemoryStore 静默忽略 query 误判成语义命中。
"""

from __future__ import annotations

import asyncio

import pytest
from langchain_core.embeddings import Embeddings
from langgraph.store.memory import InMemoryStore

from app.engine.assistant.memory import MemoryRuntime, MemoryValidationError
from app.engine.config import memory_config


class _FakeEmbeddings(Embeddings):
    """二维假向量：猫/狗分到两簇，足够验证 query 是否真的走了向量检索。"""

    def embed_documents(self, texts: list[str]) -> list[list[float]]:
        return [[1.0, 0.0] if "猫" in text else [0.0, 1.0] for text in texts]

    def embed_query(self, text: str) -> list[float]:
        return [1.0, 0.0] if "猫" in text else [0.0, 1.0]


def _runtime(semantic: bool = False) -> tuple[MemoryRuntime, InMemoryStore]:
    store = InMemoryStore(index={"dims": 2, "embed": _FakeEmbeddings()}) if semantic else InMemoryStore()
    return MemoryRuntime(store), store


def test_load_context_prefers_stable_and_relevant_and_hides_archived() -> None:
    runtime, store = _runtime()
    asyncio.run(runtime.save(7, "喜欢先看例子", "preference", importance=5))
    asyncio.run(runtime.save(7, "准备考研", "goal", importance=4))
    asyncio.run(runtime.save(7, "指针保存地址", "fact"))
    archived = asyncio.run(runtime.save(7, "已归档的偏好", "preference"))
    asyncio.run(store.aput(("7", "memories"), archived["memory_id"], {**archived, "status": "archived"}))

    context = asyncio.run(runtime.load_context(7, query="指针"))

    assert "[preference] 喜欢先看例子" in context["profile"]
    assert "[goal] 准备考研" in context["profile"]
    assert "[fact] 指针保存地址" in context["profile"]
    assert "已归档" not in context["profile"], "archived 不应进入模型上下文"
    assert all(item["status"] == "active" for item in context["items"])


def test_load_context_is_bounded() -> None:
    runtime, _store = _runtime()
    for index in range(30):
        asyncio.run(runtime.save(7, f"偏好{index}" + "x" * 200, "preference"))

    context = asyncio.run(runtime.load_context(7, query="偏好"))

    assert len(context["profile"]) <= 2000
    assert len(context["items"]) < 30


def test_temporary_session_gets_empty_context() -> None:
    runtime, _store = _runtime()
    asyncio.run(runtime.save(7, "准备考研", "goal"))

    context = asyncio.run(runtime.context_or_empty(7, query="考研", enabled=False))

    assert context["profile"] == "" and context["items"] == []


def test_semantic_search_uses_store_index_when_available(monkeypatch) -> None:
    runtime, _store = _runtime(semantic=True)
    asyncio.run(runtime.save(7, "我喜欢猫", "fact"))
    asyncio.run(runtime.save(7, "我喜欢狗", "fact"))
    # 假向量下两个 fact 都会命中；把相关条数压到 1，验证排序来自语义分数
    monkeypatch.setattr(memory_config, "relevant_limit", 1)

    context = asyncio.run(runtime.load_context(7, query="猫"))

    assert "我喜欢猫" in context["profile"]
    assert "我喜欢狗" not in context["profile"]


def test_save_dedupes_same_content_and_bumps_version() -> None:
    runtime, store = _runtime()
    first = asyncio.run(runtime.save(7, "准备考研", "goal"))
    second = asyncio.run(runtime.save(7, "准备考研", "goal", importance=5, project_id="proj_a"))

    assert first["memory_id"] == second["memory_id"]
    assert second["version"] == first["version"] + 1
    assert second["importance"] == 5
    assert second["project_id"] == "proj_a"
    records = asyncio.run(store.asearch(("7", "memories"), limit=10))
    assert len(records) == 1


def test_save_rejects_invalid_content_and_kind() -> None:
    runtime, _store = _runtime()
    with pytest.raises(MemoryValidationError):
        asyncio.run(runtime.save(7, "", "fact"))
    with pytest.raises(MemoryValidationError):
        asyncio.run(runtime.save(7, "x" * 2000, "fact"))
    with pytest.raises(MemoryValidationError):
        asyncio.run(runtime.save(7, "内容", "unknown"))


def test_recall_filters_active_and_kind() -> None:
    runtime, store = _runtime()
    asyncio.run(runtime.save(7, "准备考研", "goal"))
    asyncio.run(runtime.save(7, "喜欢先看例子", "preference"))
    archived = asyncio.run(runtime.save(7, "已归档目标", "goal"))
    asyncio.run(store.aput(("7", "memories"), archived["memory_id"], {**archived, "status": "archived"}))

    out = asyncio.run(runtime.recall(7, "考研", limit=8))

    assert [record["content"] for record in out] == ["准备考研"]
    goals = asyncio.run(runtime.recall(7, kind="goal"))
    assert [record["content"] for record in goals] == ["准备考研"]


def test_context_or_empty_degrades_when_store_missing() -> None:
    class _Broken:
        async def asearch(self, *_args, **_kwargs):
            raise RuntimeError("store down")

    runtime = MemoryRuntime(_Broken())  # type: ignore[arg-type]
    assert asyncio.run(runtime.context_or_empty(7)) == {"profile": "", "items": []}
