"""Deck 模型 → PPTX：代码内置的 16:9 版式与主题。

为什么第一版用代码画版式、不依赖 assets/deck-zh.pptx：
python-pptx 不能新建 slide master/layout，手写母版 XML 维护成本高；先用
「空白页 + 明确坐标/字号/配色」把封面、章节、要点、两栏、表格、引用、图片、
图文、结尾跑通，改版式只改这里，测试也能直接断言页数与内容。以后接品牌模板，再把
每个 layout 换成模板 placeholder 即可。

这里只负责渲染，不做业务校验；字段约束在 models.py，违规数据到不了这里。
"""

from __future__ import annotations

from pathlib import Path

from PIL import Image
from pptx import Presentation
from pptx.dml.color import RGBColor
from pptx.enum.lang import MSO_LANGUAGE_ID
from pptx.enum.shapes import MSO_SHAPE
from pptx.enum.text import MSO_ANCHOR, MSO_AUTO_SIZE, PP_ALIGN
from pptx.oxml.ns import qn
from pptx.oxml.xmlchemy import OxmlElement
from pptx.util import Inches, Pt

from app.engine.assistant.exporters.assets import resolve_asset
from app.engine.assistant.exporters.errors import ExportError
from app.engine.assistant.exporters.models import Deck, Slide, TableData
from app.engine.assistant.exporters.themes import THEMES, Theme

SLIDE_WIDTH = 13.333
SLIDE_HEIGHT = 7.5
_MARGIN = 0.9
_CONTENT_WIDTH = SLIDE_WIDTH - _MARGIN * 2


def _rgb(value: str) -> RGBColor:
    return RGBColor.from_string(value)


def _blank_layout(prs: Presentation):
    """取空白版式：名称缺失时回退默认模板的 Blank 索引。"""
    for layout in prs.slide_layouts:
        if layout.name.strip().lower() == "blank":
            return layout
    return prs.slide_layouts[6]


def _background(slide, color: str) -> None:
    fill = slide.background.fill
    fill.solid()
    fill.fore_color.rgb = _rgb(color)


def _rect(slide, theme: Theme, x: float, y: float, w: float, h: float, color: str, *, line: str | None = None):
    shape = slide.shapes.add_shape(MSO_SHAPE.RECTANGLE, Inches(x), Inches(y), Inches(w), Inches(h))
    shape.fill.solid()
    shape.fill.fore_color.rgb = _rgb(color)
    if line:
        shape.line.color.rgb = _rgb(line)
        shape.line.width = Pt(0.75)
    else:
        shape.line.fill.background()
    shape.shadow.inherit = False
    return shape


def _run(paragraph, theme: Theme, text: str, *, size: float, color: str, bold: bool = False):
    """写一个 run，并显式设置东亚字体（否则中文会落到主题默认的 JP 字形）。"""
    run = paragraph.add_run()
    run.text = text
    run.font.size = Pt(size)
    run.font.bold = bold
    run.font.color.rgb = _rgb(color)
    run.font.name = theme.font_latin
    run.font.language_id = MSO_LANGUAGE_ID.SIMPLIFIED_CHINESE
    r_pr = run._r.get_or_add_rPr()
    ea = r_pr.find(qn("a:ea"))
    if ea is None:
        ea = OxmlElement("a:ea")
        r_pr.insert_element_before(ea, "a:cs", "a:sym", "a:hlinkClick", "a:hlinkMouseOver", "a:rtl", "a:extLst")
    ea.set("typeface", theme.font_cn)
    return run


def _text(
    slide,
    theme: Theme,
    x: float,
    y: float,
    w: float,
    h: float,
    text: str,
    *,
    size: float,
    color: str,
    bold: bool = False,
    align=PP_ALIGN.LEFT,
    anchor=MSO_ANCHOR.TOP,
    line_spacing: float = 1.0,
):
    box = slide.shapes.add_textbox(Inches(x), Inches(y), Inches(w), Inches(h))
    frame = box.text_frame
    frame.word_wrap = True
    frame.auto_size = MSO_AUTO_SIZE.NONE
    frame.vertical_anchor = anchor
    frame.margin_left = frame.margin_right = frame.margin_top = frame.margin_bottom = 0
    paragraph = frame.paragraphs[0]
    paragraph.alignment = align
    paragraph.line_spacing = line_spacing
    _run(paragraph, theme, text, size=size, color=color, bold=bold)
    return box


