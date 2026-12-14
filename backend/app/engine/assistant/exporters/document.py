"""Document 模型 → DOCX：A4 报告，封面 + 目录 + 章节（含图片块）+ 页眉页脚。

第一版不依赖外部 report-zh.docx：样式、封面、目录域和页脚页码都在代码里定义，
改版式只改这里，测试能直接断言页面设置、样式与域。用户模板仍走 template_fill。

目录与页码都是 Word 域：打开 Word 时会按 updateFields 自动更新；TOC 域同时
写入静态章节结果，LibreOffice 预览可直接显示章节列表，不会出现占位文本。
"""

from __future__ import annotations

from pathlib import Path

from docx import Document as WordDocument
from docx.enum.table import WD_CELL_VERTICAL_ALIGNMENT, WD_TABLE_ALIGNMENT
from docx.enum.text import WD_ALIGN_PARAGRAPH
from docx.oxml import OxmlElement
from docx.oxml.ns import qn
from docx.shared import Cm, Mm, Pt, RGBColor
from PIL import Image

from app.engine.assistant.exporters.assets import resolve_asset
from app.engine.assistant.exporters.errors import ExportError
from app.engine.assistant.exporters.models import DocTable, Document, DocumentBlock
from app.engine.assistant.exporters.themes import THEMES, Theme

_BODY_SIZE = 11
_CODE_FONT = "Consolas"
_CONTENT_WIDTH_CM = 16.0


def _rgb(value: str) -> RGBColor:
    return RGBColor.from_string(value)


def _font(
    run,
    theme: Theme,
    size: float,
    *,
    bold: bool = False,
    color: str | None = None,
    font: str | None = None,
):
    """写 run 字体，并显式设置东亚字体（否则中文落到主题默认字体）。"""
    run.font.name = font or theme.font_latin
    run.font.size = Pt(size)
    run.font.bold = bold
    if color:
        run.font.color.rgb = _rgb(color)
    r_pr = run._r.get_or_add_rPr()
    r_fonts = r_pr.get_or_add_rFonts()
    r_fonts.set(qn("w:eastAsia"), theme.font_cn)
    return run


def _style_font(style, theme: Theme, size: float, *, bold: bool = False, color: str | None = None) -> None:
    style.font.name = theme.font_latin
    style.font.size = Pt(size)
    style.font.bold = bold
    if color:
        style.font.color.rgb = _rgb(color)
    r_pr = style.element.get_or_add_rPr()
    r_fonts = r_pr.get_or_add_rFonts()
    r_fonts.set(qn("w:eastAsia"), theme.font_cn)


def _shade_cell(cell, color: str) -> None:
    tc_pr = cell._tc.get_or_add_tcPr()
    shd = OxmlElement("w:shd")
    shd.set(qn("w:val"), "clear")
    shd.set(qn("w:color"), "auto")
    shd.set(qn("w:fill"), color)
    tc_pr.insert_element_before(
        shd,
        "w:noWrap",
        "w:tcMar",
        "w:textDirection",
        "w:tcFitText",
        "w:vAlign",
        "w:hideMark",
    )


def _table_borders(table, color: str | None, *, left: str | None = None) -> None:
    """统一表格边框；color=None 时只画 left 指定的边（引用/代码框）。"""
    tbl_pr = table._tbl.tblPr
    existing = tbl_pr.find(qn("w:tblBorders"))
    if existing is not None:
        tbl_pr.remove(existing)
    borders = OxmlElement("w:tblBorders")
    for edge in ("top", "left", "bottom", "right", "insideH", "insideV"):
        element = OxmlElement(f"w:{edge}")
        edge_color = left if edge == "left" and left else color
        if edge_color:
            element.set(qn("w:val"), "single")
            element.set(qn("w:sz"), "4")
            element.set(qn("w:space"), "0")
            element.set(qn("w:color"), edge_color)
        else:
            element.set(qn("w:val"), "nil")
        borders.append(element)
    tbl_pr.insert_element_before(
        borders,
        "w:shd",
        "w:tblLayout",
        "w:tblCellMar",
        "w:tblLook",
        "w:tblCaption",
        "w:tblDescription",
    )


