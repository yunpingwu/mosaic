"""问答助手域请求模型。"""

from app.web.schemas.requests.assistant.chat import ChatRequest, ClarifyAnswerRequest
from app.web.schemas.requests.assistant.memory import (
    MemoryCreateRequest,
    MemoryKind,
    MemoryStatus,
    MemoryUpdateRequest,
)
from app.web.schemas.requests.assistant.sessions import (
    ForkRequest,
    TrimRequest,
    TruncateRequest,
)
from app.web.schemas.requests.assistant.share import ShareCreateRequest

__all__ = [
    "ChatRequest",
    "ClarifyAnswerRequest",
    "ForkRequest",
    "MemoryCreateRequest",
    "MemoryKind",
    "MemoryStatus",
    "MemoryUpdateRequest",
    "ShareCreateRequest",
    "TrimRequest",
    "TruncateRequest",
]
