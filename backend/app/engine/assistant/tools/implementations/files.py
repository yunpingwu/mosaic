"""文件工具：在 ``MATERIAL_ROOT/{workspace}/{task_id}/`` 沙箱内读写、修改文本文件。

拒绝绝对路径、``..`` 与 symlink 逃逸；模型可自愈的错误返回一句指引，真故障才抛异常。
"""

from __future__ import annotations

import asyncio
import hashlib
import os
from pathlib import Path
from tempfile import NamedTemporaryFile
from typing import Annotated

from langchain_core.messages import ToolMessage
from langgraph.prebuilt import InjectedState

from app.engine.assistant.exporters.markdown import docx_to_markdown, pptx_to_markdown, xlsx_to_markdown
from app.engine.assistant.tools.receipts import receipt_tool
from app.engine.assistant.turns.messages import turn_receipts
from app.engine.assistant.workspace.changes import (
    check_approval,
    checked_digest,
    file_hash,
    latest_appends,
    lock_for,
    receipt,
    verify_content,
)
from app.engine.assistant.workspace.paths import resolve, task_root, text_target
from app.engine.core import logger
from app.engine.core.paths import is_word_source
from app.engine.core.safety import wrap_untrusted

# 读文件每页行数（对齐 SWE-agent 文件查看器每次约 100 行的分页策略）
READ_PAGE_LINES = 100


def _replace_text(path: Path, content: str) -> None:
    with NamedTemporaryFile(dir=path.parent, suffix=".tmp", delete_on_close=False) as tmp:
        tmp.write(content.encode("utf-8"))
        tmp.close()
        os.replace(tmp.name, path)


@receipt_tool
async def write_file(
    filename: str,
    content: str,
    workspace: Annotated[str, InjectedState("workspace")] = None,
    task_id: Annotated[str, InjectedState("task_id")] = None,
) -> tuple[str, dict]:
    """创建或整体覆盖文本文件（自动建父目录），仅当用户要求保存资料时使用。

    中间笔记放 scratch/（自动放行）；交付物放 artifacts/（写入前会请用户确认）。
    """
    if not text_target(filename):
        return "该格式须由 run_python 生成或修改，不能写入纯文本。", {}
    path = resolve(task_root(workspace, task_id), filename)
    path.parent.mkdir(parents=True, exist_ok=True)
    # 「临时文件 + os.replace」原子落盘（同目录保证同文件系统 rename）
    with lock_for(path):
        before = checked_digest(path)
        _replace_text(path, content)
        result = receipt(task_root(workspace, task_id), path, before)
        verify_content(result, hashlib.sha256(content.encode()).hexdigest(), content)
    size = result["size"]
    logger.info(f"write_file: {path}（{size} 字节）")
    if result.get("change") == "unchanged":
        return f"内容未变化 {filename}（{size} 字节）", result
    return f"已写入 {filename}（{size} 字节）", result


@receipt_tool
async def append_file(
    filename: str,
    content: str,
    workspace: Annotated[str, InjectedState("workspace")] = None,
    task_id: Annotated[str, InjectedState("task_id")] = None,
    messages: Annotated[list | None, InjectedState("messages")] = None,
) -> tuple[str, dict]:
    """向已创建的文本文件末尾追加内容，长文档分段写入时用；中间稿放 scratch/。"""
    if not text_target(filename):
        return "该格式须由 run_python 生成或修改，不能写入纯文本。", {}
    path = resolve(task_root(workspace, task_id), filename)
    if not path.is_file():
        return f"（文件不存在：{filename}——先 write_file 建好这个文件，再 append_file 续写）", {}
    rel = Path(filename).as_posix()
    previous = latest_appends(turn_receipts(messages or [])).get(rel)
    with lock_for(path):
        expected = file_hash(path)
        if expected is None:
            return "文件已不存在，未追加", {}
        before = expected.hexdigest()
        if previous == (content, before):
            return "相同内容已成功追加且文件未变化，本次未重复写入。", {}
        check_approval(path, before)
        expected.update(content.encode())
        with path.open("a", encoding="utf-8", newline="") as fh:
            fh.write(content)
        result = receipt(task_root(workspace, task_id), path, before)
        verify_content(result, expected.hexdigest(), content)
    logger.info(f"append_file: {filename} +{len(content)} 字符")
    return f"已向 {filename} 追加 {len(content)} 字符（现 {result['size']} 字节）", result


