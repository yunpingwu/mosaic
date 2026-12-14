"""Document 渲染：A4、封面、目录域、页脚页码、表格/列表/代码与模型约束。"""

import pytest
from docx import Document as WordDocument
from docx.enum.text import WD_ALIGN_PARAGRAPH
from docx.shared import Cm, Pt, RGBColor
from PIL import Image
from pydantic import ValidationError

from app.engine.assistant.exporters.document import render_document
from app.engine.assistant.exporters.errors import ExportError
from app.engine.assistant.exporters.models import Document


def _spec() -> dict:
    return {
        "title": "Mosaic 方案报告",
        "subtitle": "附件、生成与预览",
        "author": "产品与技术",
        "date": "2026-12",
        "theme": "business-blue",
        "toc": True,
        "sections": [
            {
                "heading": "背景",
                "level": 1,
                "blocks": [
                    {"type": "paragraph", "text": "这是一段正文，用来验证首行缩进与行距。"},
                    {"type": "bullets", "items": ["要点一", "要点二"]},
                    {"type": "numbered", "items": ["第一步", "第二步"]},
                    {
                        "type": "table",
                        "caption": "表 1 关键指标",
                        "table": {
                            "header": ["指标", "数值"],
                            "rows": [["召回率", "92%"], ["延迟", 1.2]],
                        },
                    },
                    {"type": "quote", "text": "预览不是打开 Office 文件，而是渲染它的可编辑源。"},
                    {"type": "code", "text": "print(1)\nprint(2)", "language": "python"},
                ],
            },
            {
                "heading": "方法",
                "level": 2,
                "page_break_before": True,
                "blocks": [{"type": "paragraph", "text": "第二页正文。"}],
            },
        ],
    }


def _texts(word) -> str:
    return "\n".join(paragraph.text for paragraph in word.paragraphs)


def _cell_texts(word) -> str:
    values = []
    for table in word.tables:
        for row in table.rows:
            for cell in row.cells:
                values.append(cell.text)
    return "\n".join(values)


def test_render_document_structure(tmp_path) -> None:
    document = Document.model_validate(_spec())
    output = tmp_path / "report.docx"

    result = render_document(document, output)

    assert result == {"sections": 2, "theme": "business-blue"}
    word = WordDocument(str(output))
    section = word.sections[0]
    assert section.page_width.mm == pytest.approx(210, abs=0.1), "报告应为 A4"
    assert section.page_height.mm == pytest.approx(297, abs=0.1)
    assert word.styles["Heading 1"].font.size == Pt(16)
    assert word.styles["Heading 1"].font.color.rgb == RGBColor.from_string("1F3864")

    texts = _texts(word)
    assert "Mosaic 方案报告" in texts and "背景" in texts and "方法" in texts
    assert "目录" in texts
    assert "TOC" in word.element.body.xml, "目录应使用 Word TOC 域"
    assert "页码在 Word 中自动更新" in texts
    assert "updateFields" in word.settings.element.xml

    footer = section.footer.paragraphs[0]
    assert footer.alignment == WD_ALIGN_PARAGRAPH.CENTER
    assert "PAGE" in footer._p.xml and "NUMPAGES" in footer._p.xml

    cells = _cell_texts(word)
    assert "指标" in cells and "92%" in cells
    assert "预览不是打开 Office 文件" in cells
    assert "print(1)" in cells and "print(2)" in cells


def test_render_document_without_toc_and_theme(tmp_path) -> None:
    spec = {**_spec(), "toc": False, "theme": "warm-sand"}
    document = Document.model_validate(spec)
    output = tmp_path / "report.docx"

    render_document(document, output)

    word = WordDocument(str(output))
    assert "目录" not in _texts(word)
    assert word.styles["Heading 1"].font.color.rgb == RGBColor.from_string("7C2D12")


def test_render_document_image_block(tmp_path) -> None:
    assets = tmp_path / "assets"
    assets.mkdir()
    Image.new("RGB", (800, 400), "steelblue").save(assets / "fig.png")
    spec = {
        "title": "带图报告",
        "sections": [
            {
                "heading": "结果",
                "level": 1,
                "blocks": [
                    {"type": "paragraph", "text": "如下图。"},
                    {
                        "type": "image",
                        "image": "assets/fig.png",
                        "caption": "图 1 实验结果",
                        "width_cm": 8,
                    },
                ],
            }
        ],
    }
    document = Document.model_validate(spec)
    output = tmp_path / "report.docx"

    render_document(document, output, asset_root=tmp_path)

    word = WordDocument(str(output))
    assert len(word.inline_shapes) == 1
    shape = word.inline_shapes[0]
    assert shape.width == pytest.approx(Cm(8), abs=5000)
    assert shape.height / shape.width == pytest.approx(0.5, rel=0.01)
    assert "图 1 实验结果" in _texts(word)


def test_render_document_image_requires_valid_asset(tmp_path) -> None:
    document = Document.model_validate(
        {"title": "T", "sections": [{"heading": "章", "level": 1, "blocks": [{"type": "image", "image": "assets/missing.png"}]}]}
    )
    with pytest.raises(ExportError, match="图片不存在"):
        render_document(document, tmp_path / "report.docx", asset_root=tmp_path)


def test_render_document_rejects_other_suffix(tmp_path) -> None:
    document = Document.model_validate(_spec())
    with pytest.raises(ExportError, match="docx"):
        render_document(document, tmp_path / "report.pdf")


def test_validation_rejects_bad_blocks() -> None:
    cases = [
        ({"type": "paragraph"}, "paragraph 块必须有 text"),
        ({"type": "bullets", "items": [str(i) for i in range(13)]}, "最多 12 项"),
        ({"type": "table"}, "table 块必须提供 table"),
        ({"type": "quote", "text": "字" * 1001}, "quote 最多 1000 字"),
        ({"type": "image"}, "必须提供 image"),
    ]
    for block, message in cases:
        with pytest.raises(ValidationError, match=message):
            Document.model_validate(
                {
                    "title": "T",
                    "sections": [{"heading": "章", "level": 1, "blocks": [block]}],
                }
            )


def test_validation_rejects_bad_table_and_sections() -> None:
    with pytest.raises(ValidationError, match="最多 30 章"):
        Document.model_validate(
            {
                "title": "T",
                "sections": [{"heading": f"章{i}", "level": 1} for i in range(31)],
            }
        )
    with pytest.raises(ValidationError, match="列数与表头一致|表头是 2 列"):
        Document.model_validate(
            {
                "title": "T",
                "sections": [
                    {
                        "heading": "章",
                        "level": 1,
                        "blocks": [
                            {
                                "type": "table",
                                "table": {"header": ["a", "b"], "rows": [["1", "2", "3"]]},
                            }
                        ],
                    }
                ],
            }
        )
