"""助手与 Trace 共用的工具结果语义，不改变 LangChain 的二值执行状态。"""

from typing import Literal

from langchain_core.messages import ToolMessage

ToolOutcome = Literal["success", "empty", "unchanged", "partial", "pending", "rejected", "cancelled", "error", "unknown"]


def rejected(message: ToolMessage) -> bool:
    """兼容官方 HITL 拒绝回执和旧的发布拒绝记录。"""
    return getattr(message, "artifact", None) == {"type": "python_rejected"} or (
        getattr(message, "status", None) == "error" and message.text.startswith(f"User rejected the tool call for `{message.name}` with id ")
    )


def tool_outcome(message: ToolMessage) -> ToolOutcome:
    artifact = getattr(message, "artifact", None)
    data = artifact if isinstance(artifact, dict) else {}
    kind = data.get("type")
    if rejected(message):
        return "rejected"
    if kind in ("cancelled", "python_cancelled"):
        return "cancelled"
    if kind == "unknown":
        return "unknown"
    if getattr(message, "status", None) == "error":
        return "error"
    if kind == "python_pending":
        return "pending"
    if data.get("partial"):
        return "partial"
    if data.get("empty"):
        return "empty"
    if data.get("change") == "unchanged":
        return "unchanged"
    return "success"
