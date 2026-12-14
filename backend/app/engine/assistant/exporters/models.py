"""结构化产物模型：先让模型产出 Deck/文档/表格，再由 renderer 落盘。

这里只做数据形状与约束校验，版式实现放在 deck.py 等 renderer 里。
约束值对应一页幻灯片的可读性上限（bullet 数、字数、表格行列）：超限时
返回可自愈的中文错误，让模型自己拆页/精简，而不是渲染完再溢出。
"""

from __future__ import annotations

from typing import Literal

from pydantic import BaseModel, ConfigDict, Field, model_validator

SlideLayout = Literal["cover", "section", "bullets", "two_col", "table", "quote", "image", "image_text", "closing"]
ThemeName = Literal["business-blue", "minimal-gray", "warm-sand"]


class TableData(BaseModel):
    """一页表格：表头 + 数据行；列数必须一致，避免渲染时错位。"""

    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True)

    header: list[str] = Field(description="表头，2-6 列")
    rows: list[list[str | int | float | None]] = Field(description="数据行，1-10 行，列数与表头一致；空格用 null")

    @model_validator(mode="after")
    def _check_shape(self) -> TableData:
        if not 2 <= len(self.header) <= 6:
            raise ValueError(f"表格需要 2-6 列，当前 {len(self.header)} 列")
        if not 1 <= len(self.rows) <= 10:
            raise ValueError(f"表格需要 1-10 行数据，当前 {len(self.rows)} 行")
        width = len(self.header)
        for index, row in enumerate(self.rows, start=1):
            if len(row) != width:
                raise ValueError(f"表格第 {index} 行有 {len(row)} 列，表头是 {width} 列，请补齐或删减")
        for cell in [*self.header, *(cell for row in self.rows for cell in row)]:
            text = "" if cell is None else str(cell)
            if len(text) > 24:
                raise ValueError(f"表格单元格「{text[:12]}…」超过 24 字，请精简")
        return self


class Slide(BaseModel):
    """一页幻灯片；不同 layout 只读取各自需要的字段，其余留空即可。"""

    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True)

    layout: SlideLayout = Field(
        description=(
            "版式：cover 封面 / section 章节 / bullets 要点 / two_col 两栏 / table 表格 / quote 引用 / "
            "image 整图 / image_text 左文右图 / closing 结尾"
        )
    )
    title: str = Field(default="", max_length=40, description="页面标题；内容页 ≤30 字，章节页 ≤20 字")
    subtitle: str = Field(default="", max_length=60, description="副标题或来源/日期")
    bullets: list[str] = Field(default_factory=list, description="bullets 页的要点，1-6 条，单条 ≤60 字")
    left_title: str = Field(default="", max_length=20, description="two_col 左栏小标题")
    left: list[str] = Field(default_factory=list, description="two_col 左栏要点，≤4 条")
    right_title: str = Field(default="", max_length=20, description="two_col 右栏小标题")
    right: list[str] = Field(default_factory=list, description="two_col 右栏要点，≤4 条")
    table: TableData | None = Field(default=None, description="table 页的表格数据")
    quote: str = Field(default="", max_length=220, description="quote 页的引用正文")
    image: str = Field(default="", max_length=200, description="image/image_text 页的图片相对路径")
    image_caption: str = Field(default="", max_length=60, description="图片说明（可选）")
    speaker_notes: str = Field(default="", max_length=500, description="演讲者备注，写进 PPT notes")

    @model_validator(mode="after")
    def _check_layout_fields(self) -> Slide:
        if self.layout in ("cover", "section", "bullets", "two_col", "table", "image", "image_text", "closing") and not self.title:
            raise ValueError(f"{self.layout} 页必须有 title")
        title_limit = {"cover": 40, "section": 20, "closing": 16}.get(self.layout, 30)
        if len(self.title) > title_limit:
            raise ValueError(f"{self.layout} 页标题最多 {title_limit} 字，当前 {len(self.title)} 字")
        if len(self.bullets) > 6:
            raise ValueError(f"bullets 最多 6 条，当前 {len(self.bullets)} 条")
        if len(self.left) > 4 or len(self.right) > 4:
            raise ValueError("two_col 每栏最多 4 条")
        if self.layout in ("image", "image_text") and not self.image:
            raise ValueError(f"{self.layout} 页必须提供 image（先用 image_import 导入）")
        if self.layout in ("bullets", "image_text"):
            if not self.bullets:
                raise ValueError(f"{self.layout} 页至少需要 1 条 bullets")
            if self.layout == "image_text" and len(self.bullets) > 4:
                raise ValueError(f"image_text 最多 4 条 bullets，当前 {len(self.bullets)} 条")
            for item in self.bullets:
                if not item:
                    raise ValueError(f"{self.layout} 不能包含空条目")
                if len(item) > 60:
                    raise ValueError(f"{self.layout} 单条最多 60 字：「{item[:12]}…」有 {len(item)} 字")
        if self.layout == "two_col":
            if not self.left and not self.right:
                raise ValueError("two_col 页至少需要 left 或 right 内容")
            for item in [*self.left, *self.right]:
                if not item:
                    raise ValueError("two_col 不能包含空条目")
                if len(item) > 60:
                    raise ValueError(f"two_col 单条最多 60 字：「{item[:12]}…」有 {len(item)} 字")
        if self.layout == "table" and self.table is None:
            raise ValueError("table 页必须提供 table（header + rows）")
        if self.layout == "quote" and not self.quote:
            raise ValueError("quote 页必须提供 quote")
        return self


