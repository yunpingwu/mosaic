"""任务产物文件：列表、读取、预览描述与二进制流。

预览分三类：
- 文本 / CSV / XLSX：转成 JSON，前端按 kind 渲染；
- PDF / 图片：走 raw 接口，浏览器原生查看；
- Office：LibreOffice 转 PDF 后缓存，再走 preview.pdf；转换不可用时降级为下载。
"""

from __future__ import annotations

import asyncio
import csv
import hashlib
import io
import mimetypes
import os
import shutil
import tempfile
from datetime import date, datetime
from pathlib import Path
from urllib.parse import quote, urlencode

from openpyxl import load_workbook

from app.engine.assistant.exporters.errors import ExportError
from app.engine.assistant.exporters.office_pdf import to_pdf
from app.engine.core.paths import MATERIAL_ROOT, is_word_source
from app.web.exceptions.assistant import ArtifactPreviewUnavailable

# 内部工作目录不作为用户产物展示：scratch 是模型中间稿，tool_results 是大结果外溢缓存，
# assets 是 image_import 导入后被产物引用的中间图片
_INTERNAL_DIRS = {"scratch", "tool_results", "assets"}
_PREVIEW_DIR = ".previews"
_TEXT_LIMIT = 512_000
_TABLE_ROWS = 500
_TABLE_COLS = 30
_CELL_CHARS = 200
_SHEET_ROWS = 200
_SHEET_COLS = 30
_TEXT_SUFFIXES = {
    ".txt",
    ".log",
    ".json",
    ".xml",
    ".yaml",
    ".yml",
    ".py",
    ".js",
    ".ts",
    ".css",
    ".sh",
    ".ini",
    ".toml",
    ".sql",
}
_MARKDOWN_SUFFIXES = {".md", ".markdown"}
_IMAGE_SUFFIXES = {".png", ".jpg", ".jpeg", ".gif", ".webp"}
_OFFICE_SUFFIXES = {".docx", ".pptx", ".xlsx", ".doc", ".ppt", ".xls", ".odt", ".odp", ".ods"}
_INLINE_IMAGE_TYPES = {"image/png", "image/jpeg", "image/gif", "image/webp"}

# 预览转换限并发；同一内容哈希再 single-flight，避免重复转同一文件
_CONVERSION_SEMAPHORE = asyncio.Semaphore(2)
_CONVERSION_LOCKS: dict[str, asyncio.Lock] = {}


def _root(task_id: str, user_id: int) -> Path:
    """解析任务目录；task_id 必须是单段目录名，防止跳出当前用户。"""
    if not task_id or task_id in (".", "..") or "/" in task_id or "\\" in task_id:
        raise ValueError(f"task_id 非法: {task_id!r}")
    base = (MATERIAL_ROOT / f"u{int(user_id)}").resolve()
    root = (base / task_id).resolve()
    if root != base and not root.is_relative_to(base):
        raise ValueError(f"task_id 越出用户目录: {task_id!r}")
    return root


def _resolve(root: Path, path: str) -> Path:
    """路径防线：拒绝绝对路径 / `..` 逃逸 / symlink 逃逸（与 tools/files.py 同一策略）。"""
    if not path or "\x00" in path or Path(path).is_absolute():
        raise ValueError(f"文件名非法（须为非空相对路径）: {path!r}")
    target = root
    for part in Path(path).parts:
        if part in ("", ".", ".."):
            raise ValueError(f"非法路径片段: {path!r}")
        target = (target / part).resolve(strict=False)
        if is_word_source(Path(part)) or (target.is_relative_to(root) and is_word_source(target.relative_to(root))):
            raise ValueError("内部文档源文件不可直接访问")
        if target != root and not target.is_relative_to(root):
            raise ValueError(f"路径越出任务沙箱: {path!r}")
    if not target.is_file():
        raise FileNotFoundError(f"文件不存在: {path}")
    return target


def _content_hash(path: Path) -> str:
    with path.open("rb") as handle:
        return hashlib.file_digest(handle, "sha1").hexdigest()[:16]


def _raw_url(task_id: str, path: str, version: str, *, download: bool = False) -> str:
    params = {"task_id": task_id, "path": path, "v": version}
    if download:
        params["download"] = "1"
    return "/assistant/file/raw?" + urlencode(params)


def _pdf_url(task_id: str, path: str, version: str) -> str:
    return "/assistant/file/preview.pdf?" + urlencode(
        {"task_id": task_id, "path": path, "v": version}
    )


def _preview_root() -> Path:
    # 动态取 MATERIAL_ROOT：测试会 monkeypatch 它
    return MATERIAL_ROOT / _PREVIEW_DIR


