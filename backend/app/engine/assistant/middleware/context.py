"""在已选定工具后投影历史，超预算时再清理旧回执。"""

from __future__ import annotations

from collections.abc import Awaitable, Callable

from langchain.agents.middleware import AgentMiddleware, ModelRequest, ModelResponse

from app.engine.assistant.context.builder import ContextBuilder
from app.engine.assistant.context.tool_history import has_verification_issues
from app.engine.assistant.middleware.compaction import TRIGGER_RATIO, estimate_tokens
from app.engine.assistant.state import AssistantState
from app.engine.assistant.turns.messages import current_turn_messages
from app.engine.config import agent_config, current_context_window
from app.engine.core.tool_outcome import tool_outcome
from app.engine.trace import get_metrics

_PLACEHOLDER = "（较早工具结果已清理；如需依据请重新取用）"
# 小于这个体积的工具结果不值得清：清掉省不了多少 token，反而丢上下文
_MIN_CLEAR_CHARS = 500


class ContextBuilderMiddleware(AgentMiddleware[AssistantState]):
    """投影往轮的调用与回执，超过触发线后额外清理旧结果，保留最近 N 条。"""

    state_schema = AssistantState

    def __init__(
        self,
        *,
        trigger_tokens: int | None = None,
        keep_recent_tools: int = 3,
        min_chars: int = _MIN_CLEAR_CHARS,
    ) -> None:
        super().__init__()
        self.builder = ContextBuilder()
        self.trigger_tokens = trigger_tokens
        self.keep_recent_tools = max(keep_recent_tools, 0)
        self.min_chars = min_chars

    async def awrap_model_call(
        self,
        request: ModelRequest,
        handler: Callable[[ModelRequest], Awaitable[ModelResponse]],
    ) -> ModelResponse:
        messages = self.builder.build(request.messages)
        if messages is not request.messages:
            request = request.override(messages=messages)
        window = request.state.get("context_window") or current_context_window()
        trigger = self.trigger_tokens or int(min(window, current_context_window()) * TRIGGER_RATIO)
        budget = agent_config.turn_tool_chars
        total = sum(len(message.text) for message in messages if message.type == "tool")
        window_pressure = estimate_tokens(messages) >= trigger
        if not window_pressure and total <= budget:
            return await handler(request)

        edited = list(messages)
        tool_indices = [index for index, message in enumerate(edited) if message.type == "tool" and message.content != _PLACEHOLDER]
        candidates = tool_indices[: -self.keep_recent_tools] if self.keep_recent_tools else tool_indices
        cleared = 0
        boundary = len(messages) - len(current_turn_messages(messages))
        for index in candidates:
            message = edited[index]
            # 本轮技能决定专业工具的使用规则，不能在工具仍开放时清掉正文。
            if not window_pressure and total <= budget:
                break
            if tool_outcome(message) != "success" or has_verification_issues(message):
                continue
            if index >= boundary and message.name == "load_skill":
                continue
            if len(str(message.content)) < self.min_chars:
                continue
            # copy-on-write：只换这一条的引用，不 deepcopy 全列表
            edited[index] = message.model_copy(update={"content": _PLACEHOLDER})
            total -= len(message.text) - len(_PLACEHOLDER)
            cleared += 1

        if cleared == 0:
            return await handler(request)
        metrics = get_metrics()
        if metrics is not None:
            metrics.context["context_editing_cleared"] = int(metrics.context.get("context_editing_cleared") or 0) + cleared
        return await handler(request.override(messages=edited))


__all__ = ["ContextBuilderMiddleware"]
