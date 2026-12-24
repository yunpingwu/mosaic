"""全量注册、按请求绑定。所有会话共享图，激活信息只从本轮状态推导。"""

from collections.abc import Awaitable, Callable
from typing import Any

from langchain.agents.middleware import AgentMiddleware, ModelRequest, ModelResponse
from langchain_core.messages import AIMessage, ToolMessage
from langgraph.prebuilt.tool_node import ToolCallRequest
from langgraph.types import Command

from app.engine.assistant.state import AssistantState
from app.engine.assistant.tools import files
from app.engine.assistant.tools.policy import ToolPolicy, write_target
from app.engine.assistant.tools.registry import TOOL_REGISTRY


def _duplicate_appends(state: AssistantState, calls: list[dict]) -> dict[str, str]:
    seen = set()
    blocked = {}
    for call in calls:
        if call["name"] != "append_file":
            continue
        path = write_target(call, state)
        content = call["args"].get("content")
        if not path or not isinstance(content, str):
            continue
        if (path, content) in seen:
            blocked[call["id"]] = "同批已有相同追加请求，跳过重复调用，请核对首次调用结果。"
            continue
        seen.add((path, content))
        previous = files.last_append_digest(state.get("messages") or [], path.as_posix(), content)
        if previous:
            try:
                target = files._resolve(state.get("workspace"), state.get("task_id"), path.as_posix())
                if files.digest(target) == previous:
                    blocked[call["id"]] = "相同内容已成功追加且文件未变化，本次未重复写入。"
            except (ValueError, OSError):
                continue  # 仍走正常审批和文件工具校验
    return blocked


class ToolSelectionMiddleware(AgentMiddleware[AssistantState]):
    state_schema = AssistantState

    def __init__(self, policy: ToolPolicy):
        self.policy = policy

    def eligible(self, request: ToolCallRequest) -> bool:
        """HITL 的 when 谓词。被拒绝的调用直接由执行钩子返回错误，不展示无效审批。"""
        return self.policy.denial_reason(request.state, request.tool_call) is None

    async def awrap_model_call(self, request: ModelRequest, handler: Callable[[ModelRequest], Awaitable[ModelResponse]]) -> ModelResponse:
        denied = self.policy.denials(request.state)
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
                    blocked = _duplicate_appends(request.state, message.tool_calls)
                    if blocked:
                        message.response_metadata["duplicate_appends"] = blocked
        return response

    async def awrap_tool_call(
        self, request: ToolCallRequest, handler: Callable[[ToolCallRequest], Awaitable[ToolMessage | Command[Any]]]
    ) -> ToolMessage | Command[Any]:
        name = request.tool_call["name"]
        reason = self.policy.denial_reason(request.state, request.tool_call)
        if reason:
            return ToolMessage(
                name=name,
                tool_call_id=request.tool_call["id"],
                status="error",
                content=reason,
            )
        return await handler(request)
