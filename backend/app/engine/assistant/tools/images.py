"""图片资产导入：把知识库/附件图片复制进任务 ``assets/``。

产物 renderer 只认任务内相对路径，不直接碰 MinIO 或附件目录；本工具是唯一入口，
只放行两种可信来源（``/kb-images/...`` 与 ``attachment:{id}:{asset_id}``），不抓任意 URL，
避免 SSRF 与越权读取。图片按内容 hash 命名，同一张图重复导入幂等。
"""

from __future__ import annotations

import asyncio
import hashlib
import io
import os
import re
import uuid
from pathlib import Path
from typing import Annotated

from langgraph.prebuilt import InjectedState
from PIL import Image, ImageOps

from app.engine.assistant.exporters.assets import ASSET_DIR
from app.engine.assistant.tools import files as file_tools
from app.engine.assistant.tools.attachments import resolve_attachment_asset
from app.engine.assistant.tools.receipts import receipt_tool
from app.engine.core import logger
from app.engine.infra import minio_client
from app.engine.trace import mark_tool

MAX_IMAGE_BYTES = 20 * 1024 * 1024
MAX_IMAGE_SIDE = 12000
# webp/tiff 在 PPT/DOCX 里兼容性差，统一转 PNG；其余格式原样保留
_CONVERT_TO_PNG = {".webp", ".tif", ".tiff"}
_KB_IMAGE_SOURCE_RE = re.compile(
    r"^/kb-images/(?P<kb_id>[A-Za-z0-9_-]{1,64})/(?P<doc_id>[0-9a-f]{16})/"
    r"(?P<filename>[0-9a-f]{16}\.(?:jpg|jpeg|png|gif|webp|bmp|tif|tiff))$"
)
_ATTACHMENT_SOURCE_RE = re.compile(r"^attachment:([^:\s]+):([^:\s]+)$")


def _read_kb_object(object_key: str, max_bytes: int) -> tuple[bytes | None, bool]:
    """从 MinIO 读单个对象（最多 max_bytes+1 字节判断超限）；不存在返回 None。"""
    obj = minio_client.open_object(object_key)
    if obj is None:
        return None, False
    try:
        data = obj.read(max_bytes + 1)
    finally:
        close = getattr(obj, "close", None)
        if close is not None:
            close()
        release = getattr(obj, "release_conn", None)
        if release is not None:
            release()
    if len(data) > max_bytes:
        return None, True
    return data, False


def _prepare_image(data: bytes, suffix: str) -> tuple[bytes, str, int, int]:
    """校验图片并返回 ``(最终字节, 后缀, 宽, 高)``；webp/tiff 转 PNG。"""
    try:
        with Image.open(io.BytesIO(data)) as probe:
            width, height = probe.size
            probe.verify()
    except Exception as exc:
        raise ValueError(f"不是有效的图片文件（{exc}）") from exc
    if width <= 0 or height <= 0:
        raise ValueError("图片尺寸非法")
    if width > MAX_IMAGE_SIDE or height > MAX_IMAGE_SIDE:
        raise ValueError(f"图片尺寸过大（{width}×{height}，单边最多 {MAX_IMAGE_SIDE} 像素）")
    if suffix not in _CONVERT_TO_PNG:
        return data, suffix, width, height
    with Image.open(io.BytesIO(data)) as image:
        image.seek(0)
        image = ImageOps.exif_transpose(image)
        if image.mode in ("RGBA", "LA", "P"):
            image = image.convert("RGBA")
        else:
            image = image.convert("RGB")
        out = io.BytesIO()
        image.save(out, format="PNG")
    return out.getvalue(), ".png", width, height


def _write_asset(root: Path, data: bytes, suffix: str) -> Path:
    """原子写入任务 assets/，文件名取内容 hash（同内容幂等复用）。"""
    assets_dir = root / ASSET_DIR
    assets_dir.mkdir(parents=True, exist_ok=True)
    target = assets_dir / f"img_{hashlib.sha1(data).hexdigest()[:12]}{suffix}"
    if target.is_file():
        return target
    tmp = assets_dir / f".{target.name}.{uuid.uuid4().hex[:8]}.tmp"
    try:
        tmp.write_bytes(data)
        os.replace(tmp, target)
    finally:
        tmp.unlink(missing_ok=True)
    return target


def _kb_source_error(raw: str) -> str:
    return (
        "（知识库图片地址格式应为 /kb-images/{kb_id}/{doc_id}/{filename}，"
        f"请原样使用 knowledge_search 结果里的图片链接：{raw!r}）"
    )


