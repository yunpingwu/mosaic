"""线程消息归档：压缩时把旧消息移出 checkpoint 前的冷存储。

按 ``{user_id}/{session_id}.jsonl`` 追加，一行一批消息；回显时与当前 state 合并。
只存消息 JSON，不参与模型调用；写入失败由调用方决定是否放弃删除（宁可不压缩，
也不能删掉历史却回显不出来）。
"""

from __future__ import annotations

import hashlib
import json
import re
import threading
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

from langchain_core.messages import BaseMessage, messages_from_dict, messages_to_dict

from app.engine.core import logger
from app.engine.core.message_sources import is_summary_message
from app.engine.core.paths import THREAD_ARCHIVE_ROOT

ARCHIVE_ROOT = THREAD_ARCHIVE_ROOT
_WRITE_LOCK = threading.Lock()
_SAFE_RE = re.compile(r"^[A-Za-z0-9_-]{1,64}$")


def _archive_path(user_id: int | str, session_id: str) -> Path:
    if not _SAFE_RE.fullmatch(session_id):
        raise ValueError(f"session_id 非法: {session_id!r}")
    user = str(int(user_id))
    path = ARCHIVE_ROOT / user / f"{session_id}.jsonl"
    if path.parent.is_symlink() or path.is_symlink():
        raise ValueError("归档路径非法")
    return path


def append_messages(user_id: int | str, session_id: str, messages: list[BaseMessage]) -> int:
    """追加一批消息到线程归档；返回实际写入条数（回顾消息不进归档）。"""
    records = [message for message in messages if not is_summary_message(message)]
    if not records:
        return 0
    path = _archive_path(user_id, session_id)
    payload = {
        "ts": datetime.now(UTC).isoformat(timespec="seconds"),
        "messages": messages_to_dict(records),
    }
    with _WRITE_LOCK:
        path.parent.mkdir(parents=True, exist_ok=True)
        with path.open("a", encoding="utf-8") as handle:
            handle.write(json.dumps(payload, ensure_ascii=False) + "\n")
    return len(records)


def load_messages(user_id: int | str, session_id: str) -> list[BaseMessage]:
    """按写入顺序读回线程归档；文件不存在返回空列表，坏行跳过。"""
    try:
        path = _archive_path(user_id, session_id)
    except ValueError:
        return []
    if not path.is_file():
        return []
    messages: list[BaseMessage] = []
    with path.open("r", encoding="utf-8") as handle:
        for line in handle:
            line = line.strip()
            if not line:
                continue
            try:
                payload: dict[str, Any] = json.loads(line)
                messages.extend(messages_from_dict(payload.get("messages") or []))
            except Exception as exc:
                logger.warning(f"线程归档坏行已跳过({path}): {exc}")
    return messages


def delete_archive(user_id: int | str, session_id: str) -> None:
    """删除线程归档（幂等）；删除会话时与 checkpoint 一起清理。"""
    try:
        path = _archive_path(user_id, session_id)
    except ValueError:
        return
    path.unlink(missing_ok=True)


def archive_digest(user_id: int | str, session_id: str) -> str:
    """归档文件指纹（排查/测试用）；不存在返回空串。"""
    try:
        path = _archive_path(user_id, session_id)
    except ValueError:
        return ""
    if not path.is_file():
        return ""
    return hashlib.sha1(path.read_bytes()).hexdigest()


__all__ = [
    "ARCHIVE_ROOT",
    "append_messages",
    "archive_digest",
    "delete_archive",
    "load_messages",
]
