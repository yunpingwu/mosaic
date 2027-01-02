"""问答助手图：``create_agent`` 单层 ReAct，装配顺序见 ``build_graph``。

中间件实现分在 ``middleware/`` 包：压缩、本轮指令、历史回收、静态壳和调用限制。
本模块只做装配，不再承载提示词渲染细节。动态提示词只装全局静态壳，本轮指令由
``record_turn_instruction`` 在轮首追加到历史之后，以保住前缀缓存。
"""

from __future__ import annotations

from functools import partial

from langchain.agents import create_agent
from langchain.agents.middleware import (
    HumanInTheLoopMiddleware,
    ModelCallLimitMiddleware,
    ToolCallLimitMiddleware,
    ToolRetryMiddleware,
)

from app.engine.assistant.middleware import (
    ContextBuilderMiddleware,
    HistoryCompactionMiddleware,
    StateArchiveMiddleware,
    ToolResultOffloadMiddleware,
    assistant_system_prompt,
    record_turn_instruction,
)
from app.engine.assistant.middleware.completion import TaskCompletionMiddleware
from app.engine.assistant.middleware.tool_selection import ToolSelectionMiddleware
from app.engine.assistant.sandbox import candidates, runtime
from app.engine.assistant.state import AssistantState
from app.engine.assistant.tools.human_review import describe_review
from app.engine.assistant.tools.implementations.python import publish_python
from app.engine.assistant.tools.policy import ToolPolicy
from app.engine.assistant.tools.registry import ASSISTANT_TOOLS, TOOL_REGISTRY
from app.engine.config import agent_config
from app.engine.infra.llm import get_llm_client


class SingleAttemptMiddleware(ToolRetryMiddleware):
    """复用框架异常处理并保留中断语义，避免副作用发生后再次执行。"""

    def __init__(self):
        super().__init__(
            max_retries=0,
            tools=[name for name, spec in TOOL_REGISTRY.items() if not spec.retry],
            on_failure=lambda exc: f"操作异常（{type(exc).__name__}），结果未确认。请先核对当前状态，不要重复执行。",
        )

    def _handle_failure(self, tool_name, tool_call_id, exc, attempts_made):
        message = super()._handle_failure(tool_name, tool_call_id, exc, attempts_made)
        return message.model_copy(update={"artifact": {"type": "unknown"}})


def build_graph(checkpointer=None, store=None):
    """构建问答助手（create_agent 单层 ReAct），返回编译后的图。

    ``store`` 是跨会话长期记忆（AsyncPostgresStore）；与 checkpointer 分工不同。
    """
    if runtime.enabled():
        candidates.sweep()
    selection = ToolSelectionMiddleware(ToolPolicy(has_store=store is not None))

    return create_agent(
        model=get_llm_client(enable_thinking=False),
        tools=list(ASSISTANT_TOOLS),  # 注册全部执行器，selection 在每次模型请求前取子集
        middleware=[
            # before_agent：轮首压缩（窗口使用达到 90% 时尝试压缩；生成回顾，下一钩子归档后移除原文）。
            # 必须排在 record_turn_instruction 之前：压完再追加本轮指令，指令永远不会被折进回顾
            HistoryCompactionMiddleware(),
            StateArchiveMiddleware(),  # before_agent：归档并移除已压消息，缩 checkpoint
            record_turn_instruction,  # before_agent：本轮指令落 state 一次
            assistant_system_prompt,  # dynamic_prompt：只渲染全局静态壳（本轮变量不进壳）
            publish_python,
            selection,
            ContextBuilderMiddleware(),  # 往轮调用组、最新产物和超限回执只在请求视图处理
            ToolResultOffloadMiddleware(),  # 大工具结果落盘，state 只留预览+指针
            TaskCompletionMiddleware(),
            ModelCallLimitMiddleware(run_limit=agent_config.model_calls),
            *(
                ToolCallLimitMiddleware(tool_name=name, run_limit=spec.run_limit)
                for name, spec in TOOL_REGISTRY.items()
                if spec.run_limit is not None
            ),
            ToolRetryMiddleware(max_retries=1, on_failure="continue", tools=[name for name, spec in TOOL_REGISTRY.items() if spec.retry]),
            SingleAttemptMiddleware(),
            HumanInTheLoopMiddleware(
                interrupt_on={
                    name: {
                        "when": selection.needs_review,
                        "allowed_decisions": ["approve", "reject"],
                        "description": partial(describe_review, describe=spec.review),
                    }
                    for name, spec in TOOL_REGISTRY.items() if spec.review is not None
                }
            ),
        ],
        state_schema=AssistantState,  # 需含 messages(add_messages)
        checkpointer=checkpointer,
        store=store,
    )
