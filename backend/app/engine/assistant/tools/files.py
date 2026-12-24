"""文件工具：在 ``MATERIAL_ROOT/{workspace}/{task_id}/`` 沙箱内读写、修改文本文件。

拒绝绝对路径、``..`` 与 symlink 逃逸；模型可自愈的错误返回一句指引，真故障才抛异常。
"""

from __future__ import annotations

import hashlib
import os
import threading
from pathlib import Path
from tempfile import NamedTemporaryFile
from typing import Annotated

from langgraph.prebuilt import InjectedState

from app.engine.assistant.tools.receipts import receipt_tool, turn_receipts
from app.engine.assistant.verification import verify_text
from app.engine.assistant.workspace.changes import digest, file_hash, receipt, resolve, task_root
from app.engine.core import logger
from app.engine.core.paths import MATERIAL_ROOT, is_word_source
from app.engine.core.safety import wrap_untrusted

# 读文件每页行数（对齐 SWE-agent 文件查看器每次约 100 行的分页策略）
READ_PAGE_LINES = 100

# 本进程内「已知内容」的文件集合：read_file 读过 / write_file·append_file 刚写过
# （edit 前置校验；进程内单写者场景足够）
_known_files: set[Path] = set()

# 追加/编辑的每文件锁（同进程内串行化同一文件的并发改写）
_locks: dict[Path, threading.Lock] = {}
_locks_guard = threading.Lock()


def _sandbox_root(workspace: str | None, task_id: str | None) -> Path:
    return task_root(MATERIAL_ROOT, workspace, task_id)


def _resolve(workspace: str | None, task_id: str | None, filename: str) -> Path:
    return resolve(_sandbox_root(workspace, task_id), filename)


def _replace_text(path: Path, content: str) -> None:
    with NamedTemporaryFile(dir=path.parent, suffix=".tmp", delete_on_close=False) as tmp:
        tmp.write(content.encode("utf-8"))
        tmp.close()
        os.replace(tmp.name, path)


def _lock_for(path: Path) -> threading.Lock:
    """取该文件的进程内互斥锁（同进程内串行化同一文件的并发改写）。"""
    with _locks_guard:
        return _locks.setdefault(path, threading.Lock())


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
    path = _resolve(workspace, task_id, filename)
    path.parent.mkdir(parents=True, exist_ok=True)
    # 「临时文件 + os.replace」原子落盘（同目录保证同文件系统 rename）
    with _lock_for(path):
        before = digest(path)
        _replace_text(path, content)
        result = receipt(_sandbox_root(workspace, task_id), path, before) or {"type": "internal_write"}
        verify_text(result, hashlib.sha256(content.encode()).hexdigest(), content)
    size = result.get("size") if "size" in result else path.stat().st_size
    logger.info(f"write_file: {path}（{size} 字节）")
    _known_files.add(path)  # 内容为本助手所写，视为已知，edit 可免 read 直接改
    if result.get("change") == "unchanged":
        return f"内容未变化 {filename}（{size} 字节）", result
    return f"已写入 {filename}（{size} 字节）", result


def last_append_digest(messages: list, filename: str, content: str) -> str | None:
    """只比较本轮同一路径最近一次成功追加，失败不消耗重试机会。"""
    previous = None
    for call, msg in turn_receipts(messages):
        if msg.name != "append_file" or msg.status != "success":
            continue
        if isinstance(msg.artifact, dict) and msg.artifact.get("rel_path") == filename:
            previous = msg.artifact.get("sha256") if call["args"].get("content") == content else None
    return previous


