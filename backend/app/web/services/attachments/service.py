"""会话附件：落盘、后台解析、列表与删除。

附件只属于当前用户/会话，不自动进知识库；解析复用摄入 IR，后台完成，聊天不被大文件
阻塞。元数据落在附件目录的 meta.json，避免 Phase 1 引入新表；后续可平移到 PG。
"""

from __future__ import annotations

import asyncio
import json
import re
import shutil
import uuid
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any

from fastapi import UploadFile

from app.engine.config import attachment_config
from app.engine.core import logger
from app.engine.core.paths import CHAT_UPLOAD_ROOT
from app.engine.ingestion.service import parse_attachment_file
from app.engine.ingestion.utils.formats import SUPPORTED_SUFFIXES

_CHUNK_BYTES = 1024 * 1024
_SESSION_RE = re.compile(r"^[A-Za-z0-9_-]{1,64}$")
_ATTACHMENT_RE = re.compile(r"^att_[0-9a-f]{16}$")
_META_NAME = "meta.json"

# 后台解析任务强引用：按 attachment_id 持有，删除附件时可 cancel
_parse_tasks: dict[str, asyncio.Task] = {}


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


def _write_meta(root: Path, meta: dict[str, Any], *, create: bool = False) -> bool:
    """原子写 meta.json；更新时不重建目录，避免删除后又被解析任务写回来。"""
    if not root.is_dir():
        if not create:
            return False
        root.mkdir(parents=True, exist_ok=True)
    target = root / _META_NAME
    tmp = root / f".{_META_NAME}.tmp"
    tmp.write_text(json.dumps(meta, ensure_ascii=False, indent=2), encoding="utf-8")
    tmp.replace(target)
    return True


def _read_meta(root: Path) -> dict[str, Any] | None:
    try:
        return json.loads((root / _META_NAME).read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError):
        return None


def _page_count(document: Any) -> int | None:
    """从 IR blocks 的 page_idx 推页数；没有页码的格式返回 None。"""
    pages = [block.page_idx for block in document.blocks if block.page_idx is not None]
    return max(pages) + 1 if pages else None


async def _parse_and_update(root: Path, source: Path, meta: dict[str, Any]) -> None:
    """后台解析：写 IR 回 meta；失败保留原文件与错误，供用户重试/删除。"""
    try:
        document, ir_path = await parse_attachment_file(
            source,
            work_dir=root / "work",
            upload_dir=root,
        )
        meta.update(
            status="ready",
            pages=_page_count(document),
            ir_path=str(ir_path),
            error=None,
        )
        logger.info(f"附件解析完成: {meta['attachment_id']} {source.name} → {ir_path}")
    except Exception as exc:
        logger.warning(f"附件解析失败: {meta.get('attachment_id')} {source.name}: {exc}")
        meta.update(status="failed", error=str(exc)[:500])
    if not _write_meta(root, meta):
        logger.info(f"附件已删除，丢弃解析结果: {meta.get('attachment_id')}")


def _track(attachment_id: str, task: asyncio.Task) -> None:
    """持有后台任务引用，完成后自动移除；删除附件时按 id cancel。"""
    _parse_tasks[attachment_id] = task
    task.add_done_callback(lambda _task: _parse_tasks.pop(attachment_id, None))


def _cancel_task(attachment_id: str) -> None:
    task = _parse_tasks.pop(attachment_id, None)
    if task is not None and not task.done():
        task.cancel()


async def create_attachment(
    user_id: int,
    session_id: str | None,
    upload: UploadFile,
) -> tuple[str, dict[str, Any]]:
    """保存上传文件并启动后台解析，返回 ``(session_id, meta)``。"""
    cleanup_expired()
    session_id = session_id or uuid.uuid4().hex
    session_root = _session_dir(user_id, session_id)
    existing = [path for path in session_root.iterdir() if path.is_dir()] if session_root.is_dir() else []
    if len(existing) >= attachment_config.max_files_per_session:
        raise AttachmentError(f"单会话最多 {attachment_config.max_files_per_session} 个附件")

    filename = Path(upload.filename or "file").name
    suffix = Path(filename).suffix.lower()
    if suffix not in SUPPORTED_SUFFIXES:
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
        "status": "parsing",
        "pages": None,
        "ir_path": None,
        "source_path": str(source),
        "error": None,
        "size": size,
        "created_at": datetime.now(UTC).isoformat(timespec="seconds"),
    }
    _write_meta(root, meta, create=True)
    _track(attachment_id, asyncio.create_task(_parse_and_update(root, source, meta)))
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
    _cancel_task(attachment_id)
    root = _attachment_dir(user_id, session_id, attachment_id)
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
            _cancel_task(child.name)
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
        meta.update(status="failed", error="服务重启，解析中断，请删除后重新上传")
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
        _cancel_task(str(meta.get("attachment_id") or item_root.name))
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
