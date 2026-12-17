"""本轮用户可见产物引用：done 事件与 /history 回显共用同一口径。

产物有两种来源：
- 工具 artifact 里 ``type == "artifact"`` 的结果（模板填充、导出、结构化生成）；
- ``write_file`` / ``append_file`` / ``edit_file``——它们只返回文本，产物路径在
  前置 AI 消息的 tool_calls 参数里。
``scratch/``、``tool_results/``、``assets/`` 是内部工作目录，与 ``/assistant/files``
的过滤口径一致，不当作本轮产物展示。
"""

from __future__ import annotations

from pathlib import PurePosixPath

from app.engine.core.message_sources import is_summary_message

_INTERNAL_DIRS = {"scratch", "tool_results", "assets"}
_FILE_WRITE_TOOLS = {"write_file", "append_file", "edit_file"}


def _visible(rel_path: str) -> bool:
    """只认任务目录内、非内部工作目录的普通相对路径。"""
    if not rel_path or "\\" in rel_path or rel_path.endswith(".tmp"):
        return False
    path = PurePosixPath(rel_path)
    if path.is_absolute() or not path.parts:
        return False
    if any(part in ("", ".", "..") for part in path.parts):
        return False
    return path.parts[0] not in _INTERNAL_DIRS


def _entry(rel_path: str, filename: str | None, fmt: str | None) -> dict:
    path = PurePosixPath(rel_path)
    return {
        "filename": filename or path.name,
        "rel_path": path.as_posix(),
        "format": (fmt or path.suffix.lstrip(".")).strip().lower(),
    }


def artifact_ref_from_tool(message, tool_call: dict | None) -> dict | None:
    """从单条工具消息还原产物引用；内部目录、失败返回等没有产物的情形返回 None。"""
    artifact = getattr(message, "artifact", None) or {}
    if isinstance(artifact, dict) and artifact.get("type") == "artifact":
        rel_path = str(artifact.get("rel_path") or "")
        if not _visible(rel_path):
            # 旧 artifact 可能只带 filename：能当作任务根下的相对路径时兜底
            fallback = str(artifact.get("filename") or "")
            if not _visible(fallback):
                return None
            rel_path = fallback
        return _entry(
            rel_path,
            str(artifact.get("filename") or ""),
            str(artifact.get("format") or ""),
        )

    if not isinstance(tool_call, dict) or tool_call.get("name") not in _FILE_WRITE_TOOLS:
        return None
    args = tool_call.get("args")
    if not isinstance(args, dict):
        return None
    filename = str(args.get("filename") or "")
    if not _visible(filename):
        return None
    return _entry(filename, None, None)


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
            ref = artifact_ref_from_tool(message, call)
            if ref and ref["rel_path"] not in seen:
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


__all__ = ["artifact_ref_from_tool", "collect_artifacts", "current_turn_messages"]
