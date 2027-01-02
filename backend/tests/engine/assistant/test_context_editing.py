"""轮内 ContextEditing：超阈值时只清旧工具结果，保留最近 N 条，不改 state。"""

import asyncio
import dataclasses

from langchain.agents.middleware.types import ModelRequest
from langchain_core.messages import HumanMessage, SystemMessage, ToolMessage

from app.engine.assistant.middleware.context import ContextBuilderMiddleware


def _request(messages: list, state: dict | None = None) -> ModelRequest:
    kwargs = {field.name: None for field in dataclasses.fields(ModelRequest)}
    kwargs.update(messages=messages, state=state or {}, system_message=SystemMessage(content="壳"))
    return ModelRequest(**kwargs)


def _tool(index: int, chars: int = 700) -> ToolMessage:
    return ToolMessage(id=f"t{index}", tool_call_id=f"c{index}", name="tool", content="x" * chars)


def test_old_tool_results_are_cleared_from_view_only() -> None:
    messages = [
        HumanMessage(id="h1", content="问题一"),
        _tool(1),
        _tool(2),
        _tool(3),
        _tool(4),
        HumanMessage(id="h2", content="问题二"),
    ]
    middleware = ContextBuilderMiddleware(trigger_tokens=1, keep_recent_tools=3)
    seen: dict = {}

    async def handler(request: ModelRequest):
        seen["messages"] = list(request.messages)
        return "ok"

    result = asyncio.run(middleware.awrap_model_call(_request(messages), handler))

    assert result == "ok"
    assert seen["messages"][1].content.startswith("（较早工具结果已清理")
    assert all(message.content == "x" * 700 for message in seen["messages"][2:5])
    assert messages[1].content == "x" * 700, "state 原消息不得被修改"


def test_under_trigger_leaves_view_unchanged() -> None:
    messages = [HumanMessage(id="h1", content="问题"), _tool(1)]
    middleware = ContextBuilderMiddleware(trigger_tokens=100_000)
    seen: dict = {}

    async def handler(request: ModelRequest):
        seen["messages"] = list(request.messages)
        return "ok"

    asyncio.run(middleware.awrap_model_call(_request(messages), handler))
    assert seen["messages"] == messages


def test_small_tool_results_are_not_cleared() -> None:
    messages = [HumanMessage(id="h1", content="问题"), _tool(1, chars=10), _tool(2, chars=20)]
    middleware = ContextBuilderMiddleware(trigger_tokens=1, keep_recent_tools=0)
    seen: dict = {}

    async def handler(request: ModelRequest):
        seen["messages"] = list(request.messages)
        return "ok"

    asyncio.run(middleware.awrap_model_call(_request(messages), handler))
    assert seen["messages"][1].content == "x" * 10
    assert seen["messages"][2].content == "x" * 20


def test_active_skill_survives_context_pressure() -> None:
    skill = _tool(1).model_copy(update={"name": "load_skill"})
    messages = [HumanMessage(content="写报告"), skill, *(_tool(i) for i in range(2, 6))]
    middleware = ContextBuilderMiddleware(trigger_tokens=1, keep_recent_tools=3)

    async def handler(request: ModelRequest):
        return request.messages

    view = asyncio.run(middleware.awrap_model_call(_request(messages), handler))
    assert view[1] == skill
    assert view[2].content.startswith("（较早工具结果已清理")


def test_cumulative_budget_keeps_evidence_and_recent_results(monkeypatch):
    from app.engine.config import agent_config

    monkeypatch.setattr(agent_config, "turn_tool_chars", 3000)
    middleware = ContextBuilderMiddleware(trigger_tokens=999999, keep_recent_tools=2)
    pending = _tool(1).model_copy(update={"artifact": {"type": "python_pending"}})
    verification = _tool(2).model_copy(update={"artifact": {"verification": {"issues": ["异常"]}}})
    messages = [HumanMessage("任务"), pending, verification, *(_tool(i) for i in range(3, 7))]

    async def handler(request):
        return request.messages

    view = asyncio.run(middleware.awrap_model_call(_request(messages), handler))
    assert view[1:3] == [pending, verification] and view[-2:] == messages[-2:]
    assert all("较早工具结果已清理" in item.text for item in view[3:5])
