"""问答助手域路由：对话、产物文件与会话查询。"""

from fastapi import APIRouter

from app.web.api.assistant.artifacts import router as artifacts_router
from app.web.api.assistant.attachments import router as attachments_router
from app.web.api.assistant.chat import router as chat_router
from app.web.api.assistant.memories import router as memories_router
from app.web.api.assistant.sessions import router as sessions_router
from app.web.api.assistant.shares import router as shares_router

router = APIRouter()
router.include_router(chat_router)
router.include_router(artifacts_router)
router.include_router(attachments_router)
router.include_router(memories_router)
router.include_router(sessions_router)
router.include_router(shares_router)

__all__ = ["router"]
