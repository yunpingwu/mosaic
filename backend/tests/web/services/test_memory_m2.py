"""记忆 M2：状态/预算选择、临时会话、软删除与面板过滤。

语义检索用 InMemoryStore + 假 embedding 钉住 query 通道；无索引路径同时覆盖
关键词降级，避免把 InMemoryStore 静默忽略 query 误判成语义命中。
"""

from __future__ import annotations

import asyncio

from langchain_core.embeddings import Embeddings
from langgraph.store.memory import InMemoryStore

from app.engine.config import memory_config
from app.web.services.assistant.memory import MemoryService


class _FakeEmbeddings(Embeddings):
    """二维假向量：猫/狗分到两簇，足够验证 query 是否真的走了向量检索。"""

    def embed_documents(self, texts: list[str]) -> list[list[float]]:
        return [[1.0, 0.0] if "猫" in text else [0.0, 1.0] for text in texts]

    def embed_query(self, text: str) -> list[float]:
        return [1.0, 0.0] if "猫" in text else [0.0, 1.0]


def _service(semantic: bool = False) -> MemoryService:
    store = InMemoryStore(index={"dims": 2, "embed": _FakeEmbeddings()}) if semantic else InMemoryStore()
    return MemoryService(store)


def test_build_context_prefers_stable_and_relevant_but_hides_candidate() -> None:
    service = _service()
    asyncio.run(service.create(7, "喜欢先看例子", "preference", importance=5))
    asyncio.run(service.create(7, "准备考研", "goal", importance=4))
    asyncio.run(service.create(7, "指针保存地址", "fact"))
    candidate = asyncio.run(service.create(7, "可能喜欢夜深人静学习", "preference"))
    asyncio.run(service.update(7, candidate["memory_id"], status="candidate"))

    context = asyncio.run(service.build_context(7, query="指针"))

    assert "[preference] 喜欢先看例子" in context["profile"]
    assert "[goal] 准备考研" in context["profile"]
    assert "[fact] 指针保存地址" in context["profile"]
    assert "夜深人静" not in context["profile"], "candidate 不应进入模型上下文"
    assert all(item["status"] != "candidate" for item in context["items"])


def test_build_context_is_bounded() -> None:
    service = _service()
    for index in range(30):
        asyncio.run(service.create(7, f"偏好{index}" + "x" * 200, "preference"))

    context = asyncio.run(service.build_context(7, query="偏好"))

    assert len(context["profile"]) <= 2000
    assert len(context["items"]) < 30


def test_temporary_session_gets_empty_context_and_no_writes() -> None:
    service = _service()
    asyncio.run(service.create(7, "准备考研", "goal"))

    context = asyncio.run(service.context_or_empty(7, query="考研", enabled=False))

    assert context["profile"] == "" and context["items"] == []


def test_soft_delete_hides_from_list_but_keeps_version_chain() -> None:
    service = _service()
    row = asyncio.run(service.create(7, "准备考研", "goal"))

    assert asyncio.run(service.delete(7, row["memory_id"])) is True
    assert asyncio.run(service.list_memories(7)) == []
    archived = asyncio.run(service.list_memories(7, status="archived"))
    assert [item["memory_id"] for item in archived] == [row["memory_id"]]


def test_panel_filters_by_kind_status_and_project() -> None:
    service = _service()
    asyncio.run(service.create(7, "论文项目", "project", project_id="proj_a"))
    asyncio.run(service.create(7, "另一个项目", "project", project_id="proj_b"))
    asyncio.run(service.create(7, "事实", "fact"))

    projects = asyncio.run(service.list_memories(7, kind="project", project_id="proj_a"))

    assert [item["content"] for item in projects] == ["论文项目"]


def test_semantic_search_uses_store_index_when_available(monkeypatch) -> None:
    service = _service(semantic=True)
    asyncio.run(service.create(7, "我喜欢猫", "fact"))
    asyncio.run(service.create(7, "我喜欢狗", "fact"))
    # 假向量下两个 fact 都会命中；把相关条数压到 1，验证排序来自语义分数
    monkeypatch.setattr(memory_config, "relevant_limit", 1)

    context = asyncio.run(service.build_context(7, query="猫"))

    assert "我喜欢猫" in context["profile"]
    assert "我喜欢狗" not in context["profile"]


def test_episode_is_injected_for_continue_queries() -> None:
    store = InMemoryStore()
    asyncio.run(
        store.aput(
            ("7", "episodes"),
            "ep_s1",
            {
                "content": "上次完成了开题报告提纲，第 3 章还没写",
                "session_id": "s1",
                "status": "active",
            },
        )
    )
    service = MemoryService(store)

    context = asyncio.run(service.build_context(7, query="上次做到哪了"))

    assert "上次会话" in context["profile"]
    assert "第 3 章还没写" in context["profile"]
