"""轮边界状态压缩：把已压消息归档后从 checkpoint 移除。

压缩中间件仍负责生成回顾与设水位线（``compacted_upto``）；本件在下一钩子把水位线
之前的消息写线程归档，再用 ``RemoveMessage`` 真删。归档失败则放弃删除——宁可保留
全量 state，也不能让回显丢历史。
"""

from __future__ import annotations

from typing import Any

from langchain.agents.middleware import AgentMiddleware
from langchain_core.messages import RemoveMessage
from langgraph.runtime import Runtime

from app.engine.assistant.state import AssistantState
from app.engine.core import logger, thread_archive
from app.engine.core.message_sources import is_summary_message


class StateArchiveMiddleware(AgentMiddleware[AssistantState]):
    """水位线存在时归档并删除旧消息；没有水位线/归档失败都不动 state。"""

    state_schema = AssistantState

    async def abefore_agent(self, state: AssistantState, runtime: Runtime) -> dict[str, Any] | None:
        bookmark = state.get("compacted_upto")
        if not bookmark:
            return None
        messages = state.get("messages") or []
        index = next((i for i, message in enumerate(messages) if message.id == bookmark), None)
        if index is None:
            return None
        user_id = state.get("user_id")
        task_id = state.get("task_id")
        if not user_id or not task_id:
            return None

        removable = [message for message in messages[: index + 1] if message.id]
        archived = [message for message in removable if not is_summary_message(message)]
        try:
            thread_archive.append_messages(user_id, task_id, archived)
        except Exception as exc:
            logger.warning(f"线程归档失败，保留 state 不删消息（thread={user_id}:{task_id}）: {exc}")
            return None

        if not removable:
            return None
        logger.info(
            f"状态压缩：归档 {len(archived)} 条并移出 checkpoint（thread={user_id}:{task_id}）"
        )
        return {"messages": [RemoveMessage(id=message.id) for message in removable]}


__all__ = ["StateArchiveMiddleware"]
