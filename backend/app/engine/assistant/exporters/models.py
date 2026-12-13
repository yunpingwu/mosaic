"""结构化产物模型：先让模型产出 Deck/文档/表格，再由 renderer 落盘。

这里只做数据形状与约束校验，版式实现放在 deck.py 等 renderer 里。
约束值对应一页幻灯片的可读性上限（bullet 数、字数、表格行列）：超限时
返回可自愈的中文错误，让模型自己拆页/精简，而不是渲染完再溢出。
"""

from __future__ import annotations

from typing import Literal

from pydantic import BaseModel, ConfigDict, Field, model_validator

SlideLayout = Literal["cover", "section", "bullets", "two_col", "table", "quote", "closing"]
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
        description="版式：cover 封面 / section 章节 / bullets 要点 / two_col 两栏 / table 表格 / quote 引用 / closing 结尾"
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
    speaker_notes: str = Field(default="", max_length=500, description="演讲者备注，写进 PPT notes")

    @model_validator(mode="after")
    def _check_layout_fields(self) -> Slide:
        if self.layout in ("cover", "section", "bullets", "two_col", "table", "closing") and not self.title:
            raise ValueError(f"{self.layout} 页必须有 title")
        title_limit = {"cover": 40, "section": 20, "closing": 16}.get(self.layout, 30)
        if len(self.title) > title_limit:
            raise ValueError(f"{self.layout} 页标题最多 {title_limit} 字，当前 {len(self.title)} 字")
        if len(self.bullets) > 6:
            raise ValueError(f"bullets 最多 6 条，当前 {len(self.bullets)} 条")
        if len(self.left) > 4 or len(self.right) > 4:
            raise ValueError("two_col 每栏最多 4 条")
        if self.layout == "bullets":
            if not self.bullets:
                raise ValueError("bullets 页至少需要 1 条 bullets")
            for item in self.bullets:
                if not item:
                    raise ValueError("bullets 不能包含空条目")
                if len(item) > 60:
                    raise ValueError(f"bullets 单条最多 60 字：「{item[:12]}…」有 {len(item)} 字")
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
