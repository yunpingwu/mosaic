"""从已执行工具的交付凭证提取引用，兼容旧版纯文本成功回执。"""

from __future__ import annotations

from pathlib import PurePosixPath

from app.engine.assistant.workspace.changes import visible
from app.engine.core.message_sources import is_summary_message

_LEGACY = {"write_file": ("已写入",), "append_file": ("已向 ", "已追加"), "edit_file": ("已替换 ",)}


def _entry(rel_path: str, filename: str | None, fmt: str | None) -> dict:
    path = PurePosixPath(rel_path)
    return {
        "filename": filename or path.name,
        "rel_path": path.as_posix(),
        "format": (fmt or path.suffix.lstrip(".")).strip().lower(),
    }


def artifact_refs_from_tool(message, tool_call: dict | None = None) -> list[dict]:
    if getattr(message, "status", "success") != "success":
        return []
    artifact = getattr(message, "artifact", None)
    if isinstance(artifact, dict):
        items = artifact.get("items") if artifact.get("type") == "artifacts" else [artifact]
        refs = []
        for item in items if isinstance(items, list) else []:
            if not isinstance(item, dict) or item.get("type") != "artifact" or item.get("change") not in (None, "created", "modified"):
                continue
            # 只有缺少路径的旧回执允许从文件名恢复，不能为隐藏路径绕过过滤。
            name = str(item.get("rel_path") or item.get("filename") or "")
            if visible(name):
                refs.append(_entry(name, None, str(item.get("format") or "")))
        return refs
    if not isinstance(tool_call, dict):
        return []
    name = tool_call.get("name")
    if name not in _LEGACY or message.name != name or not str(message.content).startswith(_LEGACY[name]):
        return []
    filename = str((tool_call.get("args") or {}).get("filename") or "")
    return [_entry(filename, None, None)] if visible(filename) else []


def artifact_ref_from_tool(message, tool_call: dict | None) -> dict | None:
    return next(iter(artifact_refs_from_tool(message, tool_call)), None)


def collect_artifacts(messages: list) -> list[dict]:
    """按出现顺序归集一段消息里的产物引用，同一路径只保留首次出现。"""
    calls: dict[str, dict] = {}
    items: list[dict] = []
    seen: set[str] = set()
    for message in messages:
        if message.type == "ai":
            for call in getattr(message, "tool_calls", None) or []:
                if isinstance(call, dict) and call.get("id"):
                    calls[str(call["id"])] = call
        elif message.type == "tool":
            call = calls.get(str(getattr(message, "tool_call_id", "") or ""))
            for ref in artifact_refs_from_tool(message, call):
                if ref["rel_path"] not in seen:
                    seen.add(ref["rel_path"])
                    items.append(ref)
    return items


def current_turn_messages(messages: list) -> list:
    """本轮消息切片：最后一条非摘要用户消息之后；摘要回顾不算轮边界。"""
    for index in range(len(messages) - 1, -1, -1):
        message = messages[index]
        if message.type == "human" and not is_summary_message(message):
            return messages[index + 1 :]
    return messages


__all__ = ["artifact_refs_from_tool", "artifact_ref_from_tool", "collect_artifacts", "current_turn_messages"]
