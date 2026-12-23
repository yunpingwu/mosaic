"""全量注册、按请求绑定。所有会话共享图，激活信息只从本轮状态推导。"""

from collections.abc import Awaitable, Callable
from typing import Any

from langchain.agents.middleware import AgentMiddleware, ModelRequest, ModelResponse
from langchain_core.messages import ToolMessage
from langgraph.prebuilt.tool_node import ToolCallRequest
from langgraph.types import Command

from app.engine.assistant.state import AssistantState
from app.engine.assistant.tools.policy import ToolPolicy
from app.engine.assistant.tools.registry import TOOL_REGISTRY


class ToolSelectionMiddleware(AgentMiddleware[AssistantState]):
    state_schema = AssistantState

    def __init__(self, policy: ToolPolicy):
        self.policy = policy

    def eligible(self, request: ToolCallRequest) -> bool:
        """HITL 的 when 谓词。被拒绝的调用直接由执行钩子返回错误，不展示无效审批。"""
        return request.tool_call["name"] not in self.policy.denials(request.state)

    async def awrap_model_call(self, request: ModelRequest, handler: Callable[[ModelRequest], Awaitable[ModelResponse]]) -> ModelResponse:
        denied = self.policy.denials(request.state)
        tools = []
        for tool in request.tools:
            name = tool.get("function", tool).get("name") if isinstance(tool, dict) else tool.name
            if name in TOOL_REGISTRY and name not in denied:
                tools.append(tool)

        return await handler(request.override(tools=tools))

    async def awrap_tool_call(
        self, request: ToolCallRequest, handler: Callable[[ToolCallRequest], Awaitable[ToolMessage | Command[Any]]]
    ) -> ToolMessage | Command[Any]:
        name = request.tool_call["name"]
        reason = self.policy.denials(request.state).get(name)
        if reason:
            return ToolMessage(
                name=name,
                tool_call_id=request.tool_call["id"],
                status="error",
                content=reason,
            )
        return await handler(request)