def _accent_line(word, theme: Theme) -> None:
    table = word.add_table(rows=1, cols=1)
    table.alignment = WD_TABLE_ALIGNMENT.LEFT
    table.autofit = False
    table.columns[0].width = Cm(4.0)
    cell = table.cell(0, 0)
    cell.width = Cm(4.0)
    _shade_cell(cell, theme.accent)
    table.rows[0].height = Cm(0.12)
    _table_borders(table, None)


def _field(paragraph, instruction: str, placeholder: str, theme: Theme, *, size: float = 9) -> None:
    run = paragraph.add_run()
    _font(run, theme, size, color=theme.muted)
    begin = OxmlElement("w:fldChar")
    begin.set(qn("w:fldCharType"), "begin")
    instr = OxmlElement("w:instrText")
    instr.set(qn("xml:space"), "preserve")
    instr.text = f" {instruction} "
    separate = OxmlElement("w:fldChar")
    separate.set(qn("w:fldCharType"), "separate")
    text = OxmlElement("w:t")
    text.text = placeholder
    end = OxmlElement("w:fldChar")
    end.set(qn("w:fldCharType"), "end")
    for element in (begin, instr, separate, text, end):
        run._r.append(element)


def _configure_styles(word, theme: Theme) -> None:
    normal = word.styles["Normal"]
    _style_font(normal, theme, _BODY_SIZE, color=theme.text)
    normal.paragraph_format.line_spacing = 1.5
    normal.paragraph_format.space_after = Pt(6)

    heading_specs = {
        "Heading 1": (16, theme.primary, 18, 8),
        "Heading 2": (14, theme.primary_soft, 14, 6),
        "Heading 3": (12, theme.text, 10, 4),
    }
    for name, (size, color, before, after) in heading_specs.items():
        style = word.styles[name]
        _style_font(style, theme, size, bold=True, color=color)
        style.paragraph_format.space_before = Pt(before)
        style.paragraph_format.space_after = Pt(after)
        style.paragraph_format.keep_with_next = True
        style.paragraph_format.first_line_indent = Pt(0)

    for name in ("List Bullet", "List Number"):
        style = word.styles[name]
        _style_font(style, theme, _BODY_SIZE, color=theme.text)
        style.paragraph_format.line_spacing = 1.3
        style.paragraph_format.space_after = Pt(3)

    caption = word.styles["Caption"]
    _style_font(caption, theme, 9, color=theme.muted)
    caption.paragraph_format.space_after = Pt(4)


def _setup_page(word, theme: Theme) -> None:
    section = word.sections[0]
    section.page_width = Mm(210)
    section.page_height = Mm(297)
    section.top_margin = Cm(2.4)
    section.bottom_margin = Cm(2.2)
    section.left_margin = Cm(2.2)
    section.right_margin = Cm(2.2)
    section.header_distance = Cm(1.2)
    section.footer_distance = Cm(1.2)
    section.different_first_page_header_footer = True
    # 首页（封面）不显示页眉页脚
    section.first_page_header.paragraphs[0].text = ""
    section.first_page_footer.paragraphs[0].text = ""


def _setup_header_footer(word, doc: Document, theme: Theme) -> None:
    section = word.sections[0]
    header = section.header.paragraphs[0]
    header.text = ""
    header.alignment = WD_ALIGN_PARAGRAPH.LEFT
    _font(header.add_run(doc.title), theme, 9, color=theme.muted)

    footer = section.footer.paragraphs[0]
    footer.text = ""
    footer.alignment = WD_ALIGN_PARAGRAPH.CENTER
    _font(footer.add_run("第 "), theme, 9, color=theme.muted)
    _field(footer, "PAGE", "1", theme)
    _font(footer.add_run(" 页 / 共 "), theme, 9, color=theme.muted)
    _field(footer, "NUMPAGES", "1", theme)
    _font(footer.add_run(" 页"), theme, 9, color=theme.muted)


