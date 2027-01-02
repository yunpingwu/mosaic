"""技能包：静态索引、按需加载与未知/穿越名的可自愈提示。"""

import asyncio

import pytest

from app.engine.assistant.skills import SkillError, list_skills, load_skill_body, skill_index_text
from app.engine.assistant.tools.implementations.skills import load_skill

_EXPECTED = {"course-study", "literature-review", "report-writing", "presentation", "spreadsheet"}


def test_skill_catalog_and_index() -> None:
    names = {item["name"] for item in list_skills()}
    assert _EXPECTED <= names
    index = skill_index_text()
    assert "可用技能" in index
    for name in _EXPECTED:
        assert name in index


def test_load_skill_body() -> None:
    body = load_skill_body("course-study")
    assert "课程学习" in body
    assert "knowledge_outline" in body
    for name in _EXPECTED:
        assert "write_todos" not in load_skill_body(name)


def test_unknown_or_traversal_name_raises() -> None:
    with pytest.raises(SkillError, match="没有这个技能"):
        load_skill_body("../course-study")
    with pytest.raises(SkillError, match="没有这个技能"):
        load_skill_body("not-exist")


def test_load_skill_tool_returns_hint_for_unknown() -> None:
    out = asyncio.run(load_skill.ainvoke({"name": "not-exist"}))
    assert "没有这个技能" in out and "course-study" in out


def test_load_skill_tool_returns_body() -> None:
    out = asyncio.run(load_skill.ainvoke({"name": "literature-review"}))
    assert "文献调研" in out and "来源" in out
