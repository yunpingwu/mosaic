"""Deck 渲染：九种版式（含图片/图文）、16:9、备注、表格与模型约束。"""


import pytest
from PIL import Image
from pptx import Presentation
from pptx.util import Inches
from pydantic import ValidationError

from app.engine.assistant.exporters.deck import render_deck
from app.engine.assistant.exporters.errors import ExportError
from app.engine.assistant.exporters.models import Deck


def _spec() -> dict:
    return {
        "title": "Mosaic 方案汇报",
        "subtitle": "预览与产物生成",
        "theme": "business-blue",
        "slides": [
            {"layout": "cover", "title": "Mosaic 方案汇报", "subtitle": "2026-12 · 产品与技术"},
            {"layout": "section", "title": "背景", "subtitle": "为什么要做结构化产物"},
            {
                "layout": "bullets",
                "title": "一句话结论",
                "subtitle": "内容模型 + 设计模板 + 渲染检查",
                "bullets": ["Markdown 只能表达内容", "结构化模型让模型决定版式", "渲染后检查才能发现溢出"],
                "speaker_notes": "这里讲三件事。",
            },
            {
                "layout": "two_col",
                "title": "方案对比",
                "left_title": "现状",
                "left": ["Markdown 转 PPT", "单版式"],
                "right_title": "目标",
                "right": ["Deck JSON", "七种版式"],
            },
            {
                "layout": "table",
                "title": "关键指标",
                "table": {
                    "header": ["指标", "现状", "目标"],
                    "rows": [["版式", "1", "7"], ["生成耗时", "0.6s", "<1s"]],
                },
            },
            {"layout": "quote", "title": "设计原则", "quote": "预览不是打开 Office 文件，而是渲染它的可编辑源。", "subtitle": "Mosaic"},
            {"layout": "closing", "title": "谢谢", "subtitle": "欢迎提问"},
        ],
    }


def _texts(slide) -> str:
    return "\n".join(shape.text_frame.text for shape in slide.shapes if shape.has_text_frame)


def test_render_all_layouts(tmp_path) -> None:
    deck = Deck.model_validate(_spec())
    output = tmp_path / "deck.pptx"

    result = render_deck(deck, output)

    assert result == {"slides": 7, "theme": "business-blue"}
    prs = Presentation(str(output))
    assert len(prs.slides) == 7
    assert prs.slide_width == Inches(13.333), "PPT 应为 16:9"
    assert prs.slide_height == Inches(7.5)
    assert prs.core_properties.title == "Mosaic 方案汇报"

    assert "Mosaic 方案汇报" in _texts(prs.slides[0])
    assert "01" in _texts(prs.slides[1]), "章节页应自动编号"
    assert "Markdown 只能表达内容" in _texts(prs.slides[2])
    assert prs.slides[2].notes_slide.notes_text_frame.text == "这里讲三件事。"
    assert "现状" in _texts(prs.slides[3]) and "目标" in _texts(prs.slides[3])
    assert "预览不是打开 Office 文件" in _texts(prs.slides[5])
    assert "谢谢" in _texts(prs.slides[6])

    tables = [shape for shape in prs.slides[4].shapes if getattr(shape, "has_table", False)]
    assert len(tables) == 1
    assert tables[0].table.cell(0, 0).text == "指标"
    assert tables[0].table.cell(2, 2).text == "<1s"


def test_render_respects_theme_and_rejects_other_suffix(tmp_path) -> None:
    deck = Deck.model_validate({**_spec(), "theme": "warm-sand"})
    output = tmp_path / "deck.pptx"
    assert render_deck(deck, output)["theme"] == "warm-sand"

    with pytest.raises(ExportError, match="pptx"):
        render_deck(deck, tmp_path / "deck.pdf")


def test_render_image_and_image_text_layouts(tmp_path) -> None:
    assets = tmp_path / "assets"
    assets.mkdir()
    Image.new("RGB", (400, 300), "steelblue").save(assets / "a.png")
    deck = Deck.model_validate(
        {
            "title": "配图汇报",
            "slides": [
                {"layout": "image", "title": "架构图", "image": "assets/a.png", "image_caption": "图 1 系统架构"},
                {
                    "layout": "image_text",
                    "title": "检索流程",
                    "bullets": ["混合召回", "精排重排"],
                    "image": "assets/a.png",
                    "image_caption": "流程图",
                },
            ],
        }
    )
    output = tmp_path / "deck.pptx"

    result = render_deck(deck, output, asset_root=tmp_path)

    assert result == {"slides": 2, "theme": "business-blue"}
    prs = Presentation(str(output))
    for slide, caption in zip(prs.slides, ("图 1 系统架构", "流程图"), strict=True):
        pictures = [shape for shape in slide.shapes if getattr(shape, "image", None) is not None]
        assert len(pictures) == 1, "图片页应嵌入一张图片"
        assert pictures[0].width / pictures[0].height == pytest.approx(400 / 300, rel=0.01)
        assert caption in _texts(slide)
    assert "混合召回" in _texts(prs.slides[1])


def test_render_image_requires_valid_asset(tmp_path) -> None:
    deck = Deck.model_validate(
        {"title": "T", "slides": [{"layout": "image", "title": "图", "image": "assets/missing.png"}]}
    )
    with pytest.raises(ExportError, match="图片不存在"):
        render_deck(deck, tmp_path / "deck.pptx", asset_root=tmp_path)


def test_validation_rejects_bad_layout_content() -> None:
    cases = [
        (
            {"layout": "bullets", "title": "页", "bullets": [str(i) for i in range(7)]},
            "bullets 最多 6 条",
        ),
        (
            {"layout": "bullets", "title": "页", "bullets": ["字" * 61]},
            "bullets 单条最多 60 字",
        ),
        ({"layout": "bullets", "title": "页", "bullets": [""]}, "bullets 不能包含空条目"),
        ({"layout": "table", "title": "页"}, "必须提供 table"),
        (
            {
                "layout": "table",
                "title": "页",
                "table": {"header": ["a", "b"], "rows": [["x" * 25, "y"]]},
            },
            "超过 24 字",
        ),
        ({"layout": "two_col", "title": "页"}, "至少需要 left 或 right"),
        ({"layout": "section", "title": "标" * 21}, "标题最多 20 字"),
        ({"layout": "image", "title": "页"}, "必须提供 image"),
        ({"layout": "image_text", "title": "页", "image": "assets/a.png"}, "至少需要 1 条 bullets"),
        (
            {"layout": "image_text", "title": "页", "image": "assets/a.png", "bullets": [str(i) for i in range(5)]},
            "最多 4 条 bullets",
        ),
    ]
    for slide, message in cases:
        with pytest.raises(ValidationError, match=message):
            Deck.model_validate({"title": "T", "slides": [slide]})


def test_validation_rejects_deck_limits() -> None:
    with pytest.raises(ValidationError, match="最多 30 页"):
        Deck.model_validate(
            {
                "title": "T",
                "slides": [{"layout": "closing", "title": "谢"} for _ in range(31)],
            }
        )


def test_unknown_field_is_rejected() -> None:
    with pytest.raises(ValidationError, match="Extra inputs"):
        Deck.model_validate({"title": "T", "slides": [{"layout": "closing", "title": "谢", "note": "typo"}]})