def files(task_id: str, user_id: int) -> list[dict]:
    """列出某任务对用户可见的落盘文件（排除 scratch/tool_results 内部目录）。"""
    root = _root(task_id, user_id)
    if not root.is_dir():
        return []
    items: list[dict] = []
    for path in sorted(root.rglob("*")):
        if not path.is_file() or path.name.endswith(".tmp"):
            continue
        relative = path.relative_to(root)
        if path.is_symlink() or is_word_source(relative) or (relative.parts and relative.parts[0] in _INTERNAL_DIRS):
            continue
        items.append({"filename": path.name, "rel_path": relative.as_posix(), "size": path.stat().st_size})
    return items


def read_file(task_id: str, user_id: int, path: str) -> dict:
    """读取文本内容（兼容旧接口）；视觉预览走 ``preview_file``。"""
    target = _resolve(_root(task_id, user_id), path)
    return {"path": path, "content": target.read_text(encoding="utf-8")}


def raw_file(task_id: str, user_id: int, path: str, *, download: bool = False) -> dict:
    """返回 FileResponse 所需信息；只有 PDF/图片允许 inline，避免 HTML/SVG XSS。"""
    source = _resolve(_root(task_id, user_id), path)
    media_type = mimetypes.guess_type(source.name)[0] or "application/octet-stream"
    inline = not download and (media_type == "application/pdf" or media_type in _INLINE_IMAGE_TYPES)
    disposition = "inline" if inline else "attachment"
    headers = {
        "Content-Disposition": f"{disposition}; filename*=UTF-8''{quote(source.name, safe='')}",
        "X-Content-Type-Options": "nosniff",
        "Cache-Control": "private, max-age=3600",
    }
    return {"path": str(source), "media_type": media_type, "headers": headers}


def _text_content(source: Path) -> tuple[str, bool]:
    data = source.read_bytes()
    truncated = len(data) > _TEXT_LIMIT
    return data[:_TEXT_LIMIT].decode("utf-8-sig", errors="replace"), truncated


def _csv_rows(source: Path) -> tuple[list[list[str]], bool]:
    text, truncated = _text_content(source)
    rows: list[list[str]] = []
    for index, row in enumerate(csv.reader(io.StringIO(text))):
        if index >= _TABLE_ROWS:
            truncated = True
            break
        if len(row) > _TABLE_COLS:
            truncated = True
        rows.append([cell[:_CELL_CHARS] for cell in row[:_TABLE_COLS]])
    return rows, truncated


def _cell_text(value: object) -> str:
    if value is None:
        return ""
    if isinstance(value, datetime):
        text = value.strftime("%Y-%m-%d %H:%M") if (value.hour or value.minute) else value.strftime("%Y-%m-%d")
    elif isinstance(value, date):
        text = value.strftime("%Y-%m-%d")
    else:
        text = str(value).replace("\r\n", " ").replace("\n", " ").strip()
    return text[:_CELL_CHARS] + ("…" if len(text) > _CELL_CHARS else "")


def _sheet_rows(value_sheet, formula_sheet) -> tuple[list[list[str]], bool]:
    """合并 value/formula 两个视图：有缓存值用值，公式无缓存值时显示公式文本。

    生成的 XLSX 公式没有缓存值（openpyxl 不计算），只用 data_only=True 会看到空白；
    这里同时保留公式视图，让预览至少能显示 ``=SUM(...)``。
    """
    rows: list[list[str]] = []
    truncated = False
    value_rows = value_sheet.iter_rows(values_only=True)
    formula_rows = formula_sheet.iter_rows(values_only=True)
    for index, (value_row, formula_row) in enumerate(zip(value_rows, formula_rows, strict=False), start=1):
        if index > _SHEET_ROWS:
            truncated = True
            break
        if len(value_row) > _SHEET_COLS:
            truncated = True
        values: list[str] = []
        for value, formula in zip(value_row[:_SHEET_COLS], formula_row[:_SHEET_COLS], strict=False):
            if value is None and isinstance(formula, str) and formula.startswith("="):
                values.append(_cell_text(formula))
            else:
                values.append(_cell_text(value))
        if any(values):
            rows.append(values)
    if not rows:
        return [], truncated
    width = max(len(row) for row in rows)
    for row in rows:
        row.extend([""] * (width - len(row)))
    while width and all(not row[width - 1] for row in rows):
        width -= 1
    return [row[:width] for row in rows], truncated


def _read_sheets(source: Path) -> list[dict]:
    values = load_workbook(filename=str(source), read_only=True, data_only=True)
    formulas = load_workbook(filename=str(source), read_only=True, data_only=False)
    try:
        sheets: list[dict] = []
        for value_sheet, formula_sheet in zip(values.worksheets, formulas.worksheets, strict=True):
            rows, truncated = _sheet_rows(value_sheet, formula_sheet)
            if rows:
                sheets.append({"name": value_sheet.title, "rows": rows, "truncated": truncated})
        return sheets
    finally:
        values.close()
        formulas.close()


