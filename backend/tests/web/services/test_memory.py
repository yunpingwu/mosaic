"""记忆面板业务：筛选、编辑、软删除、手动新增与轮首上下文入口。"""

from __future__ import annotations

import asyncio

import pytest
from langgraph.store.memory import InMemoryStore

from app.web.services.assistant.memory import MemoryService, MemoryValidationError


def _service() -> MemoryService:
    return MemoryService(InMemoryStore())


def test_panel_filters_by_kind_status_and_project() -> None:
    service = _service()
    asyncio.run(service.create(7, "论文项目", "project", project_id="proj_a"))
    asyncio.run(service.create(7, "另一个项目", "project", project_id="proj_b"))
    asyncio.run(service.create(7, "事实", "fact"))

    projects = asyncio.run(service.list_memories(7, kind="project", project_id="proj_a"))

    assert [item["content"] for item in projects] == ["论文项目"]


def test_soft_delete_hides_from_list_but_keeps_version_chain() -> None:
    service = _service()
    row = asyncio.run(service.create(7, "准备考研", "goal"))

    assert asyncio.run(service.delete(7, row["memory_id"])) is True
    assert asyncio.run(service.list_memories(7)) == []
    archived = asyncio.run(service.list_memories(7, status="archived"))
    assert [item["memory_id"] for item in archived] == [row["memory_id"]]
    assert archived[0]["version"] == row["version"] + 1


def test_create_dedupes_and_preserves_panel_fields() -> None:
    service = _service()
    first = asyncio.run(service.create(7, "论文项目", "project", project_id="proj_a"))
    second = asyncio.run(service.create(7, "论文项目", "project", tags=["论文"]))

    assert first["memory_id"] == second["memory_id"]
    assert second["version"] == first["version"] + 1
    assert second["project_id"] == "proj_a", "未传 project_id 时保留原值"
    assert second["tags"] == ["论文"]
    assert len(asyncio.run(service.list_memories(7))) == 1


def test_create_rejects_invalid_content_and_kind() -> None:
    service = _service()
    with pytest.raises(MemoryValidationError):
        asyncio.run(service.create(7, "", "fact"))
    with pytest.raises(MemoryValidationError):
        asyncio.run(service.create(7, "x" * 2000, "fact"))
    with pytest.raises(MemoryValidationError):
        asyncio.run(service.create(7, "内容", "unknown"))


def test_update_edits_content_and_rejects_invalid_status() -> None:
    service = _service()
    row = asyncio.run(service.create(7, "旧内容", "fact"))

    updated = asyncio.run(service.update(7, row["memory_id"], content="新内容", importance=5))
    assert updated is not None
    assert updated["content"] == "新内容" and updated["importance"] == 5
    assert updated["version"] == row["version"] + 1
    assert asyncio.run(service.update(7, "missing", content="x")) is None
    with pytest.raises(MemoryValidationError):
        asyncio.run(service.update(7, row["memory_id"], status="candidate"))


def test_context_or_empty_delegates_runtime_loading() -> None:
    service = _service()
    asyncio.run(service.create(7, "喜欢先看例子", "preference"))

    context = asyncio.run(service.context_or_empty(7, query="例子"))

    assert "喜欢先看例子" in context["profile"]
