"""任务内指定路径的变更凭证。候选内容与已落盘结果分开，未写入不产生凭证。"""

import hashlib
import os
import stat
import threading
from collections.abc import Iterable
from contextvars import ContextVar
from pathlib import Path
from tempfile import NamedTemporaryFile
from weakref import WeakValueDictionary

from langchain_core.messages import ToolMessage

from app.engine.assistant.workspace.paths import resolve, visible

# 仅持有正在使用或等待中的锁。编辑依据会话内的成功回执核对磁盘版本。
_locks: WeakValueDictionary[Path, threading.Lock] = WeakValueDictionary()
_locks_guard = threading.Lock()


def lock_for(path: Path) -> threading.Lock:
    """取该文件的进程内互斥锁（同进程内串行化同一文件的并发改写）。"""
    with _locks_guard:
        return _locks.setdefault(path, threading.Lock())


def digest(path: Path) -> str | None:
    state = file_hash(path)
    return state.hexdigest() if state else None


def file_hash(path: Path):
    if not path.exists():
        return None
    if not stat.S_ISREG(path.lstat().st_mode):
        raise ValueError("仅支持普通文件")
    with path.open("rb") as stream:
        return hashlib.file_digest(stream, "sha256")


# 图在执行已审批的写入时绑定目标和版本。任务并行时每个调用都有独立上下文。
approved_target: ContextVar[tuple[Path, str | None] | None] = ContextVar("approved_target", default=None)


class StaleApproval(Exception):
    """用户看到的文件已变化，本次写入没有执行。"""


def checked_digest(path: Path) -> str | None:
    """在持有目标文件锁时核对版本，None 代表审批时尚不存在。"""
    before = digest(path)
    check_approval(path, before)
    return before


def check_approval(path: Path, before: str | None) -> None:
    expected = approved_target.get()
    if expected is not None and expected != (path, before):
        raise StaleApproval


def receipt(root: Path, path: Path, before: str | None) -> dict:
    """内部文件也记录实际版本供防重和核对，只有 artifact 可交付。"""
    name = path.relative_to(root).as_posix()
    after = digest(resolve(root, name))
    if after is None:
        raise FileNotFoundError(name)
    change = "created" if before is None else "unchanged" if before == after else "modified"
    return {
        "type": "artifact" if visible(name) else "internal_write",
        "rel_path": name,
        "filename": path.name,
        "format": path.suffix[1:].lower(),
        "size": path.stat().st_size,
        "sha256": after,
        "change": change,
    }


def publish_new(root: Path, name: str, data: bytes) -> dict:
    """只发布已确认的新文件。用同盘硬链接拒绝并发覆盖，不暴露半写入文件。"""
    if not visible(name):
        raise ValueError("交付路径非法")
    dest = resolve(root, name)
    dest.parent.mkdir(parents=True, exist_ok=True)
    with NamedTemporaryFile(dir=dest.parent, suffix=".tmp") as tmp:
        tmp.write(data)
        tmp.flush()
        os.link(tmp.name, dest)
    return receipt(root, dest, None)


def verify_content(result: dict, expected: str, text: str | None = None) -> None:
    if "sha256" in result:
        match = result["sha256"] == expected
        evidence = {"checks": {"content_match": match}, "issues": [] if match else ["文件内容与预期写入不一致"]}
        if match and text is not None and result.get("type") == "artifact":
            evidence["summary"] = ["本次写入摘录：" + (text if len(text) <= 400 else text[:200] + "…" + text[-200:])]
        result["verification"] = evidence


def latest_appends(pairs: Iterable[tuple[dict, ToolMessage]]) -> dict[str, tuple[str, str]]:
    """每个文件仅保留本轮最后一次成功追加的内容和落盘版本。"""
    latest = {}
    for call, msg in pairs:
        if msg.name != "append_file" or msg.status != "success" or not isinstance(msg.artifact, dict):
            continue
        path, version = msg.artifact.get("rel_path"), msg.artifact.get("sha256")
        if path and version:
            latest[path] = (call["args"].get("content"), version)
    return latest
