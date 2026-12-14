"""助手中间件包：上下文治理、提示词注入、预算护栏。

包内依赖方向：各中间件只依赖 state/prompts/trace/config，不反向依赖 graph；
``graph.py`` 是唯一的装配根。
"""

from app.engine.assistant.middleware.budget import SessionBudgetMiddleware
from app.engine.assistant.middleware.compaction import HistoryCompactionMiddleware
from app.engine.assistant.middleware.context_editing import ContextEditingMiddleware
from app.engine.assistant.middleware.human_review import (
    describe_artifact_export,
    describe_deck_create,
    describe_document_create,
    describe_file_write,
    describe_template_fill,
    describe_workbook_create,
    file_write_needs_review,
)
from app.engine.assistant.middleware.loop_guard import LoopGuardMiddleware
from app.engine.assistant.middleware.planning import PlanRecitationMiddleware
from app.engine.assistant.middleware.prompt import assistant_system_prompt, record_turn_instruction
from app.engine.assistant.middleware.thread_archive import StateArchiveMiddleware
from app.engine.assistant.middleware.tool_history import demote_used_tool_results
from app.engine.assistant.middleware.tool_result_offload import ToolResultOffloadMiddleware

__all__ = [
    "ContextEditingMiddleware",
    "HistoryCompactionMiddleware",
    "LoopGuardMiddleware",
    "PlanRecitationMiddleware",
    "SessionBudgetMiddleware",
    "StateArchiveMiddleware",
    "ToolResultOffloadMiddleware",
    "assistant_system_prompt",
    "demote_used_tool_results",
    "describe_artifact_export",
    "describe_deck_create",
    "describe_document_create",
    "describe_file_write",
    "describe_template_fill",
    "describe_workbook_create",
    "file_write_needs_review",
    "record_turn_instruction",
]
