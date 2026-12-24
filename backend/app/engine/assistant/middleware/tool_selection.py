"""全量注册、按请求绑定。所有会话共享图，激活信息只从本轮状态推导。"""

import json
from collections import Counter
from collections.abc import Awaitable, Callable
from pathlib import Path
from typing import Any

from langchain.agents.middleware import AgentMiddleware, ModelRequest, ModelResponse
from langchain_core.messages import AIMessage, ToolMessage
from langgraph.prebuilt.tool_node import ToolCallRequest
from langgraph.types import Command

from app.engine.assistant.middleware.human_review import file_write_needs_review
from app.engine.assistant.state import AssistantState
from app.engine.assistant.tools import files
from app.engine.assistant.tools.policy import ToolPolicy, write_target
from app.engine.assistant.tools.receipts import latest_appends, rejected, turn_receipts
from app.engine.assistant.tools.registry import TOOL_REGISTRY
from app.engine.assistant.turn_artifacts import current_turn_messages
from app.engine.trace import get_metrics

MAX_IDENTICAL_CALLS = 3


def _signature(call: dict) -> tuple[str, str]:
    return call["name"], json.dumps(call["args"], sort_keys=True, ensure_ascii=False, default=str)


def _refused_targets(state: AssistantState, pairs) -> dict[Path, str]:
    return {
        path: f"用户已拒绝修改 {path}，本轮不要再次申请写入或换工具重试。"
        for call, msg in pairs
        if rejected(msg) and (path := write_target(call, state))
    }


def _duplicate_append(state: AssistantState, target: Path, content: str, seen: set, latest: dict) -> str | None:
    if (target, content) in seen:
        return "同批已有相同追加请求，跳过重复调用，请核对首次调用结果。"
    seen.add((target, content))
    previous = latest.get(target.as_posix())
    if previous and previous[0] == content:
        try:
            path = files._resolve(state.get("workspace"), state.get("task_id"), target.as_posix())
            if files.digest(path) == previous[1]:
                return "相同内容已成功追加且文件未变化，本次未重复写入。"
        except (ValueError, OSError):
            pass  # 无法确认重复时仍走审批和文件工具校验
    return None


def _batch_denials(state: AssistantState, calls: list[dict], denied: dict[str, str]) -> dict[str, str]:
    """每批只配对一次历史回执，审批和执行共享按调用 ID 固定的结果。"""
    pairs = list(turn_receipts(state.get("messages") or []))
    names = {call["name"] for call in calls}
    refused = _refused_targets(state, pairs)
    latest = latest_appends(pairs) if "append_file" in names else {}
    counts = Counter(
        _signature(call) for call, msg in pairs if call["name"] in names and msg.artifact != {"type": "blocked"}
    )
    seen = set()
    blocked = {}
    for call in calls:
        name, key = call["name"], call["id"]
        target = write_target(call, state)
        reason = denied.get(name) or refused.get(target)
        if not reason and name == "append_file" and target and isinstance(content := call["args"].get("content"), str):
            reason = _duplicate_append(state, target, content, seen, latest)
        if reason:
            blocked[key] = reason
            continue
        signature = _signature(call)
        counts[signature] += 1
        if counts[signature] > MAX_IDENTICAL_CALLS:
            blocked[key] = f"相同工具调用已重复 {MAX_IDENTICAL_CALLS} 次：{name}；请换用其他方法或基于已有结果收尾。"
            if metrics := get_metrics():
                metrics.context["loop_blocked"] = metrics.context.get("loop_blocked", 0) + 1
    return blocked


class ToolSelectionMiddleware(AgentMiddleware[AssistantState]):
    state_schema = AssistantState

    def __init__(self, policy: ToolPolicy):
        self.policy = policy

    def _denials(self, state: AssistantState) -> dict[str, str]:
        denied = self.policy.denials(state)
        for msg in current_turn_messages(state.get("messages") or []):
            if isinstance(msg, ToolMessage) and msg.name == "run_python" and rejected(msg):
                denied[msg.name] = "用户已拒绝 run_python，本轮停止该操作。"
        return denied

    def _blocked(self, request: ToolCallRequest) -> str | None:
        messages = request.state.get("messages") or []
        call = request.tool_call
        index = next((i for i in reversed(range(len(messages))) if isinstance(messages[i], AIMessage)), None)
        meta = messages[index].response_metadata if index is not None else {}
        if "batch_denials" in meta:
            reason = meta["batch_denials"].get(call["id"])
            if reason or index == len(messages) - 1:
                return reason
            # CLI 可在同批只拒绝部分调用，执行时补看审批产生的新回执。
            messages = messages[index:]
        else:
            # 兼容升级前已挂起的审批，保留原防重结论。
            previous = meta.get("blocked_calls", meta.get("duplicate_appends", {}))
            if reason := previous.get(call.get("id")) or self._denials(request.state).get(call["name"]):
                return reason
        return _refused_targets(request.state, turn_receipts(messages)).get(write_target(call, request.state))

    def needs_review(self, request: ToolCallRequest) -> bool:
        return not self._blocked(request) and file_write_needs_review(request)

    async def awrap_model_call(self, request: ModelRequest, handler: Callable[[ModelRequest], Awaitable[ModelResponse]]) -> ModelResponse:
        denied = self._denials(request.state)
        tools = []
        for tool in request.tools:
            name = tool.get("function", tool).get("name") if isinstance(tool, dict) else tool.name
            if name in TOOL_REGISTRY and name not in denied:
                tools.append(tool)

        response = await handler(request.override(tools=tools))
        # 在审批前固定本批防重判断。审批等待期间文件变化也不能把免审的调用变成可执行调用。
        if isinstance(response, ModelResponse):
            for message in response.result:
                if isinstance(message, AIMessage) and message.tool_calls:
                    message.response_metadata["batch_denials"] = _batch_denials(request.state, message.tool_calls, denied)
        return response

    async def awrap_tool_call(
        self, request: ToolCallRequest, handler: Callable[[ToolCallRequest], Awaitable[ToolMessage | Command[Any]]]
    ) -> ToolMessage | Command[Any]:
        name = request.tool_call["name"]
        # 审批期间可用资源可能减少，执行前仍检查实时能力。
        reason = self._blocked(request) or self._denials(request.state).get(name)
        if reason:
            return ToolMessage(
                name=name,
                tool_call_id=request.tool_call["id"],
                status="error",
                content=reason,
                artifact={"type": "blocked"},
            )
        return await handler(request)
