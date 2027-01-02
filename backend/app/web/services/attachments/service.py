"""会话附件上传、列表、分叉与删除。"""

from __future__ import annotations

import re
import shutil
import uuid
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any

from fastapi import UploadFile

from app.engine.attachments.cache import _META_NAME, _read_meta, _write_meta, cancel_parse
from app.engine.attachments.media import EXTRA_SUFFIXES
from app.engine.config import attachment_config
from app.engine.core.paths import CHAT_UPLOAD_ROOT
from app.engine.ingestion.utils.formats import SUPPORTED_SUFFIXES

_CHUNK_BYTES = 1024 * 1024
_SESSION_RE = re.compile(r"^[A-Za-z0-9_-]{1,64}$")
_ATTACHMENT_RE = re.compile(r"^att_[0-9a-f]{16}$")


class AttachmentError(ValueError):
    """附件业务错误（客户端可修正），API 层映射成 400。"""


def _session_dir(user_id: int, session_id: str) -> Path:
    if not _SESSION_RE.fullmatch(session_id):
        raise AttachmentError("session_id 非法（只允许字母、数字、下划线和连字符）")
    return CHAT_UPLOAD_ROOT / str(int(user_id)) / session_id


def _attachment_dir(user_id: int, session_id: str, attachment_id: str) -> Path:
    if not _ATTACHMENT_RE.fullmatch(attachment_id):
        raise AttachmentError("attachment_id 非法")
    return _session_dir(user_id, session_id) / attachment_id


async def create_attachment(
    user_id: int,
    session_id: str | None,
    upload: UploadFile,
) -> tuple[str, dict[str, Any]]:
    """仅保存原件和清单，返回 ``(session_id, meta)``。"""
    cleanup_expired()
    session_id = session_id or uuid.uuid4().hex
    session_root = _session_dir(user_id, session_id)
    existing = [path for path in session_root.iterdir() if path.is_dir()] if session_root.is_dir() else []
    if len(existing) >= attachment_config.max_files_per_session:
        raise AttachmentError(f"单会话最多 {attachment_config.max_files_per_session} 个附件")

    filename = Path(upload.filename or "file").name
    suffix = Path(filename).suffix.lower()
    if suffix not in SUPPORTED_SUFFIXES | EXTRA_SUFFIXES:
        raise AttachmentError(f"暂不支持该文件格式: {suffix or '(无后缀)'}")

    attachment_id = f"att_{uuid.uuid4().hex[:16]}"
    root = session_root / attachment_id
    root.mkdir(parents=True, exist_ok=False)
    source = root / filename
    max_bytes = attachment_config.max_file_mb * 1024 * 1024
    size = 0
    try:
        with source.open("wb") as handle:
            while chunk := await upload.read(_CHUNK_BYTES):
                size += len(chunk)
                if size > max_bytes:
                    raise AttachmentError(f"单文件不能超过 {attachment_config.max_file_mb}MB")
                handle.write(chunk)
    except Exception:
        shutil.rmtree(root, ignore_errors=True)
        raise

    meta: dict[str, Any] = {
        "attachment_id": attachment_id,
        "session_id": session_id,
        "filename": filename,
        "kind": suffix.lstrip("."),
        "status": "uploaded",
        "pages": None,
        "ir_path": None,
        "source_path": str(source),
        "error": None,
        "size": size,
        "created_at": datetime.now(UTC).isoformat(timespec="seconds"),
    }
    _write_meta(root, meta, create=True)
    return session_id, meta


def list_attachments(user_id: int, session_id: str) -> list[dict[str, Any]]:
    """列出会话附件（按创建时间倒序）；目录不存在时返回空列表。"""
    session_root = _session_dir(user_id, session_id)
    if not session_root.is_dir():
        return []
    items: list[dict[str, Any]] = []
    for root in session_root.iterdir():
        if not root.is_dir() or not _ATTACHMENT_RE.fullmatch(root.name):
            continue
        meta = _read_meta(root)
        if meta is not None and not _is_expired(meta):
            items.append(meta)
    items.sort(key=lambda item: item.get("created_at") or "", reverse=True)
    return items