@receipt_tool
async def image_import(
    source: str,
    attachments: Annotated[list[dict] | None, InjectedState("attachments")] = None,
    kb_catalog: Annotated[list[dict] | None, InjectedState("kb_catalog")] = None,
    workspace: Annotated[str | None, InjectedState("workspace")] = None,
    task_id: Annotated[str | None, InjectedState("task_id")] = None,
) -> tuple[str, dict]:
    """导入知识库或附件里的图片到任务 assets/，返回相对路径供 deck/document 引用。

    只接受两种 source：
    - ``/kb-images/{kb_id}/{doc_id}/{filename}``：knowledge_search 结果里的图片地址
      （kb_id 必须在你可访问的知识库目录中）；
    - ``attachment:{attachment_id}:{asset_id}``：附件里的图片，asset_id 见
      attachment_read 输出的 ``（asset=img_xxx）``。
    不抓取任意 URL。返回的 ``assets/img_xxx.png`` 填进 deck_create 的 image/
    image_text 页，或 document_create 的 image 块。
    """
    raw = (source or "").strip()
    if raw.startswith("/kb-images/"):
        match = _KB_IMAGE_SOURCE_RE.fullmatch(raw)
        if match is None:
            return _kb_source_error(raw), {}
        kb_id, doc_id, filename = match.group("kb_id"), match.group("doc_id"), match.group("filename")
        allowed = {str(entry.get("kb_id")) for entry in (kb_catalog or []) if entry.get("kb_id")}
        if kb_id not in allowed:
            return f"（无权导入该知识库图片：{kb_id} 不在你的知识库目录中，请用 knowledge_list 确认可访问的库）", {}
        # 与 ingestion/utils/images.py 的 build_kb_image_key 保持同一布局（分层约束禁 assistant→ingestion）
        object_key = f"kb/{kb_id}/{doc_id}/images/{filename}"
        data, oversize = await asyncio.to_thread(_read_kb_object, object_key, MAX_IMAGE_BYTES)
        if oversize:
            return "（知识库图片超过 20MB，无法导入）", {}
        if data is None:
            return f"（知识库图片不存在：{raw}，请确认图片仍在原知识库中）", {}
        suffix = Path(filename).suffix.lower()
        origin = "知识库图片"
    elif raw.startswith("attachment:"):
        match = _ATTACHMENT_SOURCE_RE.fullmatch(raw)
        if match is None:
            return "（附件图片 source 格式应为 attachment:{attachment_id}:{asset_id}，asset_id 见 attachment_read 输出的 asset=...）", {}
        attachment_id, asset_id = match.groups()
        path, error = resolve_attachment_asset(attachment_id, asset_id, attachments)
        if error or path is None:
            return error or "（附件图片不可用）", {}
        try:
            size = path.stat().st_size
        except OSError as exc:
            return f"（附件图片读取失败：{exc}）", {}
        if size > MAX_IMAGE_BYTES:
            return "（附件图片超过 20MB，无法导入）", {}
        try:
            data = await asyncio.to_thread(path.read_bytes)
        except OSError as exc:
            return f"（附件图片读取失败：{exc}）", {}
        suffix = path.suffix.lower()
        origin = "附件图片"
    else:
        return "（不支持的图片 source：只接受 /kb-images/{kb_id}/{doc_id}/{filename} 或 attachment:{attachment_id}:{asset_id}，不抓取任意 URL）", {}

    try:
        final_bytes, final_suffix, width, height = await asyncio.to_thread(_prepare_image, data, suffix)
    except ValueError as exc:
        return f"（图片无法导入：{exc}）", {}
    try:
        root = file_tools._sandbox_root(workspace, task_id)
    except ValueError as exc:
        return f"（无法写入任务目录：{exc}）", {}
    try:
        target = await asyncio.to_thread(_write_asset, root, final_bytes, final_suffix)
    except OSError as exc:
        return f"（图片保存失败：{exc}）", {}

    rel_path = target.relative_to(root).as_posix()
    converted = "，已转为 PNG" if final_suffix != suffix else ""
    mark_tool(image=rel_path, origin=origin)
    logger.info(f"image_import: {raw} → {rel_path}（{width}×{height}, {len(final_bytes)} 字节）")
    return (
        f"已导入{origin}：{rel_path}（{width}×{height}，{len(final_bytes)} 字节{converted}）。"
        f"在 deck_create 的 image/image_text 页或 document_create 的 image 块里，把 image 填为 {rel_path}。"
    ), {"type": "image_import", "rel_path": rel_path, "width": width, "height": height, "size": len(final_bytes)}


__all__ = ["MAX_IMAGE_BYTES", "image_import"]
