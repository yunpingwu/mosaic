"""模板检查与填充：DOCX（Jinja + 占位符）、PPTX 占位符、XLSX 单元格。"""

from docx import Document
from openpyxl import Workbook, load_workbook
from pptx import Presentation

from app.engine.assistant.templates import fill_template, inspect_template


def _docx_template(tmp_path):
    path = tmp_path / "report.docx"
    document = Document()
    document.add_heading("课程报告", level=1)
    document.add_paragraph("标题：{{ title }}")
    document.add_paragraph("作者：[author]")
    table = document.add_table(rows=2, cols=2)
    table.cell(0, 0).text = "方法"
    table.cell(0, 1).text = "结论"
    table.cell(1, 0).text = "A"
    table.cell(1, 1).text = "有效"
    document.save(str(path))
    return path


def test_docx_inspect_and_fill(tmp_path) -> None:
    path = _docx_template(tmp_path)

    schema = inspect_template(path)
    names = {item["name"] for item in schema["placeholders"]}
    assert {"title", "author"} <= names
    assert schema["sections"][0]["heading"] == "课程报告"
    assert schema["tables"][0]["headers"] == ["方法", "结论"]

    output = tmp_path / "filled.docx"
    result = fill_template(
        path,
        {"fields": {"title": "毕业论文初稿", "author": "张三"}},
        output,
    )

    assert output.is_file()
    assert result["remaining_placeholders"] == []
    text = "\n".join(paragraph.text for paragraph in Document(str(output)).paragraphs)
    assert "毕业论文初稿" in text and "张三" in text
    assert "{{ title }}" not in text and "[author]" not in text


def test_pptx_inspect_and_fill(tmp_path) -> None:
    path = tmp_path / "slides.pptx"
    presentation = Presentation()
    slide = presentation.slides.add_slide(presentation.slide_layouts[1])
    slide.shapes.title.text = "课程报告"
    slide.placeholders[1].text_frame.text = "{{ summary }}"
    presentation.save(str(path))

    schema = inspect_template(path)
    assert schema["kind"] == "pptx"
    assert schema["slides"][0]["title"] == "课程报告"
    assert any(item["name"] == "summary" for item in schema["placeholders"])

    output = tmp_path / "filled.pptx"
    result = fill_template(
        path,
        {"slides": [{"index": 0, "title": "新标题", "body": ["第一点", "第二点"]}]},
        output,
    )

    assert output.is_file()
    filled = Presentation(str(output))
    assert filled.slides[0].shapes.title.text == "新标题"
    body = "\n".join(
        paragraph.text
        for shape in filled.slides[0].placeholders
        if shape.has_text_frame and shape is not filled.slides[0].shapes.title
        for paragraph in shape.text_frame.paragraphs
    )
    assert "第一点" in body and "第二点" in body
    assert result["remaining_placeholders"] == []


def test_xlsx_inspect_and_fill(tmp_path) -> None:
    path = tmp_path / "sheet.xlsx"
    workbook = Workbook()
    sheet = workbook.active
    sheet.title = "报告"
    sheet["A1"] = "标题"
    sheet["B1"] = "{{ title }}"
    sheet["A2"] = "作者"
    workbook.save(str(path))

    schema = inspect_template(path)
    assert schema["kind"] == "xlsx"
    assert schema["sheets"][0]["name"] == "报告"
    assert any(item["name"] == "title" for item in schema["placeholders"])

    output = tmp_path / "filled.xlsx"
    result = fill_template(
        path,
        {"cells": {"报告!B2": "张三"}, "fields": {"title": "毕业论文"}},
        output,
    )

    assert output.is_file()
    filled = load_workbook(str(output), data_only=False)["报告"]
    assert filled["B1"].value == "毕业论文"
    assert filled["B2"].value == "张三"
    assert result["remaining_placeholders"] == []
