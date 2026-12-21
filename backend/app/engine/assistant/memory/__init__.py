"""智能体运行时记忆包：记录契约、Store 读写、轮首加载与工具写入/召回。

Web 面板的业务规则在 ``web/services/assistant/memory.py``，只复用这里的契约、
Store 封装和运行时写入，不把面板逻辑塞进运行时。
"""

from app.engine.assistant.memory.runtime import MemoryRuntime
from app.engine.assistant.memory.schema import (
    MAX_CONTENT_CHARS,
    MEMORY_KINDS,
    MEMORY_STATUSES,
    MemoryValidationError,
    build_memory_record,
    normalize_memory,
    now_iso,
    validate_memory,
)
from app.engine.assistant.memory.store import MemoryStore, memory_namespace

__all__ = [
    "MAX_CONTENT_CHARS",
    "MEMORY_KINDS",
    "MEMORY_STATUSES",
    "MemoryRuntime",
    "MemoryStore",
    "MemoryValidationError",
    "build_memory_record",
    "memory_namespace",
    "normalize_memory",
    "now_iso",
    "validate_memory",
]
