"""技能工具：按需加载 SKILL.md 正文。"""

from __future__ import annotations

from app.engine.assistant.skills import SkillError, list_skills, load_skill_body
from app.engine.assistant.tools.receipts import receipt_tool
from app.engine.core import logger
from app.engine.trace import mark_tool


@receipt_tool
async def load_skill(name: str) -> tuple[str, dict]:
    """读取一个技能包的完整操作流程；只在系统提示的技能索引里有匹配时调用。

    一次只加载一个技能；简单问题不要加载。技能正文会进入当前对话，按其中的流程
    使用知识库/联网/文件工具，不要把它当成检索片段。
    """
    try:
        body = load_skill_body(name)
    except SkillError as exc:
        return f"（{exc}）", {}
    mark_tool(skill=name, chars=len(body))
    logger.info(f"load_skill({name}) → {len(body)} 字符")
    return body, {"type": "skill", "name": name}


__all__ = ["load_skill"]


def available_skills() -> list[str]:
    """供测试/调试查看当前技能名。"""
    return [item["name"] for item in list_skills()]
