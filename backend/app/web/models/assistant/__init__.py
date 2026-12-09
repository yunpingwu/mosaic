"""问答助手域 ORM：长期记忆（M1 显式记忆）。

会话状态仍由 LangGraph checkpoint 管理；``memory.user_memories`` 是 Web 业务表，
engine 不直连，写入由 Web 在流结束后完成。
"""

from app.web.models.assistant.memory import UserMemory

__all__ = ["UserMemory"]
