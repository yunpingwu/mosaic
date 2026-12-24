"""问答助手图：``create_agent`` 单层 ReAct，装配顺序见 ``build_graph``。

中间件实现分在 ``middleware/`` 包：压缩、本轮指令、历史回收、静态壳、预算；
本模块只做装配，不再承载提示词渲染细节。动态提示词只装全局静态壳，本轮指令由
``record_turn_instruction`` 在轮首追加到历史之后，以保住前缀缓存。
"""

from __future__ import annotations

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
    LoopGuardMiddleware,
    SessionBudgetMiddleware,
    StateArchiveMiddleware,
    ToolResultOffloadMiddleware,
    assistant_system_prompt,
    describe_artifact_export,
    describe_deck_create,
    describe_document_create,
    describe_file_write,
    describe_template_fill,
    describe_workbook_create,
    file_write_needs_review,
    record_turn_instruction,
)
from app.engine.assistant.middleware.completion import TaskCompletionMiddleware
from app.engine.assistant.middleware.human_review import describe_artifact_edit
from app.engine.assistant.middleware.tool_selection import ToolSelectionMiddleware
from app.engine.assistant.sandbox import candidates, runtime
from app.engine.assistant.state import AssistantState
from app.engine.assistant.tools import ASSISTANT_TOOLS
from app.engine.assistant.tools.policy import ToolPolicy
from app.engine.assistant.tools.python import describe_python, publish_python
from app.engine.assistant.tools.registry import TOOL_REGISTRY, skill_bindings
from app.engine.config import budget_config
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
    # 护栏：会话成本预算（BUDGET_ENABLED=false 时整体不装）。必须排在列表最后：
    # after_model 逆注册序执行，最后注册的先跑——被 HITL interrupt 掐断的调用也能先折叠成本
    if runtime.enabled():
        candidates.sweep()
    budget = SessionBudgetMiddleware() if budget_config.enabled else None
    selection = ToolSelectionMiddleware(ToolPolicy(skill_bindings(), has_store=store is not None))

    descriptions = {
        "run_python": describe_python,
        "write_file": describe_file_write,
        "edit_file": describe_file_write,
        "append_file": describe_file_write,
        "template_fill": describe_template_fill,
        "artifact_export": describe_artifact_export,
        "deck_create": describe_deck_create,
        "artifact_edit": describe_artifact_edit,
        "document_create": describe_document_create,
        "workbook_create": describe_workbook_create,
    }

    def review_write(request):
        return selection.eligible(request) and file_write_needs_review(request)

    return create_agent(
        model=get_llm_client(enable_thinking=False),
        tools=list(ASSISTANT_TOOLS),  # 注册全部执行器，selection 在每次模型请求前取子集
        middleware=[
            # before_agent：轮首压缩（超窗口半数才压；只裁模型视图，state 原文不删）。
            # 必须排在 record_turn_instruction 之前：压完再追加本轮指令，指令永远不会被折进回顾
            HistoryCompactionMiddleware(),
            StateArchiveMiddleware(),  # before_agent：归档并移除已压消息，缩 checkpoint
            record_turn_instruction,  # before_agent：本轮指令落 state 一次
            assistant_system_prompt,  # dynamic_prompt：只渲染全局静态壳（本轮变量不进壳）
            publish_python,
            selection,
            ContextBuilderMiddleware(),  # 往轮调用组、最新产物和超限回执只在请求视图处理
            LoopGuardMiddleware(),  # 工具护栏：相同调用第 4 次短路，避免空转
            ToolResultOffloadMiddleware(),  # 大工具结果落盘，state 只留预览+指针
            TaskCompletionMiddleware(budget),
            ModelCallLimitMiddleware(run_limit=40),  # 护栏：步数上限（到顶 end 收尾）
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
                        "when": review_write if describe is describe_file_write else selection.eligible,
                        "allowed_decisions": ["approve", "reject"],
                        "description": describe,
                    }
                    for name, describe in descriptions.items()
                }
            ),
            *([budget] if budget else []),  # 护栏：per-session 成本上限（装配位置理由见 middleware/budget.py）
        ],
        state_schema=AssistantState,  # 需含 messages(add_messages)
        checkpointer=checkpointer,
        store=store,
    )
