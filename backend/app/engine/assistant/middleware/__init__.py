"""助手中间件包：上下文治理、提示词注入。

包内依赖方向：各中间件只依赖 state/prompts/trace/config，不反向依赖 graph；
``graph.py`` 是唯一的装配根。
"""

from app.engine.assistant.middleware.compaction import HistoryCompactionMiddleware
from app.engine.assistant.middleware.context import ContextBuilderMiddleware
from app.engine.assistant.middleware.prompt import assistant_system_prompt, record_turn_instruction
from app.engine.assistant.middleware.thread_archive import StateArchiveMiddleware
from app.engine.assistant.middleware.tool_result_offload import ToolResultOffloadMiddleware

__all__ = [
    "ContextBuilderMiddleware",
    "HistoryCompactionMiddleware",
    "StateArchiveMiddleware",
    "ToolResultOffloadMiddleware",
    "assistant_system_prompt",
    "record_turn_instruction",
]
