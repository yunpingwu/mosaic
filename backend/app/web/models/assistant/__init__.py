"""助手域 ORM：对话分享快照。

会话状态仍由 LangGraph checkpoint 管理，长期记忆由 ``AsyncPostgresStore`` 管理
（``memory_store`` schema）；``assistant.shares`` 是 Web 侧唯一业务表，存公开分享
用的快照，不随会话变化。
"""

from app.web.models.assistant.share import Share

__all__ = ["Share"]
