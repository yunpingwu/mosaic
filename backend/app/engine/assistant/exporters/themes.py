"""产物主题：PPT / DOCX / XLSX 共用的颜色与字体。

主题只放设计 token，不掺排版逻辑；各 renderer 自己决定字号、间距与版式。
这样新增格式时不会各抄一套色值，预览和导出也能保持一致。
"""

from __future__ import annotations

from dataclasses import dataclass


@dataclass(frozen=True)
class Theme:
    primary: str
    primary_soft: str
    accent: str
    text: str
    muted: str
    bg: str
    surface: str
    on_primary: str
    on_primary_muted: str
    line: str
    font_latin: str = "Arial"
    font_cn: str = "Microsoft YaHei"


THEMES = {
    "business-blue": Theme(
        primary="1F3864",
        primary_soft="2F5597",
        accent="C55A11",
        text="1F2937",
        muted="6B7280",
        bg="FFFFFF",
        surface="F2F5FA",
        on_primary="FFFFFF",
        on_primary_muted="D6E4F0",
        line="D9E2F3",
    ),
    "minimal-gray": Theme(
        primary="111827",
        primary_soft="374151",
        accent="2563EB",
        text="111827",
        muted="6B7280",
        bg="FFFFFF",
        surface="F5F5F5",
        on_primary="FFFFFF",
        on_primary_muted="E5E7EB",
        line="E5E7EB",
    ),
    "warm-sand": Theme(
        primary="7C2D12",
        primary_soft="9A3412",
        accent="D97706",
        text="292524",
        muted="78716C",
        bg="FFFBF5",
        surface="F5EFE6",
        on_primary="FFFFFF",
        on_primary_muted="F5E6D3",
        line="E7D8C9",
    ),
}

__all__ = ["THEMES", "Theme"]
