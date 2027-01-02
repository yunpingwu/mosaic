"""写盘确认分级：让「中间稿」与「交付物」走不同的人工确认路径。

官方 ``HumanInTheLoopMiddleware`` 自带 per-tool 的 ``when`` 与 ``description``，
这里只提供策略函数，不重复实现中断/resume 协议：

- ``scratch/`` 是模型自己的工作区，写入/追加/编辑自动放行，避免每写一段笔记就打断用户；
- 其余写文件（含覆盖、精确编辑）都是
  用户可见或难以回滚的动作，一律确认；
- ``description`` 里带目标路径、增量与预览，前端直接渲染成确认卡片。

分级只影响「是否需要点头」，不改变工具本身的沙箱校验——路径合法性仍由
``workspace/paths.py`` 的 ``resolve`` 负责。
"""

from __future__ import annotations

from pathlib import Path
from typing import Any

from app.engine.assistant.state import AssistantState
from app.engine.assistant.workspace.changes import digest
from app.engine.assistant.workspace.paths import resolve, task_root


def write_target(call: dict, state: AssistantState) -> Path | None:
    """与执行器共用默认名及后缀规则；无效参数交回原工具校验。"""
    name, args = call["name"], call.get("args") or {}
    target = args.get("filename")
    if name in {"write_file", "append_file", "edit_file"} and isinstance(target, str) and target:
        return Path(target)
    return None


# 中间稿目录：模型可自由读写，不进入确认流程
SCRATCH_DIR = "scratch"
# 交付物目录：约定放用户可见成品（需确认），但确认与否最终按路径首段判断
DELIVERABLE_DIR = "artifacts"

_PREVIEW_CHARS = 320
_EDIT_PREVIEW_CHARS = 200


def is_scratch_path(filename: str) -> bool:
    """判断是否位于 ``scratch/`` 下。

    绝对路径、空段与 ``..`` 一律判为「不是 scratch」——这类路径本来就会被文件工具
    拒绝，这里先按需确认处理（fail-closed），不让畸形路径借中间稿目录绕过人工确认。
    """
    if not filename or "\\" in filename:
        return False
    parts = filename.split("/")
    if any(part in ("", ".", "..") for part in parts):
        return False
    return parts[0] == SCRATCH_DIR


def review_versions(state: AssistantState, calls: list[dict], blocked: dict) -> dict:
    """在调用进入审批前记录版本，随 AI 消息持久化，恢复时不重新取基线。"""
    versions = {}
    for call in calls:
        if call["id"] in blocked or not requires_review(call):
            continue
        target = write_target(call, state)
        if target is None:
            continue
        try:
            root = task_root(state.get("workspace"), state.get("task_id"))
            versions[call["id"]] = (target.as_posix(), digest(resolve(root, target.as_posix())))
        except (OSError, ValueError):
            blocked[call["id"]] = "无法安全核对目标文件，请检查路径和文件类型。"
    return versions


def requires_review(call: dict) -> bool:
    return call["name"] not in {"write_file", "append_file", "edit_file"} or not is_scratch_path(
        str((call.get("args") or {}).get("filename") or "")
    )


def file_write_needs_review(request: Any) -> bool:
    """仅普通文本工具写入 scratch/ 可免审，其他受控操作都要确认。"""
    return requires_review(request.tool_call)


def describe_review(call, state, runtime, describe):
    text = describe(call, state, runtime)
    message = state["messages"][-1]
    snapshot = message.response_metadata.get("review_versions", {}).get(call["id"])
    if snapshot:
        status = "新建文件" if snapshot[1] is None else f"已有文件，版本 {snapshot[1][:12]}"
        return f"{status} · {snapshot[0]}\n{text}"
    return text


def _preview(text: str, limit: int = _PREVIEW_CHARS) -> str:
    """单行化并截断预览；只用于人工阅读，不参与工具执行。"""
    compact = text.replace("\r\n", "\n").strip()
    return compact[:limit] + ("…" if len(compact) > limit else "")


def describe_file_write(tool_call: dict, state: Any, runtime: Any) -> str:
    """写文件/编辑的确认说明：动作、目标路径、增量与内容预览。"""
    name = str((tool_call or {}).get("name") or "")
    args = (tool_call or {}).get("args") or {}
    filename = write_target(tool_call, state) or "（未确定）"

    if name == "edit_file":
        old = str(args.get("old_string") or "")
        new = str(args.get("new_string") or "")
        scope = "全部匹配" if args.get("replace_all") else "首个匹配"
        return "\n".join(
            [
                f"编辑文件：{filename}（{scope}，替换 {len(old)} → {len(new)} 字符）",
                f"- 原文：{_preview(old, _EDIT_PREVIEW_CHARS)}",
                f"+ 新文：{_preview(new, _EDIT_PREVIEW_CHARS)}",
            ]
        )

    content = str(args.get("content") or "")
    verb = "追加" if name == "append_file" else "写入（同名文件会被整体覆盖）"
    return f"{verb}：{filename}\n共 {len(content)} 字符\n预览：\n{_preview(content)}"
