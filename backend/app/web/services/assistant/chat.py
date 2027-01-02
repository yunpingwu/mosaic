"""统一助手的对话编排：中断判定、SSE 帧与请求级 metrics。

图执行与领域事件在 ``app.engine.assistant.events``；本模块只做会话/线程、HITL 续跑判断、
SSE 编码与请求收尾。
"""

from __future__ import annotations

import time
import uuid
from collections.abc import AsyncIterator

from fastapi import HTTPException
from langchain_core.messages import HumanMessage
from langgraph.graph import END
from langgraph.types import Command

from app.engine.assistant.events import pending_interrupt
from app.engine.assistant.events import stream_assistant as _stream_assistant_events
from app.engine.assistant.prompts import load_assistant_prompt
from app.engine.assistant.search.sources import Directory, DocKey, document_lookup
from app.engine.assistant.state import AssistantState
from app.engine.assistant.turns.cancellation import cancelled_replies
from app.engine.attachments.paths import checkpoint_refs
from app.engine.config import current_context_window
from app.engine.core import logger
from app.engine.core.safety import detect_prompt_leak
from app.engine.trace import end_request, flush_metrics, mark_stage, start_request
from app.web.db import postgres
from app.web.repo.ingest import KnowledgeRepository
from app.web.services.assistant.lifecycle import get_checkpointer, get_graph
from app.web.services.assistant.read_models import index_snapshot
from app.web.utils.sse import format_sse


async def prepare_chat(
    *,
    user_id: int,
    session_id: str | None,
    kb: dict | None,
    kb_catalog: list[dict] | None = None,
    attachments: list[dict] | None = None,
    user_profile: str | None = None,
    memory_enabled: bool = True,
    web_search_enabled: bool = True,
    query: str,
    interrupt_id: str | None = None,
    decision: str | None = None,
    decisions: list[str] | None = None,
    context_window: int | None = None,
    clarify_answers: list[dict] | None = None,
) -> tuple[dict | Command, dict, str]:
    """判定线程是否停在中断，生成本轮图输入与运行配置。

    知识库不再首轮锁定：每轮把用户全部 KB 目录注入 state，请求里的 ``kb_id`` 只更新
    「默认库」；agent 可 ``knowledge_list`` 后选择其他库或跨库检索。续跑用
    ``Command(resume=...)`` 推进同一线程；停在中断却发来新问题时先自动解锁再重跑。
    返回 ``(assistant_input, config, session_id)``。
    """
    session_id = session_id or str(uuid.uuid4())
    config = {"configurable": {"thread_id": f"{user_id}:{session_id}"}}
    graph = get_graph()
    snapshot = await graph.aget_state(config)
    values = snapshot.values or {}

    if attachments is not None:
        attachments = checkpoint_refs(attachments)
    catalog = [dict(entry) for entry in (kb_catalog or [])]
    if kb and kb_catalog is None:
        catalog.append(dict(kb))

    # 判断线程是否停在中断（写盘确认 或 澄清反问）
    intr = pending_interrupt(snapshot)
    if decisions is not None or decision is not None or clarify_answers is not None or interrupt_id is not None:
        if not interrupt_id or not intr or intr.id != interrupt_id:
            raise HTTPException(status_code=409, detail="该确认或澄清已失效，请查看当前任务。")
        actions = intr.value.get("action_requests")
        if decisions is not None:
            if (not actions or decision is not None or clarify_answers is not None or len(decisions) != len(actions)
                    or any(d not in ("approve", "reject") for d in decisions)):
                raise HTTPException(status_code=409, detail="请按当前审批清单逐项确认。")
            reply = {"decisions": [{"type": d} for d in decisions]}
        elif intr.value.get("type") == "clarify" and clarify_answers is not None and decision is None:
            reply = {"answers": clarify_answers}
        elif actions and decision in ("approve", "reject") and clarify_answers is None:
            reply = {"decisions": [{"type": decision}] * len(actions)}
        else:
            raise HTTPException(status_code=409, detail="提交内容与当前等待的操作不匹配。")
        # 恢复沿用 checkpoint，不把已撤销的资源带入后续工具循环。
        available = {(item["kb_id"], item["collection_name"]) for item in catalog}
        if any((item["kb_id"], item.get("collection_name")) not in available for item in values.get("kb_catalog") or []):
            raise HTTPException(status_code=409, detail="知识库范围已变化，请重新发起任务。")
        current = {item["attachment_id"]: item for item in attachments or []}
        # 原件不可覆盖，解析生成的缓存状态不影响已审批的输入。
        if any(
            item["attachment_id"] not in current
            or any(current[item["attachment_id"]].get(k) != item.get(k) for k in ("source_path", "filename", "size", "created_at"))
            for item in checkpoint_refs(values.get("attachments") or [])
        ):
            raise HTTPException(status_code=409, detail="附件已变化，请重新发起任务。")
        # 明确指定中断，避免准备请求后、SSE 开始前会话切换到其他操作。
        return Command(resume={interrupt_id: reply}), config, session_id

    # 历史选择仅作偏好，物理集合和可见性以本轮服务端目录为准。
    preferred = (kb or {}).get("kb_id") or values.get("default_kb_id") or values.get("kb_id")
    entry = next((item for item in catalog if item["kb_id"] == preferred), {})
    default_kb_id = entry.get("kb_id")
    workspace = values.get("workspace") or f"u{user_id}"
    # 临时会话首轮锁定：后续请求即使用户忘了带 temporary，也沿用线程里的设置。
    effective_memory = memory_enabled and values.get("memory_enabled", True) is not False
    profile = user_profile if user_profile is not None else (values.get("user_profile") or "")

    server_window = current_context_window()
    state: AssistantState = {
        "user_id": str(user_id),
        "task_id": session_id,
        "kb_catalog": catalog,
        "default_kb_id": default_kb_id,
        "kb_id": default_kb_id,
        "kb_name": entry.get("name"),
        "kb_document_count": entry.get("document_count", 0),
        "attachments": attachments if attachments is not None else checkpoint_refs(values.get("attachments") or []),
        "user_profile": profile if effective_memory else "",
        "memory_enabled": effective_memory,
        "web_search_enabled": web_search_enabled,
        "context_window": min(context_window or server_window, server_window),
        "workspace": workspace,
        "requirement": query,
        "messages": [HumanMessage(content=query)],
    }

    if intr:
        # END 清除挂起任务并合并已完成的并行写入，不恢复旧模型。
        await graph.aupdate_state(config, None, as_node=END)
        snapshot = await graph.aget_state(config)

    # 取消和新轮次写入之间若客户端断开，下次发问仍能补齐回执。
    stopped = not getattr(snapshot, "next", None) and (getattr(snapshot, "metadata", None) or {}).get("source") == "update"
    if intr or stopped:
        state["messages"][:0] = cancelled_replies(snapshot.values)
    return state, config, session_id


