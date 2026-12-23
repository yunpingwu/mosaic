"""工具声明顺序也是模型绑定顺序。每个工具注册一次，Skill 只能请求显式标记的专业工具。"""

from dataclasses import dataclass
from enum import StrEnum
from types import MappingProxyType

from langchain_core.tools import BaseTool

from app.engine.assistant.skills import SkillError, list_skills
from app.engine.assistant.tools.artifacts import artifact_edit, artifact_read
from app.engine.assistant.tools.attachments import (
    attachment_list,
    attachment_outline,
    attachment_read,
)
from app.engine.assistant.tools.clarify import ask_clarification
from app.engine.assistant.tools.exporters import deck_create, document_create, workbook_create
from app.engine.assistant.tools.files import (
    append_file,
    edit_file,
    list_files,
    read_file,
    write_file,
)
from app.engine.assistant.tools.images import image_import
from app.engine.assistant.tools.knowledge import (
    knowledge_list,
    knowledge_outline,
    knowledge_search,
)
from app.engine.assistant.tools.memory import recall_memory, save_memory
from app.engine.assistant.tools.python import run_python
from app.engine.assistant.tools.skills import load_skill
from app.engine.assistant.tools.templates import artifact_export, template_fill, template_inspect
from app.engine.assistant.tools.web import web_fetch, web_search


class HistoryPolicy(StrEnum):
    KEEP = "keep"
    SKILL = "skill"
    ARTIFACT = "artifact"
    FILE_WRITE = "file_write"
    READ_REFERENCE = "read_reference"
    RECOVERABLE = "recoverable"


@dataclass(frozen=True)
class ToolSpec:
    tool: BaseTool
    requires: tuple[str, ...] = ()
    skill_only: bool = False
    history: HistoryPolicy = HistoryPolicy.KEEP
    run_limit: int | None = None
    # 允许重放的只读调用显式声明。写入和执行类工具默认不自动重试。
    retry: bool = False
    source_arg: str | None = None


_SPECS = (
    ToolSpec(knowledge_list, ("catalog",), retry=True),
    ToolSpec(knowledge_search, ("searchable",), history=HistoryPolicy.RECOVERABLE, run_limit=6, retry=True),
    ToolSpec(knowledge_outline, ("collection",), retry=True),
    ToolSpec(load_skill, history=HistoryPolicy.SKILL, run_limit=3, retry=True),
    ToolSpec(save_memory, ("memory",), run_limit=5),
    ToolSpec(recall_memory, ("memory",), run_limit=5, retry=True),
    ToolSpec(web_search, ("web_search",), history=HistoryPolicy.RECOVERABLE, run_limit=2, retry=True),
    ToolSpec(web_fetch, history=HistoryPolicy.RECOVERABLE, run_limit=2, retry=True),
    ToolSpec(attachment_list, ("attachments",), retry=True),
    ToolSpec(attachment_outline, ("readable",), retry=True),
    ToolSpec(attachment_read, ("readable",), history=HistoryPolicy.RECOVERABLE, run_limit=8, retry=True),
    ToolSpec(template_inspect, ("template",), run_limit=5, retry=True),
    ToolSpec(template_fill, ("template", "workspace"), run_limit=3),
    ToolSpec(artifact_export, ("workspace",), run_limit=5),
    ToolSpec(artifact_read, ("word_source",), run_limit=8, retry=True, history=HistoryPolicy.READ_REFERENCE),
    ToolSpec(artifact_edit, ("word_source",), skill_only=True, history=HistoryPolicy.ARTIFACT, run_limit=3),
    ToolSpec(deck_create, ("workspace",), skill_only=True, history=HistoryPolicy.ARTIFACT, run_limit=3, source_arg="deck"),
    ToolSpec(document_create, ("workspace",), skill_only=True, history=HistoryPolicy.ARTIFACT, run_limit=3, source_arg="document"),
    ToolSpec(workbook_create, ("workspace",), skill_only=True, history=HistoryPolicy.ARTIFACT, run_limit=3, source_arg="workbook"),
    ToolSpec(image_import, ("workspace", "image_source"), skill_only=True, run_limit=12),
    ToolSpec(run_python, ("workspace", "sandbox")),
    ToolSpec(ask_clarification),
    ToolSpec(write_file, ("workspace",), history=HistoryPolicy.FILE_WRITE),
    ToolSpec(append_file, ("workspace",), history=HistoryPolicy.FILE_WRITE),
    ToolSpec(read_file, ("workspace",), retry=True),
    ToolSpec(edit_file, ("workspace",), history=HistoryPolicy.FILE_WRITE),
    ToolSpec(list_files, ("workspace",), retry=True),
)

TOOL_REGISTRY = MappingProxyType({spec.tool.name: spec for spec in _SPECS})
ASSISTANT_TOOLS = tuple(spec.tool for spec in _SPECS)


def skill_bindings() -> dict[str, frozenset[str]]:
    """建图时形成反向索引，避免执行时信任模型或消息提供的工具名。"""
    if len(TOOL_REGISTRY) != len(_SPECS):
        raise ValueError("工具名称重复")
    bindings = {name: set() for name, spec in TOOL_REGISTRY.items() if spec.skill_only}
    for skill in list_skills():
        for name in skill["tools"]:
            if name not in bindings:
                raise SkillError(f"{skill['name']} 引用了未注册或非专业工具 {name}")
            bindings[name].add(skill["name"])
    for name, skills in bindings.items():
        if not skills:
            raise SkillError(f"专业工具 {name} 没有对应技能")
    return {name: frozenset(skills) for name, skills in bindings.items()}