def _bullets(
    slide,
    theme: Theme,
    x: float,
    y: float,
    w: float,
    h: float,
    items: list[str],
    *,
    size: float,
):
    """用「项目符号 run + 悬挂缩进」排版，避免手写 OOXML 的 buChar 顺序问题。"""
    box = slide.shapes.add_textbox(Inches(x), Inches(y), Inches(w), Inches(h))
    frame = box.text_frame
    frame.word_wrap = True
    frame.auto_size = MSO_AUTO_SIZE.NONE
    frame.margin_left = frame.margin_right = frame.margin_top = frame.margin_bottom = 0
    for index, item in enumerate(items):
        paragraph = frame.paragraphs[0] if index == 0 else frame.add_paragraph()
        paragraph.alignment = PP_ALIGN.LEFT
        paragraph.line_spacing = 1.15
        paragraph.space_after = Pt(10)
        p_pr = paragraph._p.get_or_add_pPr()
        p_pr.set("marL", str(int(Inches(0.34))))
        p_pr.set("indent", str(int(-Inches(0.34))))
        _run(paragraph, theme, "•  ", size=size, color=theme.accent, bold=True)
        _run(paragraph, theme, item, size=size, color=theme.text)
    return box


def _cell_text(cell, theme: Theme, text: str, *, size: float, color: str, bold: bool = False) -> None:
    cell.vertical_anchor = MSO_ANCHOR.MIDDLE
    cell.margin_left = cell.margin_right = Inches(0.08)
    cell.margin_top = cell.margin_bottom = Inches(0.03)
    frame = cell.text_frame
    frame.word_wrap = True
    paragraph = frame.paragraphs[0]
    paragraph.alignment = PP_ALIGN.LEFT
    _run(paragraph, theme, text, size=size, color=color, bold=bold)


def _picture(slide, theme: Theme, path: Path, *, x: float, y: float, w: float, h: float):
    """等比缩放图片并居中放进 (x, y, w, h) 框，加细描边避免白底图融进背景。"""
    try:
        with Image.open(path) as image:
            px_w, px_h = image.size
    except OSError as exc:
        raise ExportError(f"图片无法读取：{path.name}（{exc}）") from exc
    if px_w <= 0 or px_h <= 0:
        raise ExportError(f"图片尺寸非法：{path.name}")
    scale = min(w / px_w, h / px_h)
    draw_w, draw_h = px_w * scale, px_h * scale
    left = x + (w - draw_w) / 2
    top = y + (h - draw_h) / 2
    try:
        picture = slide.shapes.add_picture(str(path), Inches(left), Inches(top), Inches(draw_w), Inches(draw_h))
    except Exception as exc:
        raise ExportError(f"图片无法嵌入 PPT：{path.name}（{exc}）") from exc
    picture.line.color.rgb = _rgb(theme.line)
    picture.line.width = Pt(0.75)
    return picture


def _table(slide, theme: Theme, table: TableData, *, x: float, y: float, width: float) -> None:
    total_rows = len(table.rows) + 1
    columns = len(table.header)
    height = min(4.8, 0.44 * total_rows)
    shape = slide.shapes.add_table(total_rows, columns, Inches(x), Inches(y), Inches(width), Inches(height))
    shape = shape.table
    shape.first_row = True
    shape.horz_banding = False
    for index in range(columns):
        shape.columns[index].width = Inches(width / columns)
    row_height = height / total_rows
    for index in range(total_rows):
        shape.rows[index].height = Inches(row_height)

    font_size = 14 if total_rows <= 6 else 13 if total_rows <= 9 else 12
    for column, value in enumerate(table.header):
        cell = shape.cell(0, column)
        cell.fill.solid()
        cell.fill.fore_color.rgb = _rgb(theme.primary)
        _cell_text(cell, theme, str(value), size=font_size, color=theme.on_primary, bold=True)
    for row_index, row in enumerate(table.rows, start=1):
        fill = theme.bg if row_index % 2 == 1 else theme.surface
        for column, value in enumerate(row):
            cell = shape.cell(row_index, column)
            cell.fill.solid()
            cell.fill.fore_color.rgb = _rgb(fill)
            text = "" if value is None else str(value).replace("\n", " ")
            _cell_text(cell, theme, text, size=font_size, color=theme.text)


def _heading(slide, theme: Theme, title: str, subtitle: str = "") -> None:
    _rect(slide, theme, _MARGIN, 0.62, 0.07, 0.48, theme.accent)
    _text(slide, theme, _MARGIN + 0.2, 0.55, _CONTENT_WIDTH - 0.2, 0.62, title, size=26, color=theme.primary, bold=True)
    if subtitle:
        _text(slide, theme, _MARGIN + 0.2, 1.18, _CONTENT_WIDTH - 0.2, 0.34, subtitle, size=13, color=theme.muted)