def _cover(word, doc: Document, theme: Theme) -> None:
    spacer = word.add_paragraph()
    spacer.paragraph_format.space_after = Pt(150)
    _accent_line(word, theme)

    title = word.add_paragraph()
    title.paragraph_format.space_before = Pt(18)
    title.paragraph_format.space_after = Pt(10)
    _font(title.add_run(doc.title), theme, 30, bold=True, color=theme.primary)

    if doc.subtitle:
        subtitle = word.add_paragraph()
        subtitle.paragraph_format.space_after = Pt(18)
        _font(subtitle.add_run(doc.subtitle), theme, 14, color=theme.muted)

    meta_parts = [part for part in (doc.author, doc.date) if part]
    if meta_parts:
        meta = word.add_paragraph()
        meta.paragraph_format.space_before = Pt(24)
        _font(meta.add_run("　·　".join(meta_parts)), theme, 11, color=theme.muted)

    word.add_page_break()


def _toc_field(paragraph, doc: Document, theme: Theme) -> None:
    """TOC 域 + 静态章节结果。

    Word 打开时会按 updateFields 把结果替换成带页码的目录；LibreOffice 预览
    则直接显示这里写入的章节列表，不会出现「右键更新目录」占位。
    """
    begin_run = paragraph.add_run()
    _font(begin_run, theme, 10, color=theme.text)
    begin = OxmlElement("w:fldChar")
    begin.set(qn("w:fldCharType"), "begin")
    instr = OxmlElement("w:instrText")
    instr.set(qn("xml:space"), "preserve")
    instr.text = ' TOC \\o "1-3" \\h \\z \\u '
    separate = OxmlElement("w:fldChar")
    separate.set(qn("w:fldCharType"), "separate")
    begin_run._r.append(begin)
    begin_run._r.append(instr)
    begin_run._r.append(separate)

    for section in doc.sections:
        line = paragraph.add_run()
        _font(line, theme, 10, color=theme.primary if section.level == 1 else theme.text)
        line.text = "    " * (section.level - 1) + section.heading
        line.add_break()
    note = paragraph.add_run()
    _font(note, theme, 9, color=theme.muted)
    note.text = "（页码在 Word 中自动更新）"

    end_run = paragraph.add_run()
    end = OxmlElement("w:fldChar")
    end.set(qn("w:fldCharType"), "end")
    end_run._r.append(end)


def _toc(word, doc: Document, theme: Theme) -> None:
    if not doc.toc:
        return
    heading = word.add_paragraph()
    heading.paragraph_format.space_after = Pt(12)
    _font(heading.add_run("目录"), theme, 18, bold=True, color=theme.primary)
    _toc_field(word.add_paragraph(), doc, theme)
    word.add_page_break()


def _paragraph(word, text: str, theme: Theme) -> None:
    paragraph = word.add_paragraph()
    paragraph.paragraph_format.first_line_indent = Pt(22)
    paragraph.paragraph_format.line_spacing = 1.5
    paragraph.paragraph_format.space_after = Pt(6)
    _font(paragraph.add_run(text), theme, _BODY_SIZE, color=theme.text)


def _list(word, items: list[str], theme: Theme, *, ordered: bool) -> None:
    style = "List Number" if ordered else "List Bullet"
    for item in items:
        paragraph = word.add_paragraph(style=style)
        paragraph.paragraph_format.line_spacing = 1.3
        paragraph.paragraph_format.space_after = Pt(3)
        _font(paragraph.add_run(item), theme, _BODY_SIZE, color=theme.text)


