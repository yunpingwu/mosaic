"""会话编辑：分叉、选择轮次另存为新对话、原地截断尾部。

所有操作都以「一问一答为一轮」为最小单位：一轮包含用户提问、中间 AI 工具调用与
工具消息、最终 AI 回答。先按原始消息切轮（摘要回顾不参与），再按需把若干轮
拼成一个新的初始 state 写入新线程（分叉 / 另存新对话），或把前缀写回原线程
并清掉旧归档（原地截断）。
"""

from __future__ import annotations

import asyncio
import re
import shutil
import uuid
from pathlib import Path
from typing import Any

from langgraph.graph import START

from app.engine.assistant.turns.tool_results import result_filename
from app.engine.assistant.workspace.paths import task_root
from app.engine.attachments.paths import checkpoint_refs
from app.engine.core import logger, thread_archive
from app.engine.core.message_sources import is_summary_message
from app.engine.core.paths import MATERIAL_ROOT
from app.web.exceptions.assistant import (
    InvalidForkTarget,
    InvalidTrimSelection,
    SessionBusy,
    SessionNotFound,
)
from app.web.services.assistant.lifecycle import get_checkpointer, get_graph
from app.web.services.assistant.read_models import index_session
from app.web.services.attachments import clone_session_attachments

_SESSION_RE = re.compile(r"^[A-Za-z0-9_-]{1,64}$")
_WORKSPACE_RE = re.compile(r"^[A-Za-z0-9_-]{1,64}$")


def split_turns(messages: list) -> list[list]:
    """把归档 + state 的原始消息按完整问答轮切分。

    摘要回顾（压缩产生）跳过；用户连续发问或末尾未回答的半轮直接丢弃，
    保证每一轮都以一条 human 开头、以最终 AI 回答结尾。
    """
    turns: list[list] = []
    current: list | None = None
    for message in messages:
        if is_summary_message(message):
            continue
        if message.type == "human":
            current = [message]
            continue
        if current is None:
            continue
        current.append(message)
        if message.type == "ai" and not getattr(message, "tool_calls", None):
            turns.append(current)
            current = None
    return turns


def _thread_busy(snapshot: Any) -> bool:
    """线程正在运行或停在挂起中断上时不允许编辑状态。"""
    return bool(getattr(snapshot, "next", None))


def _workspace_of(user_id: int, values: dict[str, Any]) -> str:
    """沿用源会话的 workspace；非法值退回当前用户的 u{id}。"""
    value = str(values.get("workspace") or f"u{user_id}")
    return value if _WORKSPACE_RE.fullmatch(value) else f"u{user_id}"


def _clone_task_files(workspace: str, source_session_id: str, target_session_id: str, messages: list) -> None:
    """复制会话任务目录（用户产物、工具落盘文件）；没有产物目录就跳过。"""
    source = task_root(workspace, source_session_id, base=MATERIAL_ROOT)
    if not source.is_dir():
        return
    target = task_root(workspace, target_session_id, base=MATERIAL_ROOT)
    target.parent.mkdir(parents=True, exist_ok=True)
    keep = {result_filename(m) for m in messages if m.type == "tool"}

    def ignore(folder: str, names: list[str]) -> set[str]:
        if Path(folder) == source / "tool_results":
            return set(names) - keep
        return set()

    shutil.copytree(source, target, dirs_exist_ok=True, symlinks=True, ignore=ignore)


def _thread_state(
    user_id: int,
    task_id: str,
    values: dict[str, Any],
    workspace: str,
    attachments: list[dict[str, Any]],
    messages: list,
) -> dict[str, Any]:
    """新 state 只保留会话范围与消息；摘要水位线、计划、预算等派生状态全部重置。"""
    return {
        "user_id": str(user_id),
        "task_id": task_id,
        "kb_catalog": values.get("kb_catalog") or [],
        "default_kb_id": values.get("default_kb_id"),
        "kb_id": values.get("kb_id"),
        "kb_name": values.get("kb_name"),
        "kb_document_count": values.get("kb_document_count") or 0,
        "attachments": checkpoint_refs(attachments),
        "workspace": workspace,
        "web_search_enabled": values.get("web_search_enabled", True) is not False,
        "memory_enabled": values.get("memory_enabled", True) is not False,
        "requirement": "",
        "messages": messages,
    }