def _footer(slide, theme: Theme, title: str, page: int, total: int) -> None:
    _rect(slide, theme, _MARGIN, 6.92, _CONTENT_WIDTH, 0.012, theme.line)
    _text(slide, theme, _MARGIN, 7.0, 9.0, 0.28, title, size=9, color=theme.muted)
    _text(
        slide,
        theme,
        SLIDE_WIDTH - _MARGIN - 2.0,
        7.0,
        2.0,
        0.28,
        f"{page:02d} / {total:02d}",
        size=9,
        color=theme.muted,
        align=PP_ALIGN.RIGHT,
    )


def _cover(slide, item: Slide, theme: Theme) -> None:
    _background(slide, theme.primary)
    _rect(slide, theme, _MARGIN, 2.0, 1.4, 0.08, theme.accent)
    _text(slide, theme, _MARGIN, 2.25, SLIDE_WIDTH - _MARGIN * 2, 1.35, item.title, size=40, color=theme.on_primary, bold=True, line_spacing=1.05)
    if item.subtitle:
        _text(slide, theme, _MARGIN, 3.8, SLIDE_WIDTH - _MARGIN * 2, 0.6, item.subtitle, size=18, color=theme.on_primary_muted)


def _section(slide, item: Slide, theme: Theme, number: int) -> None:
    _background(slide, theme.primary)
    _text(slide, theme, 9.0, 1.35, 3.4, 2.0, f"{number:02d}", size=88, color=theme.primary_soft, bold=True, align=PP_ALIGN.RIGHT)
    _rect(slide, theme, _MARGIN, 2.05, 1.4, 0.08, theme.accent)
    _text(slide, theme, _MARGIN, 2.3, 7.8, 1.2, item.title, size=36, color=theme.on_primary, bold=True)
    if item.subtitle:
        _text(slide, theme, _MARGIN, 3.55, 7.8, 0.5, item.subtitle, size=16, color=theme.on_primary_muted)


def _bullets_slide(slide, item: Slide, theme: Theme) -> None:
    _background(slide, theme.bg)
    _heading(slide, theme, item.title, item.subtitle)
    size = 22 if len(item.bullets) <= 3 else 20 if len(item.bullets) == 4 else 18 if len(item.bullets) == 5 else 16
    _bullets(slide, theme, _MARGIN, 1.8, _CONTENT_WIDTH, 4.9, item.bullets, size=size)


def _two_col_slide(slide, item: Slide, theme: Theme) -> None:
    _background(slide, theme.bg)
    _heading(slide, theme, item.title, item.subtitle)
    _rect(slide, theme, 6.66, 1.8, 0.012, 4.6, theme.line)
    left_y = 1.8
    if item.left_title:
        _text(slide, theme, _MARGIN, left_y, 5.2, 0.4, item.left_title, size=18, color=theme.primary, bold=True)
        left_y += 0.5
    if item.left:
        _bullets(slide, theme, _MARGIN, left_y, 5.2, 6.4 - left_y, item.left, size=16)
    right_y = 1.8
    if item.right_title:
        _text(slide, theme, 7.0, right_y, 5.2, 0.4, item.right_title, size=18, color=theme.primary, bold=True)
        right_y += 0.5
    if item.right:
        _bullets(slide, theme, 7.0, right_y, 5.2, 6.4 - right_y, item.right, size=16)


def _table_slide(slide, item: Slide, theme: Theme) -> None:
    _background(slide, theme.bg)
    _heading(slide, theme, item.title, item.subtitle)
    assert item.table is not None  # models.py 已校验
    _table(slide, theme, item.table, x=_MARGIN, y=1.8, width=_CONTENT_WIDTH)


def _quote_slide(slide, item: Slide, theme: Theme) -> None:
    _background(slide, theme.surface)
    if item.title:
        _text(slide, theme, _MARGIN, 0.7, _CONTENT_WIDTH, 0.4, item.title, size=13, color=theme.muted)
    _text(slide, theme, 0.85, 1.1, 1.2, 1.0, "“", size=84, color=theme.accent, bold=True)
    size = 26 if len(item.quote) <= 90 else 22
    _text(
        slide,
        theme,
        1.7,
        1.9,
        10.2,
        2.4,
        item.quote,
        size=size,
        color=theme.primary,
        line_spacing=1.3,
        anchor=MSO_ANCHOR.MIDDLE,
    )
    if item.subtitle:
        _text(slide, theme, 1.75, 4.55, 9.0, 0.4, f"— {item.subtitle}", size=14, color=theme.muted)


