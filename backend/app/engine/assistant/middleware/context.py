"""在已选定工具后投影历史，超预算时再清理旧回执。"""

from __future__ import annotations

from collections.abc import Awaitable, Callable

from langchain.agents.middleware import AgentMiddleware, ModelRequest, ModelResponse

from app.engine.assistant.context.builder import ContextBuilder
from app.engine.assistant.middleware.compaction import estimate_tokens
from app.engine.assistant.state import AssistantState
from app.engine.assistant.turn_artifacts import current_turn_messages
from app.engine.config import current_context_window
from app.engine.core.message_sources import TURN_INSTRUCTION_SOURCE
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
        self.trigger_tokens = trigger_tokens or int(current_context_window() * 0.7)
        self.keep_recent_tools = max(keep_recent_tools, 0)
        self.min_chars = min_chars

    async def awrap_model_call(
        self,
        request: ModelRequest,
        handler: Callable[[ModelRequest], Awaitable[ModelResponse]],
    ) -> ModelResponse:
        messages = self.builder.build(request.messages)
        # 只对本任务有可读 Word 的请求补充写入条件。原始指令、审批状态均不变。
        if any(getattr(tool, "name", "") == "artifact_read" for tool in request.tools):
            for i in range(len(messages) - 1, -1, -1):
                msg = messages[i]
                if msg.type == "system" and msg.additional_kwargs.get("lc_source") == TURN_INSTRUCTION_SOURCE:
                    rule = (
                        "\n修改已有 Word 时，即使只要求回复文件名，也必须本轮先加载 word-edit，再调用 artifact_edit，"
                        "收到成功回执才能回复已完成或返回文件名。追加或已知原词直接编辑，工具自动核验。仅原文不确定时按需读取。"
                    )
                    messages[i] = msg.model_copy(update={"content": msg.text + rule})
                    break
        if messages is not request.messages:
            request = request.override(messages=messages)
        if not messages or estimate_tokens(messages) < self.trigger_tokens:
            return await handler(request)

        edited = list(messages)
        tool_indices = [index for index, message in enumerate(edited) if message.type == "tool" and message.content != _PLACEHOLDER]
        candidates = tool_indices[: -self.keep_recent_tools] if self.keep_recent_tools else tool_indices
        cleared = 0
        boundary = len(messages) - len(current_turn_messages(messages))
        for index in candidates:
            message = edited[index]
            # 本轮技能决定专业工具的使用规则，不能在工具仍开放时清掉正文。
            if message.status == "error" or (index >= boundary and message.name == "load_skill"):
                continue
            if len(str(message.content)) < self.min_chars:
                continue
            # copy-on-write：只换这一条的引用，不 deepcopy 全列表
            edited[index] = message.model_copy(update={"content": _PLACEHOLDER})
            cleared += 1

        if cleared == 0:
            return await handler(request)
        metrics = get_metrics()
        if metrics is not None:
            metrics.context["context_editing_cleared"] = int(metrics.context.get("context_editing_cleared") or 0) + cleared
        return await handler(request.override(messages=edited))


__all__ = ["ContextBuilderMiddleware"]