async def _source_turns(session_id: str, user_id: int) -> tuple[dict[str, Any], list[list]]:
    """取源线程的归档 + state 消息并切轮；不存在或忙时抛业务异常。"""
    if not _SESSION_RE.fullmatch(session_id):
        raise SessionNotFound("会话不存在")
    source_thread = f"{user_id}:{session_id}"
    snapshot = await get_graph().aget_state({"configurable": {"thread_id": source_thread}})
    if _thread_busy(snapshot):
        raise SessionBusy("对话正在处理中或等待确认，请稍后再试")
    values = snapshot.values or {}
    archived = thread_archive.load_messages(user_id, session_id)
    if not values and not archived:
        raise SessionNotFound("会话不存在")
    merged = [*archived, *(values.get("messages") or [])]
    return values, split_turns(merged)


async def _seed_branch_session(
    user_id: int,
    source_session_id: str,
    values: dict[str, Any],
    messages: list,
) -> str:
    """把选中的原始消息写成新线程的初始 state，并复制附件与任务产物。"""
    new_session_id = str(uuid.uuid4())
    workspace = _workspace_of(user_id, values)
    attachments = clone_session_attachments(user_id, source_session_id, new_session_id)
    await asyncio.to_thread(_clone_task_files, workspace, source_session_id, new_session_id, messages)
    state = _thread_state(user_id, new_session_id, values, workspace, attachments, messages)
    saved = await get_graph().aupdate_state(
        {"configurable": {"thread_id": f"{user_id}:{new_session_id}"}},
        state,
        as_node=START,
    )
    await index_session(f"{user_id}:{new_session_id}", saved, state)
    return new_session_id


async def fork_session(session_id: str, user_id: int, turn_index: int) -> dict[str, Any]:
    """从第 ``turn_index`` 轮回答处分叉：保留截至该轮的全部上下文到新会话。"""
    values, turns = await _source_turns(session_id, user_id)
    if turn_index < 0 or turn_index >= len(turns):
        raise InvalidForkTarget("分叉位置不存在或该回答尚未完成")
    selected = [message for turn in turns[: turn_index + 1] for message in turn]
    new_session_id = await _seed_branch_session(user_id, session_id, values, selected)
    logger.info(
        f"对话分叉：{user_id}:{session_id} 第 {turn_index + 1} 轮 → {user_id}:{new_session_id}"
        f"（{len(selected)} 条消息）"
    )
    return {"session_id": new_session_id}


async def trim_session(session_id: str, user_id: int, turn_indexes: list[int]) -> dict[str, Any]:
    """选择若干完整轮次另存为新对话，原会话保持不变。"""
    values, turns = await _source_turns(session_id, user_id)
    if not turns:
        raise InvalidTrimSelection("当前会话没有完整的问答轮次")
    indexes = sorted(set(turn_indexes))
    if not indexes:
        raise InvalidTrimSelection("请至少选择一轮要保留的对话")
    if any(index < 0 or index >= len(turns) for index in indexes):
        raise InvalidTrimSelection("选择的对话轮次不存在")
    selected = [message for index in indexes for message in turns[index]]
    new_session_id = await _seed_branch_session(user_id, session_id, values, selected)
    logger.info(
        f"对话裁剪另存：{user_id}:{session_id} 保留轮次 {indexes} → {user_id}:{new_session_id}"
        f"（{len(selected)} 条消息）"
    )
    return {"session_id": new_session_id}


async def truncate_session(session_id: str, user_id: int, keep_turns: int) -> dict[str, Any]:
    """原地截断尾部：只保留前 ``keep_turns`` 轮，重写原线程 state 并清空旧归档。"""
    values, turns = await _source_turns(session_id, user_id)
    if not turns:
        raise InvalidTrimSelection("当前会话没有完整的问答轮次")
    if keep_turns < 1 or keep_turns > len(turns):
        raise InvalidTrimSelection("保留轮次超出当前会话范围")
    kept = [message for turn in turns[:keep_turns] for message in turn]
    thread_id = f"{user_id}:{session_id}"
    workspace = _workspace_of(user_id, values)
    attachments = values.get("attachments") or []
    state = _thread_state(user_id, session_id, values, workspace, attachments, kept)
    await get_checkpointer().adelete_thread(thread_id)
    saved = await get_graph().aupdate_state(
        {"configurable": {"thread_id": thread_id}},
        state,
        as_node=START,
    )
    thread_archive.delete_archive(user_id, session_id)
    await index_session(thread_id, saved, state)
    logger.info(
        f"对话原地截断：{user_id}:{session_id} 保留前 {keep_turns} 轮"
        f"（{len(kept)} 条消息，删除后续 {len(turns) - keep_turns} 轮）"
    )
    return {"session_id": session_id, "kept_turns": keep_turns}
