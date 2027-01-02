"""只接受有权限的知识库与会话附件中的图片。"""

from __future__ import annotations

import asyncio
import hashlib
import io
import os
import re
import uuid
from pathlib import Path

from PIL import Image, ImageOps

from app.engine.assistant.tools.implementations.attachments import resolve_attachment_asset
from app.engine.assistant.workspace.paths import resolve, task_root
from app.engine.infra import minio_client

ASSET_DIR = "assets"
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
    assets_dir = resolve(root, ASSET_DIR)
    assets_dir.mkdir(parents=True, exist_ok=True)
    target = resolve(root, f"{ASSET_DIR}/img_{hashlib.sha1(data).hexdigest()[:12]}{suffix}")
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
    return f"（知识库图片地址格式应为 /kb-images/{{kb_id}}/{{doc_id}}/{{filename}}，请原样使用 knowledge_search 结果里的图片链接：{raw!r}）"


async def stage_image(
    source: str,
    attachments: list[dict] | None = None,
    kb_catalog: list[dict] | None = None,
    workspace: str | None = None,
    task_id: str | None = None,
) -> tuple[str, dict]:
    """将脚本指定的图片输入暂存至当前工作区。"""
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
    elif raw.startswith("attachment:"):
        match = _ATTACHMENT_SOURCE_RE.fullmatch(raw)
        if match is None:
            return "（附件图片 source 格式应为 attachment:{attachment_id}:{asset_id}，asset_id 见 attachment_read 输出的 asset=...）", {}
        attachment_id, asset_id = match.groups()
        path, error = await resolve_attachment_asset(attachment_id, asset_id, attachments)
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
    else:
        return "（不支持的图片 source：只接受 /kb-images/{kb_id}/{doc_id}/{filename} 或 attachment:{attachment_id}:{asset_id}，不抓取任意 URL）", {}

    try:
        final_bytes, final_suffix, width, height = await asyncio.to_thread(_prepare_image, data, suffix)
    except ValueError as exc:
        return f"（图片无法导入：{exc}）", {}
    try:
        root = task_root(workspace, task_id)
    except ValueError as exc:
        return f"（无法写入任务目录：{exc}）", {}
    try:
        target = await asyncio.to_thread(_write_asset, root, final_bytes, final_suffix)
    except (OSError, ValueError) as exc:
        return f"（图片保存失败：{exc}）", {}

    rel_path = target.relative_to(root).as_posix()
    return rel_path, {"rel_path": rel_path, "width": width, "height": height}
