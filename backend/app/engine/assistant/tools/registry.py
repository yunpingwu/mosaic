"""工具声明顺序也是模型绑定顺序。每个工具注册一次，技能只提供工作方法。"""

from collections.abc import Callable
from dataclasses import dataclass
from enum import StrEnum
from types import MappingProxyType

from langchain_core.tools import BaseTool

from app.engine.assistant.tools import human_review
from app.engine.assistant.tools.implementations.attachments import (
    attachment_list,
    attachment_outline,
    attachment_read,
)
from app.engine.assistant.tools.implementations.clarify import ask_clarification
from app.engine.assistant.tools.implementations.files import (
    append_file,
    edit_file,
    list_files,
    read_file,
    write_file,
)
from app.engine.assistant.tools.implementations.knowledge import (
    knowledge_list,
    knowledge_outline,
    knowledge_search,
)
from app.engine.assistant.tools.implementations.memory import recall_memory, save_memory
from app.engine.assistant.tools.implementations.python import describe_python, run_python
from app.engine.assistant.tools.implementations.skills import load_skill
from app.engine.assistant.tools.implementations.web import web_fetch, web_search


class HistoryPolicy(StrEnum):
    KEEP = "keep"
    SKILL = "skill"
    FILE_WRITE = "file_write"
    RECOVERABLE = "recoverable"


@dataclass(frozen=True)
class ToolSpec:
    tool: BaseTool
    requires: tuple[str, ...] = ()
    history: HistoryPolicy = HistoryPolicy.KEEP
    run_limit: int | None = None
    # 允许重放的只读调用显式声明。写入和执行类工具默认不自动重试。
    retry: bool = False
    review: Callable | None = None


_SPECS = (
    ToolSpec(knowledge_list, ("catalog",), retry=True),
    ToolSpec(knowledge_search, ("searchable",), history=HistoryPolicy.RECOVERABLE, run_limit=16, retry=True),
    ToolSpec(knowledge_outline, ("collection",), retry=True),
    ToolSpec(load_skill, history=HistoryPolicy.SKILL, run_limit=6, retry=True),
    ToolSpec(save_memory, ("memory",), run_limit=5),
    ToolSpec(recall_memory, ("memory",), run_limit=10, retry=True),
    ToolSpec(web_search, ("web_search",), history=HistoryPolicy.RECOVERABLE, run_limit=8, retry=True),
    ToolSpec(web_fetch, ("web_fetch",), history=HistoryPolicy.RECOVERABLE, run_limit=12, retry=True),
    ToolSpec(attachment_list, ("attachments",), retry=True),
    ToolSpec(attachment_outline, ("readable",), retry=True),
    ToolSpec(attachment_read, ("readable",), history=HistoryPolicy.RECOVERABLE, run_limit=20, retry=True),
    ToolSpec(run_python, ("workspace", "sandbox"), review=describe_python),
    ToolSpec(ask_clarification),
    ToolSpec(write_file, ("workspace",), history=HistoryPolicy.FILE_WRITE, review=human_review.describe_file_write),
    ToolSpec(append_file, ("workspace",), history=HistoryPolicy.FILE_WRITE, review=human_review.describe_file_write),
    ToolSpec(read_file, ("workspace",), retry=True),
    ToolSpec(edit_file, ("workspace",), history=HistoryPolicy.FILE_WRITE, review=human_review.describe_file_write),
    ToolSpec(list_files, ("workspace",), retry=True),
)

TOOL_REGISTRY = MappingProxyType({spec.tool.name: spec for spec in _SPECS})
ASSISTANT_TOOLS = tuple(spec.tool for spec in _SPECS)
