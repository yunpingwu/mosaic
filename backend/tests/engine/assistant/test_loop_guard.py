"""重复工具调用护栏：相同 (工具名, 参数) 第 4 次短路，不同参数不受影响。"""

import asyncio

from langchain_core.messages import ToolMessage
from langgraph.prebuilt.tool_node import ToolCallRequest

from app.engine.assistant.middleware.loop_guard import LoopGuardMiddleware


def _request(args: dict | None = None, name: str = "knowledge_search", call_id: str = "c") -> ToolCallRequest:
    return ToolCallRequest(
        tool_call={"name": name, "args": args or {"query": "二叉树"}, "id": call_id},
        tool=None,
        state={},
        runtime=None,
    )


async def _exercise(requests: list[ToolCallRequest]) -> tuple[list, list]:
    """按顺序调同一中间件；handler 记录真正执行的调用。"""
    middleware = LoopGuardMiddleware()
    executed: list = []

    async def handler(request: ToolCallRequest) -> ToolMessage:
        executed.append(request)
        return ToolMessage(
            content="ok",
            tool_call_id=request.tool_call["id"],
            name=request.tool_call["name"],
        )

    results = [await middleware.awrap_tool_call(request, handler) for request in requests]
    return executed, results


def test_fourth_identical_call_is_blocked() -> None:
    requests = [_request(call_id=f"c{i}") for i in range(4)]

    executed, results = asyncio.run(_exercise(requests))

    assert len(executed) == 3, "前三次应正常执行"
    assert len(results) == 4
    assert results[-1].status == "error"
    assert results[-1].tool_call_id == "c3"
    assert "重复 3 次" in results[-1].content


def test_different_args_are_not_blocked() -> None:
    requests = [
        _request({"query": "指针"}, call_id="c1"),
        _request({"query": "数组"}, call_id="c2"),
        _request({"query": "链表"}, call_id="c3"),
        _request({"query": "队列"}, call_id="c4"),
    ]

    executed, results = asyncio.run(_exercise(requests))

    assert len(executed) == 4
    assert all(result.status != "error" for result in results)


def test_different_tools_are_not_blocked() -> None:
    requests = [
        _request({"query": "x"}, name="knowledge_search", call_id="c1"),
        _request({"query": "x"}, name="web_search", call_id="c2"),
        _request({"query": "x"}, name="knowledge_search", call_id="c3"),
        _request({"query": "x"}, name="web_search", call_id="c4"),
    ]

    executed, results = asyncio.run(_exercise(requests))

    assert len(executed) == 4
    assert all(result.status != "error" for result in results)
