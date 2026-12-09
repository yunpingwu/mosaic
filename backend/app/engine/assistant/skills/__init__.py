"""技能包：``SKILL.md`` 的索引与正文加载。

索引只放 name + description，进静态 system prompt；正文由 ``load_skill`` 按需读取。
技能是仓库内的可信内容，不走外部资料边界；如果以后允许用户上传技能，再按外部内容处理。
"""

from __future__ import annotations

import re
from functools import lru_cache
from pathlib import Path

SKILLS_DIR = Path(__file__).resolve().parent
_SKILL_FILE = "SKILL.md"
_FRONTMATTER_RE = re.compile(r"^---\s*\n(.*?)\n---\s*\n", re.DOTALL)


class SkillError(ValueError):
    """技能不存在/格式非法（客户端可修正）。"""


def _parse(path: Path) -> tuple[dict[str, str], str]:
    text = path.read_text(encoding="utf-8")
    match = _FRONTMATTER_RE.match(text)
    if match is None:
        raise SkillError(f"技能缺少 frontmatter: {path.parent.name}")
    meta: dict[str, str] = {}
    for line in match.group(1).splitlines():
        if ":" not in line:
            continue
        key, value = line.split(":", 1)
        meta[key.strip()] = value.strip().strip("\"'")
    body = text[match.end() :].strip()
    if not meta.get("name") or not meta.get("description"):
        raise SkillError(f"技能缺少 name/description: {path.parent.name}")
    if not body:
        raise SkillError(f"技能正文为空: {path.parent.name}")
    return meta, body


@lru_cache(maxsize=1)
def list_skills() -> tuple[dict[str, str], ...]:
    """扫描技能目录，返回按 name 排序的元数据（正文不在此加载）。"""
    skills: list[dict[str, str]] = []
    if not SKILLS_DIR.is_dir():
        return ()
    for path in sorted(SKILLS_DIR.glob(f"*/{_SKILL_FILE}")):
        try:
            meta, _ = _parse(path)
        except (OSError, SkillError):
            continue
        meta["dir"] = path.parent.name
        skills.append(meta)
    skills.sort(key=lambda item: item["name"])
    return tuple(skills)


def skill_index_text() -> str:
    """静态 system prompt 里的技能索引；没有技能时返回空串。"""
    skills = list_skills()
    if not skills:
        return ""
    lines = [
        "# 可用技能",
        "任务与下面某条描述匹配时，先调用 `load_skill` 读取完整流程；一次只加载一个，不要为简单问题加载技能。",
    ]
    lines.extend(f"- {item['name']}：{item['description']}" for item in skills)
    return "\n".join(lines)


def load_skill_body(name: str) -> str:
    """按逻辑 name 读取正文；不拼路径，避免目录穿越。"""
    for item in list_skills():
        if item["name"] == name:
            path = SKILLS_DIR / item["dir"] / _SKILL_FILE
            _, body = _parse(path)
            return body
    names = "、".join(item["name"] for item in list_skills()) or "（无）"
    raise SkillError(f"没有这个技能：{name!r}；可用：{names}")


__all__ = [
    "SKILLS_DIR",
    "SkillError",
    "list_skills",
    "load_skill_body",
    "skill_index_text",
]
