"""产物图片资产：解析任务内相对图片路径。

``image_import`` 把知识库/附件图片复制进任务目录 ``assets/``；renderer 只认
任务内相对路径，不直接读 MinIO 或附件目录，避免越权和路径逃逸。
"""

from __future__ import annotations

from pathlib import Path

from app.engine.assistant.exporters.errors import ExportError

ASSET_DIR = "assets"
_IMAGE_SUFFIXES = {".png", ".jpg", ".jpeg", ".gif", ".webp", ".bmp", ".tif", ".tiff"}


def resolve_asset(asset_root: Path | None, rel_path: str) -> Path:
    """把任务内相对图片路径解析成绝对路径；越界/缺失/非图片都抛 ExportError。"""
    if not rel_path:
        raise ExportError("图片路径为空（先用 image_import 导入）")
    if asset_root is None:
        raise ExportError("未提供任务目录，无法解析图片")
    root = asset_root.resolve()
    if Path(rel_path).is_absolute():
        raise ExportError(f"图片路径必须是任务内相对路径: {rel_path!r}")
    target = root
    for part in Path(rel_path).parts:
        if part in ("", ".", ".."):
            raise ExportError(f"图片路径非法: {rel_path!r}")
        target = (target / part).resolve(strict=False)
        if target != root and not target.is_relative_to(root):
            raise ExportError(f"图片路径越出任务目录: {rel_path!r}")
    if target.suffix.lower() not in _IMAGE_SUFFIXES:
        raise ExportError(f"不是支持的图片格式: {rel_path!r}")
    if not target.is_file():
        raise ExportError(f"图片不存在: {rel_path!r}（先调用 image_import 导入）")
    return target


__all__ = ["ASSET_DIR", "resolve_asset"]
