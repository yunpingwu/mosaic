"""已有产物的格式转换：Markdown ↔ docx/pptx/xlsx，以及 Office → PDF。

本模块只处理「输入文件已经存在」的转换；从结构化模型生成设计型文件
（deck/document/workbook）是另一条链路，后续放在 deck.py / document.py / workbook.py。
"""

from __future__ import annotations

import shutil
import tempfile
from pathlib import Path

from app.engine.assistant.exporters.errors import ExportError
from app.engine.assistant.exporters.markdown import (
    docx_to_markdown,
    markdown_to_docx,
    markdown_to_pptx,
    markdown_to_xlsx,
    pptx_to_markdown,
    xlsx_to_markdown,
)
from app.engine.assistant.exporters.office_pdf import to_pdf

_FORMATS = {"md", "docx", "pptx", "xlsx", "pdf"}


def _normalize(fmt: str) -> str:
    value = fmt.lower().strip().lstrip(".")
    if value == "markdown":
        value = "md"
    if value not in _FORMATS:
        raise ExportError(f"不支持的导出格式: {fmt!r}（可用：md/docx/pptx/xlsx/pdf）")
    return value


def export_artifact(source: Path, fmt: str, output: Path) -> dict:
    """把 workspace 内的 source 导出为 fmt，写到 output；返回 warnings。"""
    if not source.is_file():
        raise ExportError(f"源文件不存在: {source.name}")
    target = _normalize(fmt)
    source_format = source.suffix.lower().lstrip(".")
    if source_format == "markdown":
        source_format = "md"
    output.parent.mkdir(parents=True, exist_ok=True)
    warnings: list[str] = []

    if target == source_format:
        shutil.copyfile(source, output)
        return {"format": target, "warnings": warnings}

    if source_format == "md":
        text = source.read_text(encoding="utf-8")
        if target == "docx":
            markdown_to_docx(text, output)
        elif target == "pptx":
            markdown_to_pptx(text, output)
        elif target == "xlsx":
            markdown_to_xlsx(text, output)
        elif target == "pdf":
            with tempfile.TemporaryDirectory(prefix="export-docx-") as tmp:
                intermediate = Path(tmp) / f"{source.stem}.docx"
                markdown_to_docx(text, intermediate)
                to_pdf(intermediate, output)
        else:
            raise ExportError(f"Markdown 暂不支持导出为 {target}")
        return {"format": target, "warnings": warnings}

    if target == "md":
        if source_format == "docx":
            output.write_text(docx_to_markdown(source), encoding="utf-8")
        elif source_format == "pptx":
            output.write_text(pptx_to_markdown(source), encoding="utf-8")
        elif source_format == "xlsx":
            output.write_text(xlsx_to_markdown(source), encoding="utf-8")
        else:
            raise ExportError(f"{source_format} 暂不支持导出为 Markdown")
        return {"format": target, "warnings": warnings}

    if target == "pdf":
        to_pdf(source, output)
        return {"format": target, "warnings": warnings}

    raise ExportError(f"暂不支持 {source_format} → {target}；可先导出 Markdown 再转目标格式")