async def chat_events(
    assistant_input: dict | Command,
    config: dict,
    session_id: str,
    query: str,
    *,
    owner_id: int | None = None,
) -> AsyncIterator[str]:
    """把一轮对话编码成 SSE 帧，并负责请求级 metrics 与 checkpoint 清理的收尾。"""
    metrics = start_request(session_id, query)
    t_start = time.perf_counter()
    async def resolve(keys: set[DocKey]) -> Directory:
        if owner_id is None:
            return {}
        async with postgres.get_session_factory()() as session:
            return await KnowledgeRepository(session).source_names(owner_id, keys)

    token = document_lookup.set(resolve)
    turn_completed = False
    thread_id = (config.get("configurable") or {}).get("thread_id")
    indexed = not thread_id

    async def sync(snapshot) -> None:
        nonlocal indexed
        try:
            if thread_id and snapshot.values:
                await index_snapshot(thread_id, snapshot)
            indexed = True
        except Exception:
            # 摘要是可重建的派生数据，不能破坏已完成的回答或待审批操作。
            metrics.context["session_index_failed"] = True

    try:
        async for ev in _stream_assistant_events(get_graph(), assistant_input, config, session_id, on_snapshot=sync):
            if ev.get("type") == "done":
                turn_completed = True
            yield format_sse(ev)
    except ValueError as exc:
        # 知识库未登记等业务错误
        metrics.error_type = type(exc).__name__
        yield format_sse({"type": "error", "message": str(exc)})
    except Exception as exc:
        metrics.error_type = type(exc).__name__
        yield format_sse({"type": "error", "message": "回答生成失败"})
    finally:
        document_lookup.reset(token)
        if not indexed:
            # 断流、异常或首次同步失败时，补一次已提交的快照。
            try:
                await sync(await get_graph().aget_state(config))
            except Exception:
                metrics.context["session_index_failed"] = True
        # 总耗时 = 请求进入到最后一条事件，只输出汇总统计
        mark_stage("total_ms", (time.perf_counter() - t_start) * 1000)
        if detect_prompt_leak(metrics.answer_content, load_assistant_prompt("system")):
            metrics.output_leak_suspected = True
        flush_metrics()
        end_request()
        # 只有完整收尾（收到 done）才清理：ask_confirm/ask_clarify 是中途暂停，续跑还要用挂起状态
        if turn_completed and indexed:
            await _prune_turn_checkpoints(str(thread_id or session_id))


async def _prune_turn_checkpoints(thread_id: str) -> None:
    """一轮完整结束后只留最新 checkpoint，避免旧 checkpoint/writes/blob 无限累积。

    ``aprune(keep_latest)`` 保留最新 checkpoint 及其上的 pending writes（挂起续跑不受影响），
    回收更早的 checkpoint、对应 writes 和不再被引用的 blobs。清理是存储优化，失败只告警，
    不能让已被前端收到的回答变成异常。
    """
    try:
        await get_checkpointer().aprune([thread_id], strategy="keep_latest")
    except Exception as exc:
        logger.warning(f"checkpoint 清理失败：{type(exc).__name__}")


async def stream_assistant(
    assistant_input: dict | Command, config: dict, session_id: str
) -> AsyncIterator[dict]:
    """兼容旧调用：注入当前图，领域事件由 ``app.engine.assistant.events`` 产出。"""
    async for event in _stream_assistant_events(get_graph(), assistant_input, config, session_id):
        yield event
