"""产物导出：Markdown → docx/pptx/xlsx/pdf，Office 文档复制或反向抽成 Markdown。

PDF 依赖服务器上的 LibreOffice（``soffice``）；没有时返回明确的能力提示，不静默失败。
"""

from __future__ import annotations

import shutil
import subprocess
import tempfile
from pathlib import Path

from app.engine.assistant.exporters.markdown import (
    docx_to_markdown,
    markdown_to_docx,
    markdown_to_pptx,
    markdown_to_xlsx,
    pptx_to_markdown,
    xlsx_to_markdown,
)

_FORMATS = {"md", "docx", "pptx", "xlsx", "pdf"}


class ExportError(ValueError):
    """导出参数/环境不满足（客户端可修正或需要服务器能力）。"""


def _normalize(fmt: str) -> str:
    value = fmt.lower().strip().lstrip(".")
    if value == "markdown":
        value = "md"
    if value not in _FORMATS:
        raise ExportError(f"不支持的导出格式: {fmt!r}（可用：md/docx/pptx/xlsx/pdf）")
    return value


def _to_pdf(source: Path, output: Path) -> None:
    soffice = shutil.which("soffice") or shutil.which("libreoffice")
    if not soffice:
        raise ExportError(
            "服务器未安装 LibreOffice，暂不能导出 PDF；可先导出 docx/pptx/xlsx，或在运行环境安装 soffice"
        )
    with tempfile.TemporaryDirectory(prefix="export-pdf-") as tmp:
        result = subprocess.run(
            [soffice, "--headless", "--convert-to", "pdf", "--outdir", tmp, str(source)],
            capture_output=True,
            text=True,
            timeout=120,
            check=False,
        )
        produced = Path(tmp) / f"{source.stem}.pdf"
        if result.returncode != 0 or not produced.is_file():
            detail = (result.stderr or result.stdout or "").strip()[-300:]
            raise ExportError(f"LibreOffice 转 PDF 失败: {detail or '未生成文件'}")
        output.parent.mkdir(parents=True, exist_ok=True)
        shutil.move(str(produced), str(output))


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
                _to_pdf(intermediate, output)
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
        _to_pdf(source, output)
        return {"format": target, "warnings": warnings}

    raise ExportError(f"暂不支持 {source_format} → {target}；可先导出 Markdown 再转目标格式")


__all__ = ["ExportError", "export_artifact"]