class Deck(BaseModel):
    """一份演示文稿；slides 顺序就是放映顺序。"""

    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True)

    title: str = Field(max_length=60, description="演示文稿标题")
    subtitle: str = Field(default="", max_length=80, description="副标题")
    theme: ThemeName = Field(default="business-blue", description="主题配色")
    slides: list[Slide] = Field(description="按放映顺序排列的页面，1-30 页")

    @model_validator(mode="after")
    def _check_deck(self) -> Deck:
        if not self.title:
            raise ValueError("deck.title 不能为空")
        if not self.slides:
            raise ValueError("slides 至少需要 1 页")
        if len(self.slides) > 30:
            raise ValueError(f"slides 最多 30 页，当前 {len(self.slides)} 页")
        return self


DocumentBlockType = Literal["paragraph", "bullets", "numbered", "table", "quote", "code", "image", "page_break"]


class DocTable(BaseModel):
    """报告里的表格：比 PPT 表格允许更多行列与更长单元格。"""

    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True)

    header: list[str] = Field(description="表头，2-8 列")
    rows: list[list[str | int | float | None]] = Field(description="数据行，1-30 行，列数与表头一致")

    @model_validator(mode="after")
    def _check_shape(self) -> DocTable:
        if not 2 <= len(self.header) <= 8:
            raise ValueError(f"表格需要 2-8 列，当前 {len(self.header)} 列")
        if not 1 <= len(self.rows) <= 30:
            raise ValueError(f"表格需要 1-30 行数据，当前 {len(self.rows)} 行")
        width = len(self.header)
        for index, row in enumerate(self.rows, start=1):
            if len(row) != width:
                raise ValueError(f"表格第 {index} 行有 {len(row)} 列，表头是 {width} 列，请补齐或删减")
        for cell in [*self.header, *(cell for row in self.rows for cell in row)]:
            if len("" if cell is None else str(cell)) > 200:
                raise ValueError("表格单元格最多 200 字，请精简或在正文展开")
        return self


class DocumentBlock(BaseModel):
    """报告正文块；type 决定读取哪些字段，其余留空。"""

    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True)

    type: DocumentBlockType = Field(description="段落 / 列表 / 表格 / 引用 / 代码 / 图片 / 分页")
    text: str = Field(default="", description="段落、引用或代码正文")
    items: list[str] = Field(default_factory=list, description="bullets/numbered 列表项")
    table: DocTable | None = Field(default=None, description="table 块的表格数据")
    language: str = Field(default="", max_length=20, description="代码语言（可选）")
    caption: str = Field(default="", max_length=80, description="表格/图片标题（可选）")
    image: str = Field(default="", max_length=200, description="image 块的图片相对路径")
    width_cm: float | None = Field(default=None, ge=4, le=16, description="image 块图片宽度 4-16cm（可选，按比例约束）")

    @model_validator(mode="after")
    def _check_type_fields(self) -> DocumentBlock:
        if self.type in ("paragraph", "quote", "code") and not self.text:
            raise ValueError(f"{self.type} 块必须有 text")
        if len(self.text) > 5000 and self.type == "paragraph":
            raise ValueError("paragraph 最多 5000 字，请拆成多段")
        if len(self.text) > 1000 and self.type == "quote":
            raise ValueError("quote 最多 1000 字")
        if len(self.text) > 3000 and self.type == "code":
            raise ValueError("code 最多 3000 字")
        if self.type in ("bullets", "numbered"):
            if not self.items:
                raise ValueError(f"{self.type} 至少需要 1 项")
            if len(self.items) > 12:
                raise ValueError(f"{self.type} 最多 12 项，当前 {len(self.items)} 项")
            for item in self.items:
                if not item:
                    raise ValueError(f"{self.type} 不能包含空项")
                if len(item) > 150:
                    raise ValueError(f"{self.type} 单项最多 150 字：「{item[:12]}…」")
        if self.type == "table" and self.table is None:
            raise ValueError("table 块必须提供 table")
        if self.type == "image" and not self.image:
            raise ValueError("image 块必须提供 image（先用 image_import 导入）")
        return self


class DocumentSection(BaseModel):
    """报告一章/一节；heading + level 会进入目录。"""

    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True)

    heading: str = Field(max_length=80, description="章节标题")
    level: int = Field(ge=1, le=3, description="标题层级 1-3")
    blocks: list[DocumentBlock] = Field(default_factory=list, description="本章内容块，最多 50 个")
    page_break_before: bool = Field(default=False, description="本章是否另起一页")

    @model_validator(mode="after")
    def _check_section(self) -> DocumentSection:
        if not self.heading:
            raise ValueError("section.heading 不能为空")
        if len(self.blocks) > 50:
            raise ValueError(f"单章最多 50 个内容块，当前 {len(self.blocks)} 个")
        return self


