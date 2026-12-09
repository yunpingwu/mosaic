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
from datetime import UTC, datetime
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

# 后台解析任务强引用：避免事件循环只持弱引用导致任务被回收
_parse_tasks: set[asyncio.Task] = set()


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


def _write_meta(root: Path, meta: dict[str, Any]) -> None:
    """原子写 meta.json：解析任务与列表接口并发读时不会看到半截 JSON。"""
    root.mkdir(parents=True, exist_ok=True)
    target = root / _META_NAME
    tmp = root / f".{_META_NAME}.tmp"
    tmp.write_text(json.dumps(meta, ensure_ascii=False, indent=2), encoding="utf-8")
    tmp.replace(target)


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
    _write_meta(root, meta)


def _track(task: asyncio.Task) -> None:
    """持有后台任务引用，完成后自动移除。"""
    _parse_tasks.add(task)
    task.add_done_callback(_parse_tasks.discard)


async def create_attachment(
    user_id: int,
    session_id: str | None,
    upload: UploadFile,
) -> tuple[str, dict[str, Any]]:
    """保存上传文件并启动后台解析，返回 ``(session_id, meta)``。"""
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
    _write_meta(root, meta)
    _track(asyncio.create_task(_parse_and_update(root, source, meta)))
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
        if meta is not None:
            items.append(meta)
    items.sort(key=lambda item: item.get("created_at") or "", reverse=True)
    return items


def delete_attachment(user_id: int, session_id: str, attachment_id: str) -> None:
    """删除附件目录（幂等）；后台解析任务若仍在跑，写 meta 会失败但不影响删除。"""
    root = _attachment_dir(user_id, session_id, attachment_id)
    shutil.rmtree(root, ignore_errors=True)


__all__ = [
    "AttachmentError",
    "create_attachment",
    "delete_attachment",
    "list_attachments",
]
