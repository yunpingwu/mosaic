"""SSE、历史回显与按需读取共用的工具结果视图。"""

import hashlib
from pathlib import Path

from langchain_core.messages import ToolMessage

from app.engine.core.safety import strip_boundary

DISPLAY_CHARS = 2000


def display_text(message: ToolMessage) -> str:
    artifact = message.artifact if isinstance(getattr(message, "artifact", None), dict) else {}
    return str(artifact.get("content") or strip_boundary(str(message.content)))


def result_filename(message: ToolMessage) -> str | None:
    artifact = message.artifact if isinstance(getattr(message, "artifact", None), dict) else {}
    value = artifact.get("full_path")
    if not isinstance(value, str):
        return None
    # 旧绝对路径只取末段，分叉、迁移后以当前会话工作区为准。
    path = Path(value)
    return path.name if path.parent.name == "tool_results" and path.suffix == ".md" else None


def result_id(message: ToolMessage) -> str:
    # SSE 早于图分配消息 ID，使用稳定的文件名或内联正文定位。同文可共用标识。
    name = result_filename(message)
    key = f"file:{name}" if name else "inline:" + display_text(message)
    return hashlib.sha256(key.encode()).hexdigest()


def result_view(message: ToolMessage) -> dict:
    text = display_text(message)
    if len(text) <= DISPLAY_CHARS and not result_filename(message):
        return {"content": text}
    return {
        "content": text[:DISPLAY_CHARS] + ("…" if len(text) > DISPLAY_CHARS else ""),
        "result_id": result_id(message),
    }
