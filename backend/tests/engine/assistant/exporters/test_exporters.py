"""产物导出：Markdown → docx/pptx/xlsx、复制、PDF 能力提示与反向抽取。"""

import shutil

import pytest
from docx import Document
from openpyxl import load_workbook
from pptx import Presentation

from app.engine.assistant.exporters import ExportError, export_artifact

_MD = """# 报告标题

正文第一段。

## 方法

- 收集资料
- 对比分析

| 方法 | 优点 |
| --- | --- |
| A | 快 |
| B | 准 |
"""


def test_markdown_to_docx(tmp_path) -> None:
    source = tmp_path / "report.md"
    source.write_text(_MD, encoding="utf-8")
    output = tmp_path / "report.docx"

    result = export_artifact(source, "docx", output)

    assert result["format"] == "docx"
    text = "\n".join(paragraph.text for paragraph in Document(str(output)).paragraphs)
    assert "报告标题" in text and "正文第一段" in text
    assert len(Document(str(output)).tables) == 1


def test_markdown_to_pptx(tmp_path) -> None:
    source = tmp_path / "report.md"
    source.write_text(_MD, encoding="utf-8")
    output = tmp_path / "report.pptx"

    export_artifact(source, "pptx", output)

    presentation = Presentation(str(output))
    titles = [slide.shapes.title.text for slide in presentation.slides if slide.shapes.title is not None]
    assert "报告标题" in titles and "方法" in titles


def test_markdown_to_xlsx(tmp_path) -> None:
    source = tmp_path / "report.md"
    source.write_text(_MD, encoding="utf-8")
    output = tmp_path / "report.xlsx"

    export_artifact(source, "xlsx", output)

    workbook = load_workbook(str(output), data_only=True)
    assert workbook.sheetnames == ["表1"]
    assert workbook["表1"]["A1"].value == "方法"


def test_same_format_copy_and_reverse_extract(tmp_path) -> None:
    source = tmp_path / "report.md"
    source.write_text(_MD, encoding="utf-8")
    docx_path = tmp_path / "report.docx"
    export_artifact(source, "docx", docx_path)

    copied = tmp_path / "copy.docx"
    export_artifact(docx_path, "docx", copied)
    assert copied.read_bytes() == docx_path.read_bytes()

    markdown = tmp_path / "back.md"
    export_artifact(docx_path, "md", markdown)
    assert "报告标题" in markdown.read_text(encoding="utf-8")


def test_pdf_without_libreoffice_returns_clear_error(tmp_path, monkeypatch) -> None:
    source = tmp_path / "report.md"
    source.write_text(_MD, encoding="utf-8")
    monkeypatch.setattr(shutil, "which", lambda _name: None)

    with pytest.raises(ExportError, match="LibreOffice"):
        export_artifact(source, "pdf", tmp_path / "report.pdf")
