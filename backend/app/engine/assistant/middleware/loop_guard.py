"""重复工具调用护栏：同一轮里相同 (工具名, 参数) 重复到阈值就短路。

模型卡在「再查一次」是常见空转：每次都花 token 与工具延迟，却不会得到新信息。
这里在工具执行前拦下第 4 次相同调用，回一句可自愈说明；不同参数/不同工具不受影响。
"""

from __future__ import annotations

import json
from collections.abc import Awaitable, Callable
from contextvars import ContextVar
from typing import Any

from langchain.agents.middleware import AgentMiddleware
from langchain_core.messages import ToolMessage
from langgraph.prebuilt.tool_node import ToolCallRequest
from langgraph.types import Command

from app.engine.assistant.state import AssistantState
from app.engine.trace import get_metrics

# 同一调用最多允许执行几次；第 4 次开始短路
MAX_IDENTICAL_CALLS = 3

# 每个请求任务各有一份计数；dict 在子任务间按引用共享，同一次 agent 运行能累计
_loop_state: ContextVar[dict[str, Any] | None] = ContextVar("assistant_loop_state", default=None)


def _counts_for_request() -> dict[str, int]:
    """按 request_id 隔离计数；没有观测上下文时按单次任务生命周期计。"""
    metrics = get_metrics()
    request_id = metrics.request_id if metrics is not None else ""
    state = _loop_state.get()
    if state is None or state.get("request_id") != request_id:
        state = {"request_id": request_id, "counts": {}}
        _loop_state.set(state)
    return state["counts"]


def _signature(name: str, args: dict[str, Any]) -> str:
    """稳定签名：键排序后序列化；非 JSON 类型退化为字符串，不因偶发对象漏判。"""
    return f"{name}:{json.dumps(args, ensure_ascii=False, sort_keys=True, default=str)}"


class LoopGuardMiddleware(AgentMiddleware[AssistantState]):
    """第 ``MAX_IDENTICAL_CALLS + 1`` 次相同工具调用直接回说明，不执行工具。"""

    state_schema = AssistantState

    async def awrap_tool_call(
        self,
        request: ToolCallRequest,
        handler: Callable[[ToolCallRequest], Awaitable[ToolMessage | Command[Any]]],
    ) -> ToolMessage | Command[Any]:
        name = str(request.tool_call.get("name") or "")
        signature = _signature(name, request.tool_call.get("args") or {})
        counts = _counts_for_request()
        counts[signature] = counts.get(signature, 0) + 1
        if counts[signature] <= MAX_IDENTICAL_CALLS:
            return await handler(request)

        metrics = get_metrics()
        if metrics is not None:
            metrics.context["loop_blocked"] = int(metrics.context.get("loop_blocked") or 0) + 1
        return ToolMessage(
            content=(
                f"（相同工具调用已重复 {MAX_IDENTICAL_CALLS} 次：{name}；"
                "请换问法、换工具，或基于已有结果直接收尾）"
            ),
            tool_call_id=str(request.tool_call.get("id") or ""),
            name=name,
            status="error",
        )


__all__ = ["LoopGuardMiddleware", "MAX_IDENTICAL_CALLS"]
