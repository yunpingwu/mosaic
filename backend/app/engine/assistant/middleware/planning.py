"""计划重述：把当前 todo 列表顶回注意力尾部。

Manus 的 todo recitation 经验：长任务里目标容易漂移，靠把计划周期性放回近期上下文
纠偏。这里只追加尾部 SystemMessage，不改 system prompt、不删历史；追加式写入保住
前缀缓存。重述频率由「计划版本变化」或「距上次重述的 AI 回合数」触发。
"""

from __future__ import annotations

from typing import Any

from langchain.agents.middleware import AgentMiddleware
from langchain_core.messages import SystemMessage
from langgraph.runtime import Runtime

from app.engine.assistant.state import AssistantState
from app.engine.core.message_sources import PLAN_RECITATION_SOURCE, is_plan_recitation

# 没有计划变更时，最多隔多少个 AI 回合重述一次；太小会放大 token，太大起不到纠偏作用
RECITE_EVERY_STEPS = 6

_STATUS_LABEL = {
    "pending": "待办",
    "in_progress": "进行中",
    "completed": "已完成",
}


def _render(todos: list[dict]) -> str:
    """把计划渲染成紧凑的尾部指令。"""
    lines = ["# 当前计划", "按计划推进；每完成一步立即用 write_todos 更新状态。"]
    for index, item in enumerate(todos, start=1):
        label = _STATUS_LABEL.get(item.get("status", "pending"), "待办")
        lines.append(f"{index}. [{label}] {item.get('content', '')}")
    return "\n".join(lines)


class PlanRecitationMiddleware(AgentMiddleware[AssistantState]):
    """在模型调用前按需追加计划快照；无计划或无需重述时不动 state。"""

    state_schema = AssistantState

    async def abefore_model(self, state: AssistantState, runtime: Runtime) -> dict[str, Any] | None:
        todos = state.get("todos") or []
        if not todos:
            return None

        version = int(state.get("plan_version") or 0)
        recited = int(state.get("plan_recited_version") or 0)
        messages = state.get("messages") or []
        last_recite = max(
            (index for index, message in enumerate(messages) if is_plan_recitation(message)),
            default=-1,
        )
        ai_since = sum(1 for message in messages[last_recite + 1 :] if message.type == "ai")
        if version == recited and ai_since < RECITE_EVERY_STEPS:
            return None

        return {
            "messages": [
                SystemMessage(
                    content=_render(todos),
                    additional_kwargs={"lc_source": PLAN_RECITATION_SOURCE},
                )
            ],
            "plan_recited_version": version,
        }


__all__ = ["PlanRecitationMiddleware", "RECITE_EVERY_STEPS"]
