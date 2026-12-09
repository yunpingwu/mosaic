"""模板检查与填充：DOCX / PPTX / XLSX。

工具层只传附件与结构化 payload；本包负责格式细节，不依赖 Web/ingestion。
"""

from __future__ import annotations

from pathlib import Path
from typing import Any

from app.engine.assistant.templates import docx as docx_templates
from app.engine.assistant.templates import pptx as pptx_templates
from app.engine.assistant.templates import xlsx as xlsx_templates
from app.engine.assistant.templates.errors import TemplateError

_HANDLERS = {
    ".docx": docx_templates,
    ".pptx": pptx_templates,
    ".xlsx": xlsx_templates,
}


def _handler(path: Path):
    handler = _HANDLERS.get(path.suffix.lower())
    if handler is None:
        raise TemplateError(f"暂不支持该模板格式: {path.suffix or '(无后缀)'}（支持 docx/pptx/xlsx）")
    return handler


def inspect_template(path: Path) -> dict[str, Any]:
    """返回模板结构：占位符、章节/幻灯片/工作表、表格与提示。"""
    return _handler(path).inspect(path)


def fill_template(path: Path, data: dict[str, Any], output: Path) -> dict[str, Any]:
    """按结构化 payload 填充模板，写出 output；返回剩余占位符与警告。"""
    if not isinstance(data, dict):
        raise TemplateError("填充数据必须是 JSON 对象")
    output.parent.mkdir(parents=True, exist_ok=True)
    return _handler(path).fill(path, data, output)


__all__ = ["TemplateError", "fill_template", "inspect_template"]
