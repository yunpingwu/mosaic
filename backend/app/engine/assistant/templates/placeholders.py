"""跨格式的占位符识别：Jinja2、方括号、中文方括号。"""

from __future__ import annotations

import re

_JINJA_RE = re.compile(r"{{\s*([^{}]+?)\s*}}|{%\s*([^{}]+?)\s*%}")
_BRACKET_RE = re.compile(r"\[([^\[\]\n]{1,40})\]")
_CN_BRACKET_RE = re.compile(r"【([^【】\n]{1,40})】")


def find_placeholders(text: str) -> list[dict[str, str]]:
    """从一段文本里抽取占位符；同一名字只保留首次出现的语法。"""
    found: dict[str, str] = {}
    for match in _JINJA_RE.finditer(text):
        name = (match.group(1) or match.group(2) or "").strip()
        if name:
            found.setdefault(name, "jinja")
    for match in _BRACKET_RE.finditer(text):
        name = match.group(1).strip()
        if name:
            found.setdefault(name, "bracket")
    for match in _CN_BRACKET_RE.finditer(text):
        name = match.group(1).strip()
        if name:
            found.setdefault(name, "cn_bracket")
    return [{"name": name, "syntax": syntax} for name, syntax in found.items()]


def field_mapping(data: dict) -> dict[str, str]:
    """把 ``fields``（或扁平标量）映射成各语法 token；用于非 docxtpl 的简单替换。"""
    fields = data.get("fields")
    if not isinstance(fields, dict):
        fields = {key: value for key, value in data.items() if not isinstance(value, (dict, list))}
    mapping: dict[str, str] = {}
    for key, value in fields.items():
        mapping[f"{{{{{key}}}}}"] = str(value)
        mapping[f"{{{{ {key} }}}}"] = str(value)
        mapping[f"{{{key}}}"] = str(value)
        mapping[f"[{key}]"] = str(value)
        mapping[f"【{key}】"] = str(value)
    return mapping


__all__ = ["find_placeholders", "field_mapping"]
