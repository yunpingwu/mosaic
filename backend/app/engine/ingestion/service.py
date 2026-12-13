"""单文件解析服务：聊天附件直接复用摄入解析器，产出统一 IR。

摄入图与聊天附件共用同一套解析器；这里只负责「一个文件 → ParsedDocument」，
不切块、不索引。解析器内部仍会写 IR 到 work_dir，返回值里带 ir_path 供附件工具读取。
"""

from __future__ import annotations

import asyncio
import inspect
from pathlib import Path

from app.engine.config import attachment_config
from app.engine.ingestion.ir import IngestionError, ParsedDocument, load_ir
from app.engine.ingestion.nodes.parsers import docx, html, md, pdf, pptx, txt, xlsx

# 后缀 → 解析节点；新增格式在这里登记，聊天附件与摄入链路同步生效
_PARSERS = {
    ".pdf": pdf.parse_pdf,
    ".docx": docx.parse_docx,
    ".pptx": pptx.parse_pptx,
    ".xlsx": xlsx.parse_xlsx,
    ".md": md.parse_md,
    ".markdown": md.parse_md,
    ".txt": txt.parse_txt,
    ".text": txt.parse_txt,
    ".html": html.parse_html,
    ".htm": html.parse_html,
}


async def parse_attachment_file(
    path: Path,
    *,
    work_dir: Path,
    upload_dir: Path,
    timeout_seconds: float | None = None,
) -> tuple[ParsedDocument, Path]:
    """解析单个附件，返回 ``(ParsedDocument, ir_path)``；不支持/失败抛 ``IngestionError``。"""
    parser = _PARSERS.get(path.suffix.lower())
    if parser is None:
        raise IngestionError(f"暂不支持该文件格式: {path.suffix or '(无后缀)'}")

    work_dir.mkdir(parents=True, exist_ok=True)
    state = {
        "paths": [str(path)],
        "work_dir": str(work_dir),
        "upload_dir": str(upload_dir),
        "kb_id": "",
    }

    async def _run() -> dict:
        # 同步解析器（docx/pptx/md/txt/html）放线程池，避免阻塞事件循环；PDF 本身是 async
        if inspect.iscoroutinefunction(parser):
            return await parser(state)
        return await asyncio.to_thread(parser, state)

    timeout = timeout_seconds or attachment_config.parse_timeout_seconds
    try:
        result = await asyncio.wait_for(_run(), timeout=timeout)
    except TimeoutError as exc:
        raise IngestionError(f"文件解析超时（>{timeout:.0f}s）: {path.name}") from exc

    ir_paths = result.get("ir_paths") or []
    if not ir_paths:
        results = result.get("results") or []
        error = results[0].get("error") if results else None
        raise IngestionError(error or f"文件解析失败: {path.name}")
    ir_path = Path(ir_paths[0])
    return load_ir(ir_path), ir_path


__all__ = ["parse_attachment_file"]
