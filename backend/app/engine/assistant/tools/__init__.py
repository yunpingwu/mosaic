"""助手工具集：``ASSISTANT_TOOLS`` 是工具清单的唯一来源，护栏统一装在图侧。"""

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
from app.engine.assistant.tools.planning import write_todos
from app.engine.assistant.tools.skills import load_skill
from app.engine.assistant.tools.templates import artifact_export, template_fill, template_inspect
from app.engine.assistant.tools.web import web_fetch, web_search

# 绑定给 create_agent 的完整工具列表（知识库 + 计划 + 联网 + 文件 + 澄清）
ASSISTANT_TOOLS = [
    knowledge_list,
    knowledge_search,
    knowledge_outline,
    load_skill,
    save_memory,
    recall_memory,
    write_todos,
    web_search,
    web_fetch,
    attachment_list,
    attachment_outline,
    attachment_read,
    template_inspect,
    template_fill,
    artifact_export,
    deck_create,
    document_create,
    workbook_create,
    image_import,
    ask_clarification,
    write_file,
    append_file,
    read_file,
    edit_file,
    list_files,
]

__all__ = [
    "ASSISTANT_TOOLS",
    "knowledge_list",
    "knowledge_search",
    "knowledge_outline",
    "load_skill",
    "save_memory",
    "recall_memory",
    "write_todos",
    "web_search",
    "web_fetch",
    "attachment_list",
    "attachment_outline",
    "attachment_read",
    "template_inspect",
    "template_fill",
    "artifact_export",
    "deck_create",
    "document_create",
    "workbook_create",
    "image_import",
    "ask_clarification",
    "write_file",
    "append_file",
    "read_file",
    "edit_file",
    "list_files",
]
