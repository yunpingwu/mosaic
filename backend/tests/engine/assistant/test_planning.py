"""计划工具与重述中间件：计划写入 state、按版本/步数追加尾部重述。"""

import asyncio

from langchain_core.messages import AIMessage, HumanMessage, SystemMessage
from langgraph.types import Command

from app.engine.assistant.middleware.planning import RECITE_EVERY_STEPS, PlanRecitationMiddleware
from app.engine.assistant.tools.planning import MAX_TODOS, TodoItem, write_todos
from app.engine.core.message_sources import PLAN_RECITATION_SOURCE, is_plan_recitation


def _todos() -> list[dict]:
    return [
        {"content": "收集资料", "status": "completed"},
        {"content": "写提纲", "status": "in_progress"},
        {"content": "成稿", "status": "pending"},
    ]


def _items() -> list[TodoItem]:
    return [TodoItem(**item) for item in _todos()]


def test_write_todos_updates_state_and_artifact() -> None:
    result = write_todos.func(todos=_items(), tool_call_id="c1", plan_version=2)

    assert isinstance(result, Command)
    update = result.update
    assert update["todos"] == _todos()
    assert update["plan_version"] == 3
    message = update["messages"][0]
    assert message.name == "write_todos"
    assert message.artifact["type"] == "todo"
    assert message.artifact["todos"] == _todos()
    assert message.artifact["plan_version"] == 3


def test_write_todos_rejects_too_many_items() -> None:
    too_many = [TodoItem(content=f"任务{i}", status="pending") for i in range(MAX_TODOS + 1)]

    result = write_todos.func(todos=too_many, tool_call_id="c1", plan_version=0)

    assert isinstance(result, Command)
    assert "todos" not in result.update, "超限时不得写 state"
    assert f"最多 {MAX_TODOS} 项" in result.update["messages"][0].content


def test_plan_recitation_on_version_change() -> None:
    middleware = PlanRecitationMiddleware()
    state = {
        "todos": _todos(),
        "plan_version": 1,
        "plan_recited_version": 0,
        "messages": [HumanMessage(content="开始任务")],
    }

    update = asyncio.run(middleware.abefore_model(state, None))

    assert update is not None
    assert update["plan_recited_version"] == 1
    message = update["messages"][0]
    assert isinstance(message, SystemMessage) and is_plan_recitation(message)
    assert message.additional_kwargs["lc_source"] == PLAN_RECITATION_SOURCE
    assert "进行中" in message.content and "写提纲" in message.content


def test_plan_recitation_skips_when_unchanged() -> None:
    middleware = PlanRecitationMiddleware()
    state = {
        "todos": _todos(),
        "plan_version": 1,
        "plan_recited_version": 1,
        "messages": [HumanMessage(content="开始任务")],
    }

    assert asyncio.run(middleware.abefore_model(state, None)) is None


def test_plan_recitation_after_many_steps() -> None:
    """计划没变但隔了足够多 AI 回合：再贴一次，防止目标漂移。"""
    middleware = PlanRecitationMiddleware()
    messages = [HumanMessage(content="开始任务")]
    messages += [AIMessage(content=f"第{i}步") for i in range(RECITE_EVERY_STEPS)]
    state = {
        "todos": _todos(),
        "plan_version": 1,
        "plan_recited_version": 1,
        "messages": messages,
    }

    update = asyncio.run(middleware.abefore_model(state, None))

    assert update is not None and is_plan_recitation(update["messages"][0])


def test_plan_recitation_without_todos_is_noop() -> None:
    middleware = PlanRecitationMiddleware()
    state = {
        "plan_version": 0,
        "plan_recited_version": 0,
        "messages": [HumanMessage(content="简单问题")],
    }

    assert asyncio.run(middleware.abefore_model(state, None)) is None
