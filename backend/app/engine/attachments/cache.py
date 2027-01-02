"""会话附件首次使用时解析，按不可变的上传目录复用结果。"""

import asyncio
import json
from pathlib import Path
from typing import Any

from app.engine.attachments.media import EXTRA_SUFFIXES, parse_extra
from app.engine.attachments.paths import local_path
from app.engine.config import attachment_config
from app.engine.core import logger
from app.engine.ingestion.service import parse_attachment_file

_META_NAME = "meta.json"
_tasks: dict[Path, asyncio.Task] = {}


def _write_meta(root: Path, meta: dict[str, Any], *, create: bool = False) -> bool:
    """原子写 meta.json；更新时不重建目录，避免删除后又被解析任务写回来。"""
    if not root.is_dir():
        if not create:
            return False
        root.mkdir(parents=True, exist_ok=True)
    target = root / _META_NAME
    tmp = root / f".{_META_NAME}.tmp"
    stored = dict(meta)
    for key in ("source_path", "ir_path"):
        if stored.get(key):
            stored[key] = Path(stored[key]).relative_to(root).as_posix()
    tmp.write_text(json.dumps(stored, ensure_ascii=False, indent=2), encoding="utf-8")
    tmp.replace(target)
    return True


def _read_meta(root: Path) -> dict[str, Any] | None:
    try:
        meta = json.loads((root / _META_NAME).read_text(encoding="utf-8"))
        for key in ("source_path", "ir_path"):
            if not meta.get(key):
                continue
            path = Path(meta[key])
            if path.is_absolute():
                # 旧版绝对路径按附件 ID 后的尾部重定位，兼容迁移与分叉。
                index = path.parts.index(root.name)
                path = Path(*path.parts[index + 1:])
            meta[key] = str(local_path(root, str(path)))
        return meta
    except (OSError, ValueError, TypeError, AttributeError):
        return None


def _page_count(document: Any) -> int | None:
    """从 IR blocks 的 page_idx 推页数；没有页码的格式返回 None。"""
    pages = [block.page_idx for block in document.blocks if block.page_idx is not None]
    return max(pages) + 1 if pages else None


async def _parse_and_update(root: Path, source: Path, meta: dict[str, Any]) -> dict:
    """首次解析：写 IR 回 meta；失败保留原文件与错误，供用户重试/删除。"""
    try:
        if source.suffix.lower() in EXTRA_SUFFIXES:
            async with asyncio.timeout(attachment_config.parse_timeout_seconds):
                document, ir_path = await parse_extra(source, root / "work")
        else:
            document, ir_path = await parse_attachment_file(source, work_dir=root / "work", upload_dir=root)
        meta.update(
            status="ready",
            pages=_page_count(document),
            ir_path=str(ir_path),
            error=None,
        )
        logger.info(f"附件解析完成: {meta['attachment_id']} {source.name} → {ir_path}")
    except Exception as exc:
        logger.warning(f"附件解析失败: {meta.get('attachment_id')} {source.name}: {exc}")
        meta.update(status="failed", error=str(exc).replace(str(root), "附件")[:500])
    if not _write_meta(root, meta):
        logger.info(f"附件已删除，丢弃解析结果: {meta.get('attachment_id')}")
        raise FileNotFoundError("附件已删除")
    return meta


def cancel_parse(root: Path) -> None:
    if task := _tasks.get(root):
        task.cancel()


async def ensure_parsed(ref: dict) -> dict:
    source = Path(ref["source_path"])
    root = source.parent
    meta = _read_meta(root)
    if not meta or meta["attachment_id"] != ref["attachment_id"] or not source.is_file():
        raise FileNotFoundError("附件已删除")
    if meta.get("ir_path") and Path(meta["ir_path"]).is_file():
        return meta
    task = _tasks.get(root)
    if task is None or task.done():
        task = asyncio.create_task(_parse_and_update(root, source, meta))
        _tasks[root] = task
        task.add_done_callback(lambda done: _tasks.pop(root, None) if _tasks.get(root) is done else None)
    try:
        return await asyncio.shield(task)
    except asyncio.CancelledError:
        if task.cancelled():
            raise FileNotFoundError("附件已删除") from None
        raise
