"""会话摘要维护、历史回显和按需读取工具结果。"""

from __future__ import annotations

import asyncio
import re
import shutil
from pathlib import Path

from app.engine.assistant.turns.results import collect_artifacts, collect_citations
from app.engine.assistant.turns.tool_results import display_text, result_filename, result_id, result_view
from app.engine.assistant.workspace.paths import resolve, task_root
from app.engine.core import paths, thread_archive
from app.engine.core.message_sources import is_summary_message
from app.engine.core.tool_outcome import tool_outcome
from app.web.exceptions.assistant import ArtifactNotFound, SessionNotFound
from app.web.repo.assistant import list_threads
from app.web.repo.assistant.sessions import save_summary
from app.web.services.assistant.lifecycle import get_checkpointer, get_graph
from app.web.services.attachments import delete_session_attachments

# 侧栏标题的最大长度；完整问题仍在历史消息里
_TITLE_MAX = 60


def _title_of(messages: list) -> str:
    """取首条用户提问作为会话标题；没有则返回「新对话」。"""
    first = next((m for m in messages if m.type == "human"), None)
    if first is None:
        return "新对话"
    text = str(first.content).strip().replace("\n", " ")
    if not text:
        return "新对话"
    return text[:_TITLE_MAX] + ("…" if len(text) > _TITLE_MAX else "")


def _merged_messages(user_id: int, session_id: str, values: dict) -> list:
    """归档 + 当前 state 的消息；压缩移出 checkpoint 的历史仍能回显/计数。"""
    archived = thread_archive.load_messages(user_id, session_id)
    return [*archived, *(values.get("messages") or [])]


def _summary(user_id: int, session_id: str, values: dict, status: str) -> dict:
    messages = [m for m in _merged_messages(user_id, session_id, values) if not is_summary_message(m)]
    last_user = next((m for m in reversed(messages) if m.type == "human"), None)
    return {
        "title": _title_of(messages),
        "message_count": sum(
            m.type == "human" or (m.type == "ai" and not getattr(m, "tool_calls", None)) for m in messages
        ),
        "last_question": str(last_user.content)[:300] if last_user else "",
        "kb_id": values.get("kb_id"),
        "kb_name": values.get("kb_name"),
        "status": status,
    }


async def index_session(thread_id: str, config: dict, values: dict, status: str = "completed") -> dict:
    owner, session_id = thread_id.split(":", 1)
    summary = await asyncio.to_thread(_summary, int(owner), session_id, values, status)
    checkpoint_id = (config.get("configurable") or {}).get("checkpoint_id")
    if checkpoint_id:
        await save_summary(thread_id, checkpoint_id, summary)
    return summary


async def index_snapshot(thread_id: str, snapshot) -> dict:
    status = "waiting" if getattr(snapshot, "interrupts", ()) else "unfinished" if getattr(snapshot, "next", ()) else "completed"
    return await index_session(thread_id, getattr(snapshot, "config", None) or {}, snapshot.values or {}, status)


async def sessions(user_id: int, limit: int = 50) -> list[dict]:
    """正常列表只查询摘要表。旧数据首次展示时补全这一页的空摘要。"""
    items = []
    for row in await list_threads(f"{user_id}:", limit):
        tid = row["thread_id"]
        summary = row.get("summary")
        if summary is None:
            snapshot = await get_graph().aget_state({"configurable": {"thread_id": tid}})
            if not snapshot.values:
                continue
            summary = await index_snapshot(tid, snapshot)
        items.append({**summary, "session_id": tid.split(":", 1)[1], "updated_at": row["updated_at"]})
    return items