@receipt_tool
async def append_file(
    filename: str,
    content: str,
    workspace: Annotated[str, InjectedState("workspace")] = None,
    task_id: Annotated[str, InjectedState("task_id")] = None,
    messages: Annotated[list | None, InjectedState("messages")] = None,
) -> tuple[str, dict]:
    """向已创建的文本文件末尾追加内容，长文档分段写入时用；中间稿放 scratch/。"""
    path = _resolve(workspace, task_id, filename)
    if not path.is_file():
        return f"（文件不存在：{filename}——先 write_file 建好这个文件，再 append_file 续写）", {}
    rel = Path(filename).as_posix()
    previous = last_append_digest(messages or [], rel, content)
    with _lock_for(path):
        expected = file_hash(path)
        if expected is None:
            return "文件已不存在，未追加", {}
        before = expected.hexdigest()
        if previous and before == previous:
            return "相同内容已成功追加且文件未变化，本次未重复写入。", {}
        expected.update(content.encode())
        with path.open("a", encoding="utf-8", newline="") as fh:
            fh.write(content)
        result = receipt(_sandbox_root(workspace, task_id), path, before) or {
            "type": "internal_write", "rel_path": rel, "sha256": digest(path),
        }
        verify_text(result, expected.hexdigest(), content)
    logger.info(f"append_file: {filename} +{len(content)} 字符")
    _known_files.add(path)  # 追加内容为本助手所写，同样视为已知
    return f"已向 {filename} 追加 {len(content)} 字符（现 {path.stat().st_size} 字节）", result


@receipt_tool
async def read_file(
    filename: str,
    offset: int = 1,
    limit: int = READ_PAGE_LINES,
    workspace: Annotated[str, InjectedState("workspace")] = None,
    task_id: Annotated[str, InjectedState("task_id")] = None,
) -> tuple[str, dict]:
    """按行范围分页读取沙箱内文件（写前检查、续写定位、edit 前必读）。"""
    path = _resolve(workspace, task_id, filename)
    if not path.is_file():
        return f"（文件不存在：{filename}——先用 list_files 看本任务已有哪些文件，或按用户要求新建）", {}

    try:
        raw = path.read_bytes()
        lines = raw.decode("utf-8").splitlines()
    except UnicodeDecodeError:
        return "该文件不是 UTF-8 文本，请使用对应格式的读取工具。", {}
    total = len(lines)
    if offset < 1 or offset > total:
        return f"（行号越界：{filename} 共 {total} 行，offset 应在 1~{total}）", {}

    if limit <= 0:
        return "limit 必须大于 0", {}
    _known_files.add(path)
    page = lines[offset - 1 : offset - 1 + limit]
    numbered = "\n".join(f"{offset + i:>5} | {line}" for i, line in enumerate(page))
    last = offset + len(page) - 1
    marker = f"[{filename} 共 {total} 行，显示 {offset}-{last} 行]"
    # marker 行里的 filename 也是模型给的，连同正文一起进边界，不留在边界外显得「可信」
    return wrap_untrusted(f"{marker}\n{numbered}", "文件"), {
        "type": "file_read", "rel_path": Path(filename).as_posix(), "sha256": hashlib.sha256(raw).hexdigest(),
        "total_lines": total, "start_line": offset, "end_line": last,
    }


@receipt_tool
async def edit_file(
    filename: str,
    old_string: str,
    new_string: str,
    replace_all: bool = False,
    workspace: Annotated[str, InjectedState("workspace")] = None,
    task_id: Annotated[str, InjectedState("task_id")] = None,
) -> tuple[str, dict]:
    """对已读过的文件做精确文本替换；old_string 默认要求唯一命中，空 new_string 表示删除。

    交付物（非 scratch/）的编辑会请用户确认，编辑前仍需先 read_file。
    """
    path = _resolve(workspace, task_id, filename)
    if not path.is_file():
        return f"（文件不存在：{filename}——先 write_file 建好该文件，再编辑）", {}
    if path not in _known_files:
        return f"（编辑前需要先确认文件内容：请先 read_file 读取 {path.name}，再调用 edit_file）", {}

    with _lock_for(path):
        before = digest(path)
        text = path.read_text(encoding="utf-8")
        count = text.count(old_string)
        if not old_string or count == 0:
            return (f"（未找到可替换的原文：{old_string[:50]!r}——先 read_file 看清原文（含空白与缩进），再照抄为 old_string）"), {}
        if not replace_all and count > 1:
            return (f"（原文出现 {count} 次不唯一——加长 old_string 让它唯一，或置 replace_all=true 全部替换）"), {}
        new_text = text.replace(old_string, new_string) if replace_all else text.replace(old_string, new_string, 1)
        # 「临时文件 + os.replace」原子落盘
        _replace_text(path, new_text)
        result = receipt(_sandbox_root(workspace, task_id), path, before) or {"type": "internal_write"}
        verify_text(result, hashlib.sha256(new_text.encode()).hexdigest(), new_text)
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
    root = _sandbox_root(workspace, task_id)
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