class Document(BaseModel):
    """一份 DOCX 报告：封面 + 目录 + 若干章节。"""

    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True)

    title: str = Field(max_length=80, description="报告标题（封面）")
    subtitle: str = Field(default="", max_length=100, description="副标题（封面）")
    author: str = Field(default="", max_length=40, description="作者/机构（封面）")
    date: str = Field(default="", max_length=40, description="日期（封面）")
    theme: ThemeName = Field(default="business-blue", description="主题配色")
    toc: bool = Field(default=True, description="是否生成目录页")
    sections: list[DocumentSection] = Field(description="按顺序排列的章节，1-30 章")

    @model_validator(mode="after")
    def _check_document(self) -> Document:
        if not self.title:
            raise ValueError("document.title 不能为空")
        if not self.sections:
            raise ValueError("sections 至少需要 1 章")
        if len(self.sections) > 30:
            raise ValueError(f"sections 最多 30 章，当前 {len(self.sections)} 章")
        return self


SheetCell = str | int | float | bool | None
ColumnType = Literal["text", "integer", "number", "currency", "percent", "date"]
_INVALID_SHEET_CHARS = set("[]:*?/\\")


class SheetColumn(BaseModel):
    """工作表的一列：表头 + 数据类型 + 可选宽度/数字格式。"""

    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True)

    header: str = Field(max_length=40, description="列标题")
    type: ColumnType = Field(default="text", description="text/integer/number/currency/percent/date")
    format: str = Field(default="", max_length=30, description="自定义 Excel 数字格式（可选）")
    width: float | None = Field(default=None, ge=5, le=60, description="列宽 5-60（可选，缺省自动）")

    @model_validator(mode="after")
    def _check_column(self) -> SheetColumn:
        if not self.header:
            raise ValueError("column.header 不能为空")
        return self


class Sheet(BaseModel):
    """一个工作表：首行表头 + 数据行 + 可选汇总行。"""

    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True)

    name: str = Field(max_length=31, description="工作表名（Excel 限 31 字符）")
    columns: list[SheetColumn] = Field(description="列定义，1-20 列")
    rows: list[list[SheetCell]] = Field(default_factory=list, description="数据行，0-500 行")
    freeze_header: bool = Field(default=True, description="冻结首行")
    auto_filter: bool = Field(default=True, description="表头自动筛选")
    footer_rows: list[list[SheetCell]] = Field(default_factory=list, description="汇总行，0-5 行，列数与表头一致")

    @model_validator(mode="after")
    def _check_sheet(self) -> Sheet:
        if not self.name:
            raise ValueError("sheet.name 不能为空")
        bad = [char for char in self.name if char in _INVALID_SHEET_CHARS]
        if bad:
            raise ValueError(f"sheet.name 不能包含 {''.join(bad)!r}")
        if self.name.startswith("'") or self.name.endswith("'"):
            raise ValueError("sheet.name 不能以单引号开头或结尾")
        if not 1 <= len(self.columns) <= 20:
            raise ValueError(f"工作表需要 1-20 列，当前 {len(self.columns)} 列")
        headers = [column.header for column in self.columns]
        duplicates = {header for header in headers if headers.count(header) > 1}
        if duplicates:
            raise ValueError(f"列标题重复：{'、'.join(sorted(duplicates))}")
        if len(self.rows) > 500:
            raise ValueError(f"单表最多 500 行数据，当前 {len(self.rows)} 行")
        width = len(self.columns)
        for index, row in enumerate(self.rows, start=1):
            if len(row) != width:
                raise ValueError(f"第 {index} 行有 {len(row)} 列，表头是 {width} 列，请补齐或删减")
            for cell in row:
                if isinstance(cell, str) and len(cell) > 500:
                    raise ValueError(f"第 {index} 行有单元格超过 500 字，请拆分")
        if len(self.footer_rows) > 5:
            raise ValueError(f"汇总行最多 5 行，当前 {len(self.footer_rows)} 行")
        for index, row in enumerate(self.footer_rows, start=1):
            if len(row) != width:
                raise ValueError(f"汇总第 {index} 行有 {len(row)} 列，表头是 {width} 列")
        return self


class Workbook(BaseModel):
    """一份 XLSX：一个或多个工作表。"""

    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True)

    title: str = Field(default="", max_length=80, description="工作簿标题（元数据）")
    theme: ThemeName = Field(default="business-blue", description="主题配色")
    sheets: list[Sheet] = Field(description="工作表，1-10 个")

    @model_validator(mode="after")
    def _check_workbook(self) -> Workbook:
        if not 1 <= len(self.sheets) <= 10:
            raise ValueError(f"工作表需要 1-10 个，当前 {len(self.sheets)} 个")
        names = [sheet.name.lower() for sheet in self.sheets]
        duplicates = {name for name in names if names.count(name) > 1}
        if duplicates:
            raise ValueError(f"工作表名重复：{'、'.join(sorted(duplicates))}")
        return self
