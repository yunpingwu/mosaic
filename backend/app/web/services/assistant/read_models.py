"""会话列表与历史回显：只读 checkpoint，不碰图执行。"""

from __future__ import annotations

from pathlib import Path

from app.engine.assistant.turn_artifacts import artifact_refs_from_tool
from app.engine.core import thread_archive
from app.engine.core.message_sources import is_summary_message
from app.engine.core.safety import strip_boundary
from app.engine.core.tool_outcome import tool_outcome
from app.web.repo.assistant import list_threads
from app.web.services.assistant.lifecycle import get_checkpointer, get_graph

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


async def sessions(user_id: int, limit: int = 50) -> list[dict]:
    """列出当前用户的全部对话会话摘要（按 checkpoint 最近更新时间倒序）。"""
    prefix = f"{user_id}:"
    items: list[dict] = []
    for thread in await list_threads(prefix, limit):
        tid = thread["thread_id"]
        session_id = tid.split(":", 1)[1]
        snapshot = await get_graph().aget_state({"configurable": {"thread_id": tid}})
        values = snapshot.values or {}
        # 会话压缩注入的整篇回顾不是用户说的话：连同工具消息/中间轮次一起挡在计数与标题之外
        messages = [m for m in _merged_messages(user_id, session_id, values) if not is_summary_message(m)]
        chat_count = sum(
            1
            for m in messages
            if m.type == "human" or (m.type == "ai" and not getattr(m, "tool_calls", None))
        )
        last_user = next((m for m in reversed(messages) if m.type == "human"), None)
        items.append(
            {
                "session_id": session_id,  # 返回裸 session_id，前端按当前登录用户使用
                "title": _title_of(messages),
                "updated_at": thread.get("updated_at") or snapshot.created_at or "",
                "message_count": chat_count,
                "last_question": str(last_user.content) if last_user else "",
                "kb_id": values.get("kb_id"),
                "kb_name": values.get("kb_name"),
            }
        )
    return items


def build_history(messages: list) -> list[dict]:
    """把线程消息整成前端回显结构：用户 + 最终回答，思考与工具结果折进 steps。

    工具步骤优先取 ``artifact`` 原文；压缩回顾跳过，被压掉的历史仍照常回显。
    引用卡片同理从本轮工具 artifact 收集，产物引用从工具 artifact/写文件调用收集，
    一起挂到最终回答上，刷新后不丢来源与本轮产物。
    """
    items: list[dict] = []
    pending_steps: list[dict] = []
    pending_citations: list[dict] = []
    seen_citations: set[str] = set()
    pending_artifacts: list[dict] = []
    seen_artifacts: set[str] = set()
    tool_calls: dict[str, dict] = {}
    for m in messages:
        if is_summary_message(m):
            continue
        if m.type == "human":
            items.append({"role": "user", "content": str(m.content)})
            # 新一轮开始：上一轮若停在中断（没有最终回答），其步骤/引用/产物不能串到本轮回答上
            pending_steps = []
            pending_citations = []
            seen_citations = set()
            pending_artifacts = []
            seen_artifacts = set()
            tool_calls = {}
        elif m.type == "ai":
            reasoning = getattr(m, "reasoning_content", None)
            if not reasoning:
                reasoning = (getattr(m, "additional_kwargs", {}) or {}).get("reasoning_content")
            # 带 tool_calls 的中间回合：推理也进时间线（穿插在工具结果之前）
            if reasoning:
                pending_steps.append({"type": "thought", "content": str(reasoning)})
            calls = getattr(m, "tool_calls", None)
            for call in calls or []:
                if isinstance(call, dict) and call.get("id"):
                    tool_calls[str(call["id"])] = call
            if calls:
                continue  # 中间的工具调用回合，不单独展示
            items.append(
                {
                    "role": "assistant",
                    "content": str(m.content),
                    "steps": pending_steps[:],
                    "citations": pending_citations[:],
                    "artifacts": pending_artifacts[:],
                }
            )
            pending_steps = []
            pending_citations = []
            seen_citations = set()
            pending_artifacts = []
            seen_artifacts = set()
            tool_calls = {}
        elif m.type == "tool":
            tm_name = getattr(m, "name", None)
            if tm_name:
                artifact = getattr(m, "artifact", None) or {}
                # artifact 是干净原文；被外溢的大结果从 full_path 读回全文再回显
                content = artifact.get("content") or strip_boundary(str(m.content))
                full_path = artifact.get("full_path")
                if full_path:
                    try:
                        content = Path(full_path).read_text(encoding="utf-8")
                    except OSError:
                        pass
                pending_steps.append({"type": "tool", "name": tm_name, "content": str(content), "outcome": tool_outcome(m)})
                for citation in artifact.get("citations") or ():
                    if not isinstance(citation, dict):
                        continue
                    cid = str(citation.get("id") or "")
                    if not cid or cid in seen_citations:
                        continue
                    seen_citations.add(cid)
                    pending_citations.append(citation)
                for ref in artifact_refs_from_tool(m, tool_calls.get(str(getattr(m, "tool_call_id", "") or ""))):
                    if ref["rel_path"] not in seen_artifacts:
                        seen_artifacts.add(ref["rel_path"])
                        pending_artifacts.append(ref)
    return items


async def history(session_id: str, user_id: int) -> dict:
    """获取某会话的结构化消息列表与知识库范围。"""
    snapshot = await get_graph().aget_state({"configurable": {"thread_id": f"{user_id}:{session_id}"}})
    values = snapshot.values or {}
    return {
        "messages": build_history(_merged_messages(user_id, session_id, values)),
        "kb_id": values.get("kb_id"),
        "kb_name": values.get("kb_name"),
        "memory_enabled": values.get("memory_enabled", True) is not False,
    }


async def delete_session(session_id: str, user_id: int) -> None:
    """删除单个会话（幂等：会话不存在也视为成功）；归档与 checkpoint 一起清理。"""
    await get_checkpointer().adelete_thread(f"{user_id}:{session_id}")
    thread_archive.delete_archive(user_id, session_id)
