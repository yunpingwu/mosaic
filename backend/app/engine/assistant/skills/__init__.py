"""技能包：``SKILL.md`` 的索引与正文加载。

索引只放 name + description，进静态 system prompt；正文由 ``load_skill`` 按需读取。
技能是仓库内的可信内容，不走外部资料边界；如果以后允许用户上传技能，再按外部内容处理。
"""

from __future__ import annotations

import re
from functools import lru_cache
from pathlib import Path

import yaml
from pydantic import ValidationError

from app.engine.assistant.skills.schema import SkillSpec

SKILLS_DIR = Path(__file__).resolve().parent
_SKILL_FILE = "SKILL.md"
_FRONTMATTER_RE = re.compile(r"^---\s*\n(.*?)\n---\s*\n", re.DOTALL)


class SkillError(ValueError):
    """技能不存在/格式非法（客户端可修正）。"""


def _parse(path: Path) -> tuple[SkillSpec, str]:
    text = path.read_text(encoding="utf-8")
    match = _FRONTMATTER_RE.match(text)
    if match is None:
        raise SkillError(f"技能缺少 frontmatter: {path.parent.name}")
    try:
        spec = SkillSpec.model_validate(yaml.safe_load(match.group(1)))
    except (yaml.YAMLError, ValidationError) as exc:
        raise SkillError(f"技能元数据无效: {path}: {exc}") from exc
    body = text[match.end() :].strip()
    if not body:
        raise SkillError(f"技能正文为空: {path.parent.name}")
    return spec, body


@lru_cache(maxsize=1)
def list_skills() -> tuple[dict, ...]:
    """建图时校验全部声明。索引只渲染名称和简介。"""
    skills = {}
    for path in sorted(SKILLS_DIR.glob(f"*/{_SKILL_FILE}")):
        spec, _ = _parse(path)
        if spec.name in skills:
            raise SkillError(f"技能名称重复: {spec.name}")
        skills[spec.name] = {**spec.model_dump(), "dir": path.parent.name}
    return tuple(skills[name] for name in sorted(skills))


def skill_index_text() -> str:
    """静态 system prompt 里的技能索引；没有技能时返回空串。"""
    skills = list_skills()
    if not skills:
        return ""
    lines = [
        "# 可用技能",
        "使用专业工具前必须在本轮先单独调用 `load_skill` 加载对应技能，等待工具返回后再调用。简单问题直接回答。",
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