def _image_slide(slide, item: Slide, theme: Theme, asset_root: Path | None) -> None:
    _background(slide, theme.bg)
    _heading(slide, theme, item.title, item.subtitle)
    path = resolve_asset(asset_root, item.image)
    box_h = 4.45 if item.image_caption else 4.95
    _picture(slide, theme, path, x=_MARGIN, y=1.76, w=_CONTENT_WIDTH, h=box_h)
    if item.image_caption:
        _text(
            slide,
            theme,
            _MARGIN,
            6.3,
            _CONTENT_WIDTH,
            0.32,
            item.image_caption,
            size=11,
            color=theme.muted,
            align=PP_ALIGN.CENTER,
        )


def _image_text_slide(slide, item: Slide, theme: Theme, asset_root: Path | None) -> None:
    _background(slide, theme.bg)
    _heading(slide, theme, item.title, item.subtitle)
    size = 18 if len(item.bullets) <= 2 else 17 if len(item.bullets) == 3 else 16
    _bullets(slide, theme, _MARGIN, 1.85, 4.85, 4.7, item.bullets, size=size)
    _rect(slide, theme, 5.95, 1.8, 0.012, 4.7, theme.line)
    image_x = 6.2
    image_w = SLIDE_WIDTH - _MARGIN - image_x
    path = resolve_asset(asset_root, item.image)
    box_h = 4.4 if item.image_caption else 4.7
    _picture(slide, theme, path, x=image_x, y=1.8, w=image_w, h=box_h)
    if item.image_caption:
        _text(
            slide,
            theme,
            image_x,
            6.3,
            image_w,
            0.32,
            item.image_caption,
            size=10,
            color=theme.muted,
            align=PP_ALIGN.CENTER,
        )


def _closing(slide, item: Slide, theme: Theme) -> None:
    _background(slide, theme.primary)
    _rect(slide, theme, _MARGIN, 2.55, 1.4, 0.08, theme.accent)
    _text(slide, theme, _MARGIN, 2.8, SLIDE_WIDTH - _MARGIN * 2, 1.2, item.title, size=44, color=theme.on_primary, bold=True)
    if item.subtitle:
        _text(slide, theme, _MARGIN, 3.95, SLIDE_WIDTH - _MARGIN * 2, 0.5, item.subtitle, size=18, color=theme.on_primary_muted)


def render_deck(deck: Deck, output: Path, *, asset_root: Path | None = None) -> dict:
    """把 Deck 渲染成 16:9 PPTX，返回页数与主题。

    image / image_text 页的图片路径相对 ``asset_root``（任务目录）解析；
    其余版式不读磁盘，``asset_root`` 可缺省。
    """
    if output.suffix.lower() != ".pptx":
        raise ExportError(f"Deck 只能输出为 .pptx：{output.name}")
    prs = Presentation()
    prs.slide_width = Inches(SLIDE_WIDTH)
    prs.slide_height = Inches(SLIDE_HEIGHT)
    prs.core_properties.title = deck.title
    prs.core_properties.author = "Mosaic"
    if deck.subtitle:
        prs.core_properties.subject = deck.subtitle
    theme = THEMES[deck.theme]
    blank = _blank_layout(prs)
    total = len(deck.slides)
    section_number = 0
    for index, item in enumerate(deck.slides):
        slide = prs.slides.add_slide(blank)
        if item.speaker_notes:
            slide.notes_slide.notes_text_frame.text = item.speaker_notes
        if item.layout == "cover":
            _cover(slide, item, theme)
        elif item.layout == "section":
            section_number += 1
            _section(slide, item, theme, section_number)
        elif item.layout == "bullets":
            _bullets_slide(slide, item, theme)
            _footer(slide, theme, deck.title, index + 1, total)
        elif item.layout == "two_col":
            _two_col_slide(slide, item, theme)
            _footer(slide, theme, deck.title, index + 1, total)
        elif item.layout == "table":
            _table_slide(slide, item, theme)
            _footer(slide, theme, deck.title, index + 1, total)
        elif item.layout == "quote":
            _quote_slide(slide, item, theme)
            _footer(slide, theme, deck.title, index + 1, total)
        elif item.layout == "image":
            _image_slide(slide, item, theme, asset_root)
            _footer(slide, theme, deck.title, index + 1, total)
        elif item.layout == "image_text":
            _image_text_slide(slide, item, theme, asset_root)
            _footer(slide, theme, deck.title, index + 1, total)
        else:  # closing
            _closing(slide, item, theme)
    output.parent.mkdir(parents=True, exist_ok=True)
    prs.save(str(output))
    return {"slides": total, "theme": deck.theme}
