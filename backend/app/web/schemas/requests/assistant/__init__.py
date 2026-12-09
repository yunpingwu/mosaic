"""问答助手域请求模型。"""

from app.web.schemas.requests.assistant.chat import ChatRequest, ClarifyAnswerRequest
from app.web.schemas.requests.assistant.memory import MemoryCreateRequest

__all__ = ["ChatRequest", "ClarifyAnswerRequest", "MemoryCreateRequest"]
