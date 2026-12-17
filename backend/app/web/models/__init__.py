"""ORM 模型层：按业务域分包，共享同一个 ``Base``。

auth / ingest / assistant 三个域在当前都有业务表；assistant 的会话 checkpoint
仍由 LangGraph 管理，这里只登记 Web 侧新增的分享快照表。
"""

from app.web.models.assistant import Share
from app.web.models.auth import User, UserSession
from app.web.models.base import Base
from app.web.models.ingest import IngestionTask, KnowledgeBase, KnowledgeDocument

__all__ = ["Base", "IngestionTask", "KnowledgeBase", "KnowledgeDocument", "Share", "User", "UserSession"]