@receipt_tool
async def read_file(
    filename: str,
    offset: int = 1,
    limit: int = READ_PAGE_LINES,
    workspace: Annotated[str, InjectedState("workspace")] = None,
    task_id: Annotated[str, InjectedState("task_id")] = None,
) -> tuple[str, dict]:
    """按行分页读取工作区文本或 DOCX、PPTX、XLSX 的文字和表格。精确操作用 run_python 读取原件。"""
    path = resolve(task_root(workspace, task_id), filename)
    if not path.is_file():
        return f"（文件不存在：{filename}——先用 list_files 看本任务已有哪些文件，或按用户要求新建）", {}

    reader = {".docx": docx_to_markdown, ".pptx": pptx_to_markdown, ".xlsx": xlsx_to_markdown}.get(path.suffix.lower())
    raw = await asyncio.to_thread(path.read_bytes)
    if reader and raw.startswith(b"PK"):
        try:
            lines = (await asyncio.to_thread(reader, path)).splitlines()
        except Exception as exc:
            return f"无法读取 Office 内容（{type(exc).__name__}），请核对文件格式。", {}
    else:
        try:
            lines = raw.decode("utf-8").splitlines()
        except UnicodeDecodeError:
            return "该文件不是 UTF-8 文本，请使用对应格式的读取工具。", {}
    total = len(lines)
    if offset < 1 or offset > total:
        return f"（行号越界：{filename} 共 {total} 行，offset 应在 1~{total}）", {}

    if limit <= 0:
        return "limit 必须大于 0", {}
    page = lines[offset - 1 : offset - 1 + limit]
    numbered = "\n".join(f"{offset + i:>5} | {line}" for i, line in enumerate(page))
    last = offset + len(page) - 1
    marker = f"[{filename} 共 {total} 行，显示 {offset}-{last} 行]"
    # marker 行里的 filename 也是模型给的，连同正文一起进边界，不留在边界外显得「可信」
    return wrap_untrusted(f"{marker}\n{numbered}", "文件"), {
        "type": "file_read",
        "rel_path": Path(filename).as_posix(),
        "sha256": hashlib.sha256(raw).hexdigest(),
        "total_lines": total,
        "start_line": offset,
        "end_line": last,
    }


@receipt_tool
async def edit_file(
    filename: str,
    old_string: str,
    new_string: str,
    replace_all: bool = False,
    messages: Annotated[list | None, InjectedState("messages")] = None,
    workspace: Annotated[str, InjectedState("workspace")] = None,
    task_id: Annotated[str, InjectedState("task_id")] = None,
) -> tuple[str, dict]:
    """对已读过的文件做精确文本替换；old_string 默认要求唯一命中，空 new_string 表示删除。

    交付物（非 scratch/）的编辑会请用户确认，编辑前仍需先 read_file。
    """
    if not text_target(filename):
        return "该格式须由 run_python 生成或修改，不能写入纯文本。", {}
    path = resolve(task_root(workspace, task_id), filename)
    if not path.is_file():
        return f"（文件不存在：{filename}——先 write_file 建好该文件，再编辑）", {}
    rel = Path(filename).as_posix()
    version = None
    for msg in reversed(messages or []):
        if not isinstance(msg, ToolMessage) or msg.status != "success" or msg.name not in {"read_file", "write_file", "append_file", "edit_file"}:
            continue
        if isinstance(msg.artifact, dict) and msg.artifact.get("rel_path") == rel:
            if not msg.artifact.get("verification", {}).get("issues"):
                version = msg.artifact.get("sha256")
            break
    if not version:
        return f"（编辑前需要先确认文件内容：请先 read_file 读取 {path.name}，再调用 edit_file）", {}

    with lock_for(path):
        before = checked_digest(path)
        if before != version:
            return "文件在上次读取或写入后发生变化，请先 read_file 核对最新内容。", {}
        text = path.read_text(encoding="utf-8")
        count = text.count(old_string)
        if not old_string or count == 0:
            return (f"（未找到可替换的原文：{old_string[:50]!r}——先 read_file 看清原文（含空白与缩进），再照抄为 old_string）"), {}
        if not replace_all and count > 1:
            return (f"（原文出现 {count} 次不唯一——加长 old_string 让它唯一，或置 replace_all=true 全部替换）"), {}
        new_text = text.replace(old_string, new_string) if replace_all else text.replace(old_string, new_string, 1)
        # 「临时文件 + os.replace」原子落盘
        _replace_text(path, new_text)
        result = receipt(task_root(workspace, task_id), path, before)
        verify_content(result, hashlib.sha256(new_text.encode()).hexdigest(), new_text)
        # 替换后上下文确认（用于模型自查改动是否符合预期）
        idx = new_text.find(new_string) if new_string else 0
        context = new_text[max(0, idx - 60) : idx + len(new_string) + 120]

    logger.info(f"edit_file: {filename} 替换 {count} 处")
    # 回显的上下文是文件正文（可能含从外部来源抄入的文本）：包边界；「已替换 N 处」是 app 自写
    return f"已替换 {count} 处\n上下文: …{wrap_untrusted(context, '文件')}…", result


@receipt_tool
async def list_files(
    workspace: Annotated[str, InjectedState("workspace")] = None,
    task_id: Annotated[str, InjectedState("task_id")] = None,
) -> tuple[str, dict]:
    """查或改已有资料前先定位：列出本任务文件目录内已生成的全部文件。

    Returns:
        相对路径 + 字节数清单；目录或目录内无文件时返回「尚未生成任何文件」。
    """
    root = task_root(workspace, task_id)
    if not root.is_dir():
        return "（尚未生成任何文件）", {"type": "list_files", "empty": True, "count": 0}

    items = sorted(
        p for p in root.rglob("*") if p.is_file() and not p.is_symlink() and not is_word_source(p.relative_to(root)) and not p.name.endswith(".tmp")
    )
    if not items:
        return "（尚未生成任何文件）", {"type": "list_files", "empty": True, "count": 0}

    lines = [f"- {p.relative_to(root).as_posix()}（{p.stat().st_size} 字节）" for p in items]
    logger.info(f"list_files: {len(items)} 个文件")
    return "\n".join(lines), {"type": "list_files", "count": len(items)}
