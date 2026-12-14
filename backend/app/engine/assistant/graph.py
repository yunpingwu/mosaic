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
    ContextEditingMiddleware,
    HistoryCompactionMiddleware,
    LoopGuardMiddleware,
    PlanRecitationMiddleware,
    SessionBudgetMiddleware,
    StateArchiveMiddleware,
    ToolResultOffloadMiddleware,
    assistant_system_prompt,
    demote_used_tool_results,
    describe_artifact_export,
    describe_deck_create,
    describe_document_create,
    describe_file_write,
    describe_template_fill,
    describe_workbook_create,
    file_write_needs_review,
    record_turn_instruction,
)
from app.engine.assistant.state import AssistantState
from app.engine.assistant.tools import ASSISTANT_TOOLS
from app.engine.config import budget_config
from app.engine.infra.llm import get_llm_client


def build_graph(checkpointer=None, store=None):
    """构建问答助手（create_agent 单层 ReAct），返回编译后的图。

    ``store`` 是跨会话长期记忆（AsyncPostgresStore）；与 checkpointer 分工不同。
    """
    # 护栏：会话成本预算（BUDGET_ENABLED=false 时整体不装）。必须排在列表最后：
    # after_model 逆注册序执行，最后注册的先跑——被 HITL interrupt 掐断的调用也能先折叠成本
    budget_guard = [SessionBudgetMiddleware()] if budget_config.enabled else []
    return create_agent(
        model=get_llm_client(enable_thinking=False),
        tools=list(ASSISTANT_TOOLS),  # 工具清单唯一来源（assistant/tools/__init__.py），避免两处各自漂移
        middleware=[
            # before_agent：轮首压缩（超窗口半数才压；只裁模型视图，state 原文不删）。
            # 必须排在 record_turn_instruction 之前：压完再追加本轮指令，指令永远不会被折进回顾
            HistoryCompactionMiddleware(),
            StateArchiveMiddleware(),  # before_agent：归档并移除已压消息，缩 checkpoint
            record_turn_instruction,  # before_agent：本轮指令落 state 一次
            demote_used_tool_results,  # before_agent：往轮检索原文回收成一句占位，写回 state
            PlanRecitationMiddleware(),  # before_model：计划变化/每 N 步追加尾部重述
            assistant_system_prompt,  # dynamic_prompt：只渲染全局静态壳（本轮变量不进壳）
            ContextEditingMiddleware(),  # 轮内旧工具结果清理（只改请求视图）
            LoopGuardMiddleware(),  # 工具护栏：相同调用第 4 次短路，避免空转
            ToolResultOffloadMiddleware(),  # 大工具结果落盘，state 只留预览+指针
            ModelCallLimitMiddleware(run_limit=40),  # 护栏：步数上限（到顶 end 收尾）
            # 护栏：检索是最贵也最不稳的两个工具，按轮封顶——超额的调用在模型侧就被拦下
            ToolCallLimitMiddleware(tool_name="knowledge_search", run_limit=6),
            ToolCallLimitMiddleware(tool_name="load_skill", run_limit=3),
            ToolCallLimitMiddleware(tool_name="save_memory", run_limit=5),
            ToolCallLimitMiddleware(tool_name="recall_memory", run_limit=5),
            ToolCallLimitMiddleware(tool_name="web_search", run_limit=2),
            ToolCallLimitMiddleware(tool_name="web_fetch", run_limit=2),
            ToolCallLimitMiddleware(tool_name="write_todos", run_limit=8),
            ToolCallLimitMiddleware(tool_name="attachment_read", run_limit=8),
            ToolCallLimitMiddleware(tool_name="template_inspect", run_limit=5),
            ToolCallLimitMiddleware(tool_name="template_fill", run_limit=3),
            ToolCallLimitMiddleware(tool_name="artifact_export", run_limit=5),
            ToolCallLimitMiddleware(tool_name="deck_create", run_limit=3),
            ToolCallLimitMiddleware(tool_name="document_create", run_limit=3),
            ToolCallLimitMiddleware(tool_name="workbook_create", run_limit=3),
            ToolCallLimitMiddleware(tool_name="image_import", run_limit=12),
            # 护栏：工具抛异常 → 先原地重试一次，耗尽后回官方说明文本（模型据此改参数或收尾）
            ToolRetryMiddleware(max_retries=1, on_failure="continue"),
            # 护栏：写盘分级——scratch/ 中间稿自动放行，交付物/覆盖/导出写前人工确认；
            # description 带路径、增量与预览，ask_confirm 事件据此渲染确认卡片
            HumanInTheLoopMiddleware(
                interrupt_on={
                    "write_file": {
                        "allowed_decisions": ["approve", "reject"],
                        "when": file_write_needs_review,
                        "description": describe_file_write,
                    },
                    "edit_file": {
                        "allowed_decisions": ["approve", "reject"],
                        "when": file_write_needs_review,
                        "description": describe_file_write,
                    },
                    "append_file": {
                        "allowed_decisions": ["approve", "reject"],
                        "when": file_write_needs_review,
                        "description": describe_file_write,
                    },
                    "template_fill": {
                        "allowed_decisions": ["approve", "reject"],
                        "description": describe_template_fill,
                    },
                    "artifact_export": {
                        "allowed_decisions": ["approve", "reject"],
                        "description": describe_artifact_export,
                    },
                    "deck_create": {
                        "allowed_decisions": ["approve", "reject"],
                        "description": describe_deck_create,
                    },
                    "document_create": {
                        "allowed_decisions": ["approve", "reject"],
                        "description": describe_document_create,
                    },
                    "workbook_create": {
                        "allowed_decisions": ["approve", "reject"],
                        "description": describe_workbook_create,
                    },
                }
            ),
            *budget_guard,  # 护栏：per-session 成本上限（装配位置理由见 middleware/budget.py）
        ],
        state_schema=AssistantState,  # 需含 messages(add_messages)
        checkpointer=checkpointer,
        store=store,
    )