def delete_attachment(user_id: int, session_id: str, attachment_id: str) -> None:
    """删除附件目录（幂等）；解析任务仍在跑时先 cancel，避免写回 meta。"""
    root = _attachment_dir(user_id, session_id, attachment_id)
    cancel_parse(root)
    shutil.rmtree(root, ignore_errors=True)


def delete_session_attachments(user_id: int, session_id: str) -> None:
    """删除整个会话的附件目录（删会话时调用）；非法 session_id 直接忽略。"""
    try:
        session_root = _session_dir(user_id, session_id)
    except AttachmentError:
        return
    if not session_root.is_dir():
        return
    for child in session_root.iterdir():
        if child.is_dir() and _ATTACHMENT_RE.fullmatch(child.name):
            cancel_parse(child)
    shutil.rmtree(session_root, ignore_errors=True)


def clone_session_attachments(
    user_id: int,
    source_session_id: str,
    target_session_id: str,
) -> list[dict[str, Any]]:
    """分叉会话时把源会话附件复制到新会话，并改写 meta 里的绝对路径。

    不复制进行中的解析任务：目录照搬，状态保留；meta 的 source_path/ir_path 指向
    新会话副本，删掉源会话后新会话仍能继续用这些附件。
    """
    try:
        source = _session_dir(user_id, source_session_id)
        target = _session_dir(user_id, target_session_id)
    except AttachmentError:
        return []
    if not source.is_dir():
        return []
    target.mkdir(parents=True, exist_ok=True)
    old_prefix = str(source)
    new_prefix = str(target)
    for child in source.iterdir():
        if not child.is_dir() or not _ATTACHMENT_RE.fullmatch(child.name):
            continue
        dest = target / child.name
        if dest.exists():
            continue
        shutil.copytree(child, dest)
        meta = _read_meta(dest)
        if meta is None:
            continue
        for key in ("source_path", "ir_path"):
            value = meta.get(key)
            if isinstance(value, str):
                meta[key] = value.replace(old_prefix, new_prefix)
        meta["session_id"] = target_session_id
        _write_meta(dest, meta)
    return list_attachments(user_id, target_session_id)


def _meta_time(meta: dict[str, Any]) -> datetime | None:
    raw = meta.get("created_at")
    if not isinstance(raw, str):
        return None
    try:
        value = datetime.fromisoformat(raw)
    except ValueError:
        return None
    return value if value.tzinfo is not None else value.replace(tzinfo=UTC)


def _is_expired(meta: dict[str, Any], now: datetime | None = None) -> bool:
    created = _meta_time(meta)
    if created is None:
        return False
    cutoff = (now or datetime.now(UTC)) - timedelta(hours=attachment_config.ttl_hours)
    return created < cutoff


def recover_stale_parses() -> int:
    """进程重启后把卡在 parsing 的附件标失败：解析任务在进程内，重启即丢失。"""
    root = CHAT_UPLOAD_ROOT
    if not root.is_dir():
        return 0
    count = 0
    for meta_path in root.rglob(_META_NAME):
        item_root = meta_path.parent
        meta = _read_meta(item_root)
        if meta is None or meta.get("status") != "parsing":
            continue
        meta.update(status="failed", error="服务重启，读取时将重新解析")
        if _write_meta(item_root, meta):
            count += 1
    return count


def cleanup_expired(now: datetime | None = None) -> int:
    """清理超过 ATTACHMENT_TTL_HOURS 的附件；启动与每次上传时调用。"""
    root = CHAT_UPLOAD_ROOT
    if not root.is_dir():
        return 0
    count = 0
    for meta_path in list(root.rglob(_META_NAME)):
        item_root = meta_path.parent
        meta = _read_meta(item_root)
        if meta is None or not _is_expired(meta, now):
            continue
        cancel_parse(item_root)
        shutil.rmtree(item_root, ignore_errors=True)
        count += 1
    return count


__all__ = [
    "AttachmentError",
    "cleanup_expired",
    "create_attachment",
    "delete_attachment",
    "delete_session_attachments",
    "list_attachments",
    "recover_stale_parses",
]
