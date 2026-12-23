"""只读与局部修改任务内的结构化 Word，原始源文件和路径由后端管理。"""

from typing import Annotated, Literal

from langchain_core.messages import ToolMessage
from langgraph.prebuilt import InjectedState
from pydantic import BaseModel, ConfigDict, Field, ValidationError

from app.engine.assistant.exporters import Document, ExportError
from app.engine.assistant.tools import files
from app.engine.assistant.tools.receipts import receipt_tool
from app.engine.assistant.word_source import load_word, publish_word
from app.engine.assistant.workspace.changes import digest, receipt
from app.engine.core.safety import wrap_untrusted


class Edit(BaseModel):
    model_config = ConfigDict(extra="forbid")
    op: Literal["replace", "append", "delete"] = "replace"
    old_string: str = ""
    new_string: str = ""
    replace_all: bool = False
    heading: str = ""
    content: str = ""


def _fields(data: dict):
    """仅遍历用户可见文字，跳过资源路径、主题、类型及表格数值。"""
    for key in ("title", "subtitle", "author", "date"):
        yield data, key
    for section in data.get("sections", []):
        yield section, "heading"
        for block in section["blocks"]:
            for key in ("text", "caption"):
                yield block, key
            for i in range(len(block["items"])):
                yield block["items"], i
            table = block["table"]
            if table:
                for row in [table["header"], *table["rows"]]:
                    for i, value in enumerate(row):
                        if isinstance(value, str):
                            yield row, i


def apply_edits(document: Document, edits: list[Edit]) -> Document:
    data = document.model_dump()
    for edit in edits:
        if edit.op == "append":
            if not edit.heading.strip() or not edit.content.strip() or edit.old_string or edit.new_string or edit.replace_all:
                raise ValueError("append 仅填写 heading 和 content")
            data["sections"].append({"heading": edit.heading, "level": 1, "blocks": [{"type": "paragraph", "text": edit.content}]})
            data = Document.model_validate(data).model_dump()
            continue
        if not edit.old_string.strip() or edit.heading or edit.content or (edit.op == "replace") != bool(edit.new_string):
            raise ValueError("replace 需要原文和新文，delete 只填写待删除的文字")
        matches = [(obj, key) for obj, key in _fields(data) if edit.old_string in obj[key]]
        count = sum(obj[key].count(edit.old_string) for obj, key in matches)
        if not count or (count != 1 and not edit.replace_all):
            raise ValueError(f"原文匹配 {count} 处，请用 artifact_read 核对并指定唯一原文，全部修改才用 replace_all")
        for obj, key in matches:
            obj[key] = obj[key].replace(edit.old_string, edit.new_string)
    updated = Document.model_validate(data)
    if updated == document:
        raise ValueError("修改未产生变化")
    return updated


def _excerpt(document: Document, query: str, offset: int) -> str:
    rows = [document.title, document.subtitle, document.author, document.date]
    for section in document.model_dump()["sections"]:
        rows.append(section["heading"])
        if query == "outline":
            continue
        for block in section["blocks"]:
            rows.extend([block["text"], *block["items"], block["caption"]])
            table = block["table"]
            if table:
                rows.extend(" | ".join(str(x) if x is not None else "" for x in row) for row in [table["header"], *table["rows"]])
    lines = [s for s in rows if s]
    if query and query != "outline":
        hits = {i for i, line in enumerate(lines) if query in line}
        lines = [line for i, line in enumerate(lines) if i in hits or i - 1 in hits or i + 1 in hits]
    text = "\n".join(lines)
    end = offset + 2400
    return wrap_untrusted(text[offset:end] or "无匹配内容", "文件") + (f"\n下一页 offset={end}" if end < len(text) else "")


def _error(exc):
    if isinstance(exc, ValidationError):
        error = exc.errors(include_input=False)[0]
        return f"文档校验失败 {error['loc']} {error['msg']}", {}
    if isinstance(exc, (OSError, KeyError, TypeError)):
        return "文档或源文件不可用，操作未完成", {}
    return str(exc), {}


@receipt_tool
async def artifact_read(
    filename: str,
    query: str = "",
    offset: Annotated[int, Field(ge=0)] = 0,
    workspace: Annotated[str, InjectedState("workspace")] = None,
    task_id: Annotated[str, InjectedState("task_id")] = None,
) -> tuple[str, dict]:
    """读取本任务生成的 Word 正文。query 留空读全文，outline 读目录，关键词查原文。"""
    try:
        root = files._sandbox_root(workspace, task_id)
        path = files._resolve(workspace, task_id, filename)
        with files._lock_for(path):
            doc, rev = load_word(root, path)
        return _excerpt(doc, query, offset), {"type": "word_read", "rel_path": path.relative_to(root).as_posix(), "revision": rev}
    except (ValueError, OSError, KeyError, TypeError) as exc:
        return _error(exc)


@receipt_tool
async def artifact_edit(
    filename: str,
    edits: Annotated[list[Edit], Field(min_length=1, max_length=32)],
    workspace: Annotated[str, InjectedState("workspace")] = None,
    task_id: Annotated[str, InjectedState("task_id")] = None,
    messages: Annotated[list, InjectedState("messages")] = None,
) -> tuple[str, dict]:
    """局部修改原 Word。replace/delete 精确匹配 old_string，append 用 heading 和 content 追加章节。多项一起提交。"""
    try:
        root = files._sandbox_root(workspace, task_id)
        path = files._resolve(workspace, task_id, filename)
        rel = path.relative_to(root).as_posix()
        expected = next(
            (
                m.artifact.get("revision")
                for m in reversed(messages or [])
                if isinstance(m, ToolMessage)
                and m.status == "success"
                and isinstance(m.artifact, dict)
                and m.artifact.get("type") in {"artifact", "word_read"}
                and m.artifact.get("rel_path") == rel
            ),
            None,
        )
        with files._lock_for(path):
            doc, rev = load_word(root, path)
            if not expected or rev != expected:
                return "缺少当前版本或文件已变更，请用 artifact_read 重新核对后再修改", {}
            updated = apply_edits(doc, edits)
            before = digest(path)
            result = publish_word(root, path, updated, rev)
            result.update(receipt(root, path, before))
        return f"已修改 {rel}，完成 {len(edits)} 项修改", {
            "type": "artifact",
            "path": str(path),
            "filename": path.name,
            "rel_path": rel,
            "format": "docx",
            **result,
        }
    except (ValueError, ExportError, OSError, KeyError, TypeError) as exc:
        return _error(exc)