def _cell_text(cell, text: str, theme: Theme, *, size: float, color: str, bold: bool = False) -> None:
    cell.text = ""
    paragraph = cell.paragraphs[0]
    paragraph.paragraph_format.space_after = Pt(0)
    paragraph.paragraph_format.line_spacing = 1.15
    _font(paragraph.add_run(text), theme, size, bold=bold, color=color)
    cell.vertical_alignment = WD_CELL_VERTICAL_ALIGNMENT.CENTER
    cell.margin_left = Cm(0.15)
    cell.margin_right = Cm(0.15)
    cell.margin_top = Cm(0.06)
    cell.margin_bottom = Cm(0.06)


def _table(word, data: DocTable, theme: Theme) -> None:
    columns = len(data.header)
    table = word.add_table(rows=len(data.rows) + 1, cols=columns)
    table.style = "Table Grid"
    table.alignment = WD_TABLE_ALIGNMENT.CENTER
    table.autofit = False
    width = Cm(_CONTENT_WIDTH_CM / columns)
    for index in range(columns):
        table.columns[index].width = width

    font_size = 9.5 if len(data.rows) <= 15 else 9
    for column, value in enumerate(data.header):
        cell = table.cell(0, column)
        cell.width = width
        _shade_cell(cell, theme.primary)
        _cell_text(cell, str(value), theme, size=font_size, color=theme.on_primary, bold=True)
    for row_index, row in enumerate(data.rows, start=1):
        fill = theme.bg if row_index % 2 == 1 else theme.surface
        for column, value in enumerate(row):
            cell = table.cell(row_index, column)
            cell.width = width
            _shade_cell(cell, fill)
            _cell_text(
                cell,
                "" if value is None else str(value).replace("\n", " "),
                theme,
                size=font_size,
                color=theme.text,
            )

    _table_borders(table, theme.line)
    header_flag = OxmlElement("w:tblHeader")
    table.rows[0]._tr.get_or_add_trPr().append(header_flag)
    word.add_paragraph().paragraph_format.space_after = Pt(2)


def _quote(word, text: str, theme: Theme) -> None:
    table = word.add_table(rows=1, cols=1)
    table.alignment = WD_TABLE_ALIGNMENT.CENTER
    table.autofit = False
    table.columns[0].width = Cm(_CONTENT_WIDTH_CM)
    cell = table.cell(0, 0)
    cell.width = Cm(_CONTENT_WIDTH_CM)
    _shade_cell(cell, theme.surface)
    _table_borders(table, None, left=theme.accent)
    paragraph = cell.paragraphs[0]
    paragraph.paragraph_format.space_after = Pt(0)
    paragraph.paragraph_format.line_spacing = 1.4
    _font(paragraph.add_run(text), theme, _BODY_SIZE, color=theme.primary)
    cell.margin_left = Cm(0.35)
    cell.margin_right = Cm(0.3)
    cell.margin_top = Cm(0.18)
    cell.margin_bottom = Cm(0.18)
    word.add_paragraph().paragraph_format.space_after = Pt(2)


def _code(word, text: str, theme: Theme) -> None:
    table = word.add_table(rows=1, cols=1)
    table.alignment = WD_TABLE_ALIGNMENT.CENTER
    table.autofit = False
    table.columns[0].width = Cm(_CONTENT_WIDTH_CM)
    cell = table.cell(0, 0)
    cell.width = Cm(_CONTENT_WIDTH_CM)
    _shade_cell(cell, theme.surface)
    _table_borders(table, None)
    paragraph = cell.paragraphs[0]
    paragraph.paragraph_format.space_after = Pt(0)
    paragraph.paragraph_format.line_spacing = 1.0
    for index, line in enumerate(text.splitlines()):
        if index:
            paragraph.add_run().add_break()
        _font(paragraph.add_run(line), theme, 9, color=theme.text, font=_CODE_FONT)
    cell.margin_left = Cm(0.25)
    cell.margin_right = Cm(0.25)
    cell.margin_top = Cm(0.15)
    cell.margin_bottom = Cm(0.15)
    word.add_paragraph().paragraph_format.space_after = Pt(2)


