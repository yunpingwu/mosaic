"""全量注册、按请求绑定。所有会话共享图，激活信息只从本轮状态推导。"""

import asyncio
import json
from collections import Counter
from collections.abc import Awaitable, Callable
from pathlib import Path
from typing import Any

from langchain.agents.middleware import AgentMiddleware, ModelRequest, ModelResponse
from langchain_core.messages import AIMessage, SystemMessage, ToolMessage
from langgraph.prebuilt.tool_node import ToolCallRequest
from langgraph.types import Command

from app.engine.assistant.state import AssistantState
from app.engine.assistant.tools.human_review import file_write_needs_review, requires_review, review_versions, write_target
from app.engine.assistant.tools.policy import ToolPolicy
from app.engine.assistant.tools.registry import TOOL_REGISTRY
from app.engine.assistant.turns.messages import current_turn_messages, turn_receipts
from app.engine.assistant.workspace.changes import approved_target, digest, latest_appends
from app.engine.assistant.workspace.paths import resolve, task_root, text_target
from app.engine.config import agent_config
from app.engine.core.tool_outcome import rejected
from app.engine.trace import get_metrics

MAX_IDENTICAL_CALLS = 3


def _signature(call: dict) -> tuple[str, str]:
    return call["name"], json.dumps(call["args"], sort_keys=True, ensure_ascii=False, default=str)


def _search_key(call: dict, state: AssistantState) -> tuple | None:
    """只合并等价检索。不同章节、单库和跨库的候选预算不同，不能互相代替。"""
    args = call["args"]
    if call["name"] == "web_search":
        return ("web", str(args.get("query") or "").strip())
    if call["name"] != "knowledge_search":
        return None
    scope = args.get("kb_id") or state.get("default_kb_id")
    catalog = state.get("kb_catalog") or []
    if not scope and len(catalog) == 1:
        scope = catalog[0]["kb_id"]
    query = args.get("query") or state.get("requirement") or ""
    return ("kb", str(scope), str(query).strip(), str(args.get("chapter") or "").strip())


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
            path = resolve(task_root(state.get("workspace"), state.get("task_id")), target.as_posix())
            if digest(path) == previous[1]:
                return "相同内容已成功追加且文件未变化，本次未重复写入。"
        except (ValueError, OSError):
            pass  # 无法确认重复时仍走审批和文件工具校验
    return None


def _batch_denials(state: AssistantState, calls: list[dict], denied: dict[str, str]) -> dict[str, str]:
    """每批只配对一次历史回执，审批和执行共享按调用 ID 固定的结果。"""
    pairs = list(turn_receipts(state.get("messages") or []))
    names = {call["name"] for call in calls}
    refused = _refused_targets(state, pairs)
    outputs = {write_target(call, state) for call in calls} if "run_python" in names else set()
    latest = latest_appends(pairs) if "append_file" in names else {}
    counts = Counter(
        _signature(call) for call, msg in pairs if call["name"] in names and msg.artifact != {"type": "blocked"}
    )
    # 仅复用近期仍在请求视图中的检索，旧结果可能被长上下文清理。
    searches = {_search_key(c, state) for c, msg in pairs[-3:] if msg.status == "success"}
    seen = set()
    blocked = {}
    for call in calls:
        name, key = call["name"], call["id"]
        target = write_target(call, state)
        reason = denied.get(name) or refused.get(target)
        if not reason and target and not text_target(target.as_posix()):
            reason = "文本工具不能写此文件格式。请通过 run_python 制作独立副本。"
        if not reason and name == "run_python":
            inputs = call["args"].get("inputs") or []
            if isinstance(inputs, list) and any(isinstance(s, str) and Path(s) in outputs for s in inputs):
                reason = "脚本依赖同批写入的文件，请等待写入成功后再单独申请执行。"
        search = _search_key(call, state)
        if not reason and search:
            if search in searches:
                reason = "本轮已有相同检索，请复用对应结果。仅在缺少证据时更换查询或范围。"
            searches.add(search)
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
            # 同批可逐项拒绝，执行时补看审批产生的新回执。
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
        messages = request.messages
        remaining = agent_config.model_calls - request.state.get("run_model_call_count", 0)
        counts = request.state.get("run_tool_call_count", {})
        exhausted = [name for name, spec in TOOL_REGISTRY.items() if spec.run_limit and counts.get(name, 0) >= spec.run_limit]
        if remaining <= 1:
            denied.update(dict.fromkeys(TOOL_REGISTRY, "本轮最后一次模型调用仅用于收尾。"))
            messages = [*messages, SystemMessage("这是本轮最后一次调用。根据现有回执作答，区分已完成、未完成和无法确认的部分，不再调用工具。")]
        elif exhausted:
            denied.update(dict.fromkeys(exhausted, "该工具本轮次数已用完。"))
            messages = [*messages, SystemMessage(f"本轮已达调用上限：{'、'.join(exhausted)}。可继续完成其他步骤，说明缺失项。")]

        tools = []
        for tool in request.tools:
            name = tool.get("function", tool).get("name") if isinstance(tool, dict) else tool.name
            if name in TOOL_REGISTRY and name not in denied:
                tools.append(tool)

        response = await handler(request.override(tools=tools, messages=messages))
        # 在审批前固定本批防重判断。审批等待期间文件变化也不能把免审的调用变成可执行调用。
        if isinstance(response, ModelResponse):
            for message in response.result:
                if isinstance(message, AIMessage) and message.tool_calls:
                    blocked = _batch_denials(request.state, message.tool_calls, denied)
                    versions = await asyncio.to_thread(review_versions, request.state, message.tool_calls, blocked)
                    message.response_metadata.update(batch_denials=blocked, review_versions=versions)
        return response

    async def awrap_tool_call(
        self, request: ToolCallRequest, handler: Callable[[ToolCallRequest], Awaitable[ToolMessage | Command[Any]]]
    ) -> ToolMessage | Command[Any]:
        name = request.tool_call["name"]
        # 审批期间可用资源可能减少，执行前仍检查实时能力。
        reason = self._blocked(request) or self._denials(request.state).get(name)
        call = request.tool_call
        expected = None
        if not reason and requires_review(call) and (target := write_target(call, request.state)):
            ai = next(m for m in reversed(request.state["messages"]) if isinstance(m, AIMessage))
            snapshot = ai.response_metadata.get("review_versions", {}).get(call["id"])
            if not snapshot or snapshot[0] != target.as_posix():
                reason = "审批未绑定当前文件版本，未写入。请重新发起审批。"
            else:
                root = task_root(request.state.get("workspace"), request.state.get("task_id"))
                expected = (root / target, snapshot[1])
        if reason:
            return ToolMessage(
                name=name,
                tool_call_id=request.tool_call["id"],
                status="error",
                content=reason,
                artifact={"type": "blocked"},
            )
        token = approved_target.set(expected)
        try:
            return await handler(request)
        finally:
            approved_target.reset(token)