def build_history(messages: list) -> list[dict]:
    """把线程消息整成前端回显结构：用户 + 最终回答，思考与工具结果折进 steps。

    工具步骤优先取 ``artifact`` 原文；压缩回顾跳过，被压掉的历史仍照常回显。
    引用卡片同理从本轮工具 artifact 收集，产物引用从工具 artifact/写文件调用收集，
    一起挂到最终回答上，刷新后不丢来源与本轮产物。
    """
    items: list[dict] = []
    pending_steps: list[dict] = []
    turn = []
    for m in messages:
        if is_summary_message(m):
            continue
        if m.type == "human":
            items.append({"role": "user", "content": str(m.content)})
            # 新一轮开始：上一轮若停在中断（没有最终回答），其步骤/引用/产物不能串到本轮回答上
            pending_steps = []
            turn = []
        elif m.type == "ai":
            reasoning = getattr(m, "reasoning_content", None)
            if not reasoning:
                reasoning = (getattr(m, "additional_kwargs", {}) or {}).get("reasoning_content")
            # 带 tool_calls 的中间回合：推理也进时间线（穿插在工具结果之前）
            if reasoning:
                pending_steps.append({"type": "thought", "content": str(reasoning)})
            if getattr(m, "tool_calls", None):
                turn.append(m)
                continue  # 中间的工具调用回合，不单独展示
            items.append(
                {
                    "role": "assistant",
                    "content": str(m.content),
                    "steps": pending_steps[:],
                    "citations": collect_citations(turn),
                    "artifacts": collect_artifacts(turn),
                }
            )
            pending_steps = []
            turn = []
        elif m.type == "tool":
            turn.append(m)
            tm_name = getattr(m, "name", None)
            if tm_name:
                pending_steps.append({"type": "tool", "name": tm_name, **result_view(m), "outcome": tool_outcome(m)})
    return items


async def history(session_id: str, user_id: int) -> dict:
    """获取某会话的结构化消息列表与知识库范围。"""
    snapshot = await get_graph().aget_state({"configurable": {"thread_id": f"{user_id}:{session_id}"}})
    values = snapshot.values or {}
    return {
        "messages": build_history(_merged_messages(user_id, session_id, values)),
        "kb_id": values.get("kb_id"),
        "kb_name": values.get("kb_name"),
        "web_search_enabled": values.get("web_search_enabled", True) is not False,
        "memory_enabled": values.get("memory_enabled", True) is not False,
    }


async def delete_session(session_id: str, user_id: int) -> None:
    """删除单个会话（幂等：会话不存在也视为成功）；归档与 checkpoint 一起清理。"""
    if not re.fullmatch(r"[A-Za-z0-9_-]{1,64}", session_id):
        raise SessionNotFound("会话不存在")
    roots = [
        task_root(f"u{user_id}", session_id, base=base)
        for base in (paths.MATERIAL_ROOT, paths.PREVIEW_ROOT)
    ]
    await get_checkpointer().adelete_thread(f"{user_id}:{session_id}")
    thread_archive.delete_archive(user_id, session_id)
    await asyncio.to_thread(_remove_files, roots)
    delete_session_attachments(user_id, session_id)


def _remove_files(roots: list[Path]) -> None:
    for root in roots:
        try:
            shutil.rmtree(root)
        except FileNotFoundError:
            pass


def _result_page(messages: list, root: Path, key: str, offset: int, limit: int) -> dict:
    # 客户端不能指定路径。先确认结果仍属于当前会话，截断、分叉后不能读取未保留的步骤。
    for message in reversed(messages):
        if message.type != "tool" or result_id(message) != key:
            continue
        filename = result_filename(message)
        if filename:
            try:
                with resolve(root, f"tool_results/{filename}").open(encoding="utf-8", newline="") as stream:
                    remaining = offset
                    while remaining:
                        chunk = stream.read(min(remaining, 8192))
                        if not chunk:
                            break
                        remaining -= len(chunk)
                    text = stream.read(limit + 1)
            except (OSError, ValueError) as exc:
                raise ArtifactNotFound("工具结果文件不可用，仍可查看预览") from exc
        else:
            text = display_text(message)[offset : offset + limit + 1]
        return {"content": text[:limit], "next_offset": offset + limit if len(text) > limit else None}
    raise ArtifactNotFound("工具结果不存在")


async def tool_result(session_id: str, user_id: int, key: str, offset: int, limit: int) -> dict:
    if not re.fullmatch(r"[A-Za-z0-9_-]{1,64}", session_id):
        raise SessionNotFound("会话不存在")
    snapshot = await get_graph().aget_state({"configurable": {"thread_id": f"{user_id}:{session_id}"}})
    root = task_root(f"u{user_id}", session_id)
    messages = await asyncio.to_thread(_merged_messages, user_id, session_id, snapshot.values or {})
    return await asyncio.to_thread(_result_page, messages, root, key, offset, limit)