def _image(word, path: Path, theme: Theme, *, caption: str, width_cm: float | None) -> None:
    """居中插入图片：默认占满正文宽度，最高 18cm，按像素比例缩放。"""
    try:
        with Image.open(path) as image:
            px_w, px_h = image.size
    except OSError as exc:
        raise ExportError(f"图片无法读取：{path.name}（{exc}）") from exc
    if px_w <= 0 or px_h <= 0:
        raise ExportError(f"图片尺寸非法：{path.name}")
    max_width = _CONTENT_WIDTH_CM
    max_height = 18.0
    width = min(width_cm or max_width, max_width)
    height = width * px_h / px_w
    if height > max_height:
        width = max_height * px_w / px_h
    paragraph = word.add_paragraph()
    paragraph.alignment = WD_ALIGN_PARAGRAPH.CENTER
    paragraph.paragraph_format.space_before = Pt(6)
    paragraph.paragraph_format.space_after = Pt(3)
    try:
        paragraph.add_run().add_picture(str(path), width=Cm(width))
    except Exception as exc:
        raise ExportError(f"图片无法嵌入 DOCX：{path.name}（{exc}）") from exc
    if caption:
        note = word.add_paragraph(style="Caption")
        note.alignment = WD_ALIGN_PARAGRAPH.CENTER
        _font(note.add_run(caption), theme, 9, color=theme.muted)


def _render_block(word, block: DocumentBlock, theme: Theme, asset_root: Path | None) -> None:
    if block.type == "paragraph":
        _paragraph(word, block.text, theme)
    elif block.type == "bullets":
        _list(word, block.items, theme, ordered=False)
    elif block.type == "numbered":
        _list(word, block.items, theme, ordered=True)
    elif block.type == "table":
        if block.caption:
            caption = word.add_paragraph(style="Caption")
            _font(caption.add_run(block.caption), theme, 9, color=theme.muted)
        assert block.table is not None  # models.py 已校验
        _table(word, block.table, theme)
    elif block.type == "quote":
        _quote(word, block.text, theme)
    elif block.type == "code":
        _code(word, block.text, theme)
    elif block.type == "image":
        path = resolve_asset(asset_root, block.image)
        _image(word, path, theme, caption=block.caption, width_cm=block.width_cm)
    else:  # page_break
        word.add_page_break()


def _render_sections(word, doc: Document, theme: Theme, asset_root: Path | None) -> None:
    for index, section in enumerate(doc.sections):
        if section.page_break_before and index > 0:
            word.add_page_break()
        word.add_heading(section.heading, level=section.level)
        for block in section.blocks:
            _render_block(word, block, theme, asset_root)


def render_document(document: Document, output: Path, *, asset_root: Path | None = None) -> dict:
    """把 Document 渲染成 A4 DOCX，返回章节数与主题。

    image 块的图片路径相对 ``asset_root``（任务目录）解析；无图片时可缺省。
    """
    if output.suffix.lower() != ".docx":
        raise ExportError(f"Document 只能输出为 .docx：{output.name}")
    theme = THEMES[document.theme]
    word = WordDocument()
    _setup_page(word, theme)
    _configure_styles(word, theme)
    _cover(word, document, theme)
    _toc(word, document, theme)
    _render_sections(word, document, theme, asset_root)
    _setup_header_footer(word, document, theme)
    word.core_properties.title = document.title
    word.core_properties.author = document.author or "Mosaic"
    if document.subtitle:
        word.core_properties.subject = document.subtitle
    # 打开 Word 时自动更新目录与页码域
    settings = word.settings.element
    update = OxmlElement("w:updateFields")
    update.set(qn("w:val"), "true")
    settings.insert_element_before(
        update,
        "w:hdrShapeDefaults",
        "w:footnotePr",
        "w:endnotePr",
        "w:compat",
        "w:docVars",
        "w:rsids",
        "m:mathPr",
    )
    output.parent.mkdir(parents=True, exist_ok=True)
    word.save(str(output))
    return {"sections": len(document.sections), "theme": document.theme}
