"""产物导出包的门面：只做 re-export，实现按职责拆分。

- ``convert.export_artifact``：已有文件的格式转换
- ``office_pdf.to_pdf``：LibreOffice 转 PDF（导出与预览、视觉检查共用）
- ``markdown``：Markdown 解析与快速转换的适配器，不是设计型交付物的主生成路径

后续结构化生成（deck/document/workbook）也放在本包下，由门面统一暴露。
"""

from __future__ import annotations

from app.engine.assistant.exporters.convert import export_artifact
from app.engine.assistant.exporters.deck import render_deck
from app.engine.assistant.exporters.document import render_document
from app.engine.assistant.exporters.errors import ExportError
from app.engine.assistant.exporters.models import Deck, Document, Workbook
from app.engine.assistant.exporters.office_pdf import to_pdf
from app.engine.assistant.exporters.workbook import render_workbook

__all__ = [
    "Deck",
    "Document",
    "ExportError",
    "Workbook",
    "export_artifact",
    "render_deck",
    "render_document",
    "render_workbook",
    "to_pdf",
]
