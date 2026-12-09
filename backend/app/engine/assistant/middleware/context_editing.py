"""轮内上下文清理：超过触发线时只裁请求视图里的旧工具结果，不动 state。

压缩中间件负责「轮与轮之间」的历史；本件补「单轮内多步工具」的膨胀：模型需要旧结果时
可以重新取用，但不必每步都背着它。替换是确定性的 copy-on-write，后续调用视图稳定，
不会反复打断前缀缓存。
"""

from __future__ import annotations

from collections.abc import Awaitable, Callable

from langchain.agents.middleware import AgentMiddleware, ModelRequest, ModelResponse

from app.engine.assistant.middleware.compaction import estimate_tokens
from app.engine.assistant.state import AssistantState
from app.engine.config import current_context_window
from app.engine.trace import get_metrics

_PLACEHOLDER = "（较早工具结果已清理；如需依据请重新取用）"
# 小于这个体积的工具结果不值得清：清掉省不了多少 token，反而丢上下文
_MIN_CLEAR_CHARS = 500


class ContextEditingMiddleware(AgentMiddleware[AssistantState]):
    """轮内旧工具结果清理：保留最近 N 条，超阈值才动，只改请求视图。"""

    state_schema = AssistantState

    def __init__(
        self,
        *,
        trigger_tokens: int | None = None,
        keep_recent_tools: int = 3,
        min_chars: int = _MIN_CLEAR_CHARS,
    ) -> None:
        super().__init__()
        self.trigger_tokens = trigger_tokens or int(current_context_window() * 0.7)
        self.keep_recent_tools = max(keep_recent_tools, 0)
        self.min_chars = min_chars

    async def awrap_model_call(
        self,
        request: ModelRequest,
        handler: Callable[[ModelRequest], Awaitable[ModelResponse]],
    ) -> ModelResponse:
        messages = list(request.messages or [])
        if not messages or estimate_tokens(messages) < self.trigger_tokens:
            return await handler(request)

        edited = list(messages)
        tool_indices = [
            index
            for index, message in enumerate(edited)
            if message.type == "tool" and message.content != _PLACEHOLDER
        ]
        candidates = tool_indices[: -self.keep_recent_tools] if self.keep_recent_tools else tool_indices
        cleared = 0
        for index in candidates:
            message = edited[index]
            if len(str(message.content)) < self.min_chars:
                continue
            # copy-on-write：只换这一条的引用，不 deepcopy 全列表
            edited[index] = message.model_copy(update={"content": _PLACEHOLDER})
            cleared += 1

        if cleared == 0:
            return await handler(request)
        metrics = get_metrics()
        if metrics is not None:
            metrics.context["context_editing_cleared"] = int(
                metrics.context.get("context_editing_cleared") or 0
            ) + cleared
        return await handler(request.override(messages=edited))


__all__ = ["ContextEditingMiddleware"]
