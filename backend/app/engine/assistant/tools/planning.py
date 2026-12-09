"""计划工具：维护本轮/跨轮的 todo 列表。

计划只放 state（可 checkpoint），正文重述由 ``PlanRecitationMiddleware`` 负责；
工具本身不写文件，也不把计划塞进 system prompt。
"""

from __future__ import annotations

from typing import Annotated, Any, Literal

from langchain_core.messages import ToolMessage
from langchain_core.tools import InjectedToolCallId, tool
from langgraph.prebuilt import InjectedState
from langgraph.types import Command
from pydantic import BaseModel, Field

# 计划条目上限：再多会稀释注意力，也会让每轮重述变贵
MAX_TODOS = 12


class TodoItem(BaseModel):
    """一条计划：内容 + 三态状态。"""

    content: str = Field(..., min_length=1, max_length=200, description="任务内容，具体可执行")
    status: Literal["pending", "in_progress", "completed"] = Field(
        default="pending", description="pending / in_progress / completed"
    )


def _todo_message(tool_call_id: str, content: str, todos: list[dict] | None = None) -> Command[Any]:
    """构造工具回执；artifact 带计划快照，供 SSE 发 todo 事件与历史回显。"""
    artifact = {"type": "todo", "todos": todos or []}
    return Command(
        update={
            "messages": [
                ToolMessage(
                    content=content,
                    tool_call_id=tool_call_id,
                    name="write_todos",
                    artifact=artifact,
                )
            ]
        }
    )


@tool
def write_todos(
    todos: list[TodoItem],
    tool_call_id: Annotated[str, InjectedToolCallId],
    plan_version: Annotated[int, InjectedState("plan_version")] = 0,
) -> Command[Any]:
    """为复杂任务建立或更新计划。一次提交完整列表，不要只提交增量。

    3 步以上、需要顺序推进的任务才用；简单问答不要调用。每完成一步立即更新状态；
    未完成的任务保持 pending/in_progress，不要把没做完的标成 completed。
    """
    payload = [item.model_dump(mode="json") for item in todos]
    if len(payload) > MAX_TODOS:
        return _todo_message(
            tool_call_id,
            f"（计划最多 {MAX_TODOS} 项，当前 {len(payload)} 项；请合并/删减后重新提交）",
        )
    # 计划变更即递增版本；PlanRecitationMiddleware 据此把最新计划顶回注意力尾部
    return Command(
        update={
            "todos": payload,
            "plan_version": int(plan_version or 0) + 1,
            "messages": [
                ToolMessage(
                    content=f"已更新计划（{len(payload)} 项）",
                    tool_call_id=tool_call_id,
                    name="write_todos",
                    artifact={"type": "todo", "todos": payload, "plan_version": int(plan_version or 0) + 1},
                )
            ],
        }
    )


__all__ = ["MAX_TODOS", "TodoItem", "write_todos"]