async def _ensure_pdf(task_id: str, user_id: int, source: Path, version: str) -> Path:
    """内容哈希命中的 PDF 缓存；未命中时串行转换并原子落位。"""
    cache_dir = _preview_root() / f"u{int(user_id)}" / task_id
    cache = cache_dir / f"{version}.pdf"
    if cache.is_file():
        return cache
    lock = _CONVERSION_LOCKS.setdefault(f"{int(user_id)}:{task_id}:{version}", asyncio.Lock())
    async with lock:
        if cache.is_file():
            return cache
        async with _CONVERSION_SEMAPHORE:
            cache_dir.mkdir(parents=True, exist_ok=True)
            tmp_dir = Path(tempfile.mkdtemp(prefix=".tmp-", dir=cache_dir))
            try:
                output = tmp_dir / "preview.pdf"
                await asyncio.to_thread(
                    to_pdf,
                    source,
                    output,
                    profile_dir=tmp_dir / "lo-profile",
                    timeout_seconds=90,
                )
                os.replace(output, cache)
            finally:
                shutil.rmtree(tmp_dir, ignore_errors=True)
    return cache


async def preview_file(task_id: str, user_id: int, path: str) -> dict:
    """根据文件类型返回前端可渲染的预览描述；不支持的格式降级为下载。"""
    source = _resolve(_root(task_id, user_id), path)
    suffix = source.suffix.lower()
    version = await asyncio.to_thread(_content_hash, source)
    download_url = _raw_url(task_id, path, version, download=True)

    if suffix in _MARKDOWN_SUFFIXES:
        content, truncated = await asyncio.to_thread(_text_content, source)
        return {"kind": "markdown", "content": content, "truncated": truncated, "download_url": download_url}
    if suffix in _TEXT_SUFFIXES:
        content, truncated = await asyncio.to_thread(_text_content, source)
        return {"kind": "text", "content": content, "truncated": truncated, "download_url": download_url}
    if suffix == ".csv":
        try:
            rows, truncated = await asyncio.to_thread(_csv_rows, source)
        except (csv.Error, OSError, UnicodeError) as exc:
            return {"kind": "download", "download_url": download_url, "reason": f"CSV 读取失败：{exc}"}
        return {"kind": "table", "rows": rows, "truncated": truncated, "download_url": download_url}
    if suffix in _IMAGE_SUFFIXES:
        return {
            "kind": "image",
            "url": _raw_url(task_id, path, version),
            "download_url": download_url,
        }
    if suffix == ".pdf":
        return {
            "kind": "pdf",
            "url": _raw_url(task_id, path, version),
            "download_url": download_url,
        }
    if suffix == ".xlsx":
        try:
            sheets = await asyncio.to_thread(_read_sheets, source)
        except Exception as exc:  # 文件损坏/格式异常都降级，不让预览 500
            try:
                await _ensure_pdf(task_id, user_id, source, version)
            except ExportError as pdf_exc:
                return {
                    "kind": "download",
                    "download_url": download_url,
                    "reason": f"无法读取表格：{exc}；PDF 转换也不可用：{pdf_exc}",
                }
            return {"kind": "pdf", "url": _pdf_url(task_id, path, version), "download_url": download_url}
        if not sheets:
            return {"kind": "download", "download_url": download_url, "reason": "工作表为空，暂无可预览内容"}
        return {"kind": "sheet", "sheets": sheets, "download_url": download_url}
    if suffix in _OFFICE_SUFFIXES:
        try:
            await _ensure_pdf(task_id, user_id, source, version)
        except ExportError as exc:
            return {"kind": "download", "download_url": download_url, "reason": str(exc)}
        return {"kind": "pdf", "url": _pdf_url(task_id, path, version), "download_url": download_url}
    return {"kind": "download", "download_url": download_url, "reason": "暂不支持该格式预览"}


async def preview_pdf(task_id: str, user_id: int, path: str, version: str = "") -> Path:
    """返回 Office 文件转换后的缓存 PDF；失败抛 Web 层 503 异常。"""
    source = _resolve(_root(task_id, user_id), path)
    if source.suffix.lower() not in _OFFICE_SUFFIXES:
        raise ValueError(f"不是 Office 文件，不能走 PDF 预览: {path!r}")
    current = await asyncio.to_thread(_content_hash, source)
    try:
        return await _ensure_pdf(task_id, user_id, source, current)
    except ExportError as exc:
        raise ArtifactPreviewUnavailable(str(exc)) from exc


__all__ = ["files", "preview_file", "preview_pdf", "raw_file", "read_file"]
