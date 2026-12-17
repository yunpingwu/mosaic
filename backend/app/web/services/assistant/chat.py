"""统一助手的对话编排：中断判定、SSE 帧与请求级 metrics。

图执行与领域事件在 ``app.engine.assistant.events``；本模块只做会话/线程、HITL 续跑判断、
SSE 编码与请求收尾。
"""

from __future__ import annotations

import time
import uuid
from collections.abc import AsyncIterator
from typing import Any

from langchain_core.messages import HumanMessage
from langgraph.types import Command

from app.engine.assistant.constants import CANCEL_MARKER
from app.engine.assistant.events import stream_assistant as _stream_assistant_events
from app.engine.assistant.prompts import load_assistant_prompt
from app.engine.assistant.state import AssistantState
from app.engine.core import logger
from app.engine.core.safety import detect_prompt_leak
from app.engine.trace import end_request, flush_metrics, mark_stage, start_request
from app.web.services.assistant.lifecycle import get_checkpointer, get_graph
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
    query: str,
    decision: str | None = None,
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
    snapshot = await get_graph().aget_state(config)
    values = snapshot.values or {}

    catalog = [dict(entry) for entry in (kb_catalog or [])]
    if kb and not any(entry["kb_id"] == kb["kb_id"] for entry in catalog):
        catalog.append(dict(kb))

    # 默认库优先级：本轮请求 → checkpoint 的 default_kb_id → 旧字段 kb_id。
    # 不锁定会话：用户换库时只换默认范围，历史消息与产物不受影响。
    default_kb_id = (
        (kb or {}).get("kb_id")
        or values.get("default_kb_id")
        or values.get("kb_id")
    )
    entry = next((item for item in catalog if item["kb_id"] == default_kb_id), None)
    # 旧线程只存了 collection_name：补成目录项，避免升级后历史会话突然检索不到
    if entry is None and default_kb_id and values.get("collection_name"):
        entry = {
            "kb_id": default_kb_id,
            "name": values.get("kb_name") or default_kb_id,
            "collection_name": values["collection_name"],
            "document_count": values.get("kb_document_count") or 0,
        }
        catalog.append(entry)
    if entry is None and kb and kb["kb_id"] == default_kb_id:
        entry = kb

    kb_name = entry["name"] if entry else (values.get("kb_name") if default_kb_id else None)
    kb_document_count = (
        entry["document_count"]
        if entry
        else (values.get("kb_document_count") or 0 if default_kb_id else 0)
    )
    workspace = values.get("workspace") or f"u{user_id}"
    # 临时会话首轮锁定：后续请求即使用户忘了带 temporary，也沿用线程里的设置。
    # profile 也要在这里清零——API 取记忆上下文时还不知道 thread 的历史设置。
    effective_memory = memory_enabled and values.get("memory_enabled", True) is not False
    profile = user_profile if user_profile is not None else (values.get("user_profile") or "")

    state: AssistantState = {
        "user_id": str(user_id),
        "task_id": session_id,
        "kb_catalog": catalog,
        "default_kb_id": default_kb_id,
        "kb_id": default_kb_id,
        "kb_name": kb_name,
        "kb_document_count": kb_document_count,
        "attachments": attachments if attachments is not None else (values.get("attachments") or []),
        "user_profile": profile if effective_memory else "",
        "memory_enabled": effective_memory,
        "workspace": workspace,
        "requirement": query,
        "messages": [HumanMessage(content=query)],
    }

    # 判断线程是否停在中断（写盘确认 或 澄清反问）
    pending_interrupt = bool(getattr(snapshot, "next", None)) and any(
        task for task in getattr(snapshot, "tasks", ()) if getattr(task, "interrupts", ())
    )
    assistant_input: dict | Command = state
    if pending_interrupt:
        # 取首个挂起中断的值（用其 type 区分写盘确认与澄清反问）
        interrupt_value: dict | None = None
        for task in getattr(snapshot, "tasks", ()):
            for intr in getattr(task, "interrupts", ()):
                value = getattr(intr, "value", None)
                if isinstance(value, dict):
                    interrupt_value = value
                    break
            if interrupt_value is not None:
                break
        pending_count = _hanging_write_count(snapshot)
        if interrupt_value and interrupt_value.get("type") == "clarify":
            if clarify_answers is not None:
                # 用户回应上轮澄清反问：按问题逐一作答，续跑同一线程
                assistant_input = Command(resume={"answers": clarify_answers})
            else:
                # 停在澄清却发来新问题 → 自动取消本轮澄清（返回空答案解锁线程），再正常跑新问题
                logger.info(f"session {session_id} 停在澄清反问但收到新问题，自动取消本轮澄清")
                await get_graph().ainvoke(Command(resume={CANCEL_MARKER: True}), config)
                assistant_input = state
        elif decision in ("approve", "reject"):
            # 用户回应上轮确认：对该中断里全部挂起的写盘调用统一生效，续跑同一线程
            assistant_input = Command(resume={"decisions": [{"type": decision}] * pending_count})
        else:
            # 方案A：停在写盘确认却发来新问题 → 自动拒绝本次写盘（解锁线程），再正常跑新问题
            logger.info(f"session {session_id} 停在写盘确认但收到新问题，自动拒绝本次写盘")
            await get_graph().ainvoke(
                Command(resume={"decisions": [{"type": "reject"}] * pending_count}), config
            )
            assistant_input = state

    return assistant_input, config, session_id


async def chat_events(
    assistant_input: dict | Command,
    config: dict,
    session_id: str,
    query: str,
) -> AsyncIterator[str]:
    """把一轮对话编码成 SSE 帧，并负责请求级 metrics 与 checkpoint 清理的收尾。"""
    metrics = start_request(session_id, query)
    t_start = time.perf_counter()
    turn_completed = False
    try:
        async for ev in stream_assistant(assistant_input, config, session_id):
            if ev.get("type") == "done":
                turn_completed = True
            yield format_sse(ev)
    except ValueError as exc:
        # 知识库未登记等业务错误
        metrics.error_type = type(exc).__name__
        yield format_sse({"type": "error", "message": str(exc)})
    except Exception as exc:
        metrics.error_type = type(exc).__name__
        logger.exception(f"统一对话执行失败: {exc}")
        yield format_sse({"type": "error", "message": "回答生成失败"})
    finally:
        # 总耗时 = 请求进入到最后一条事件（含收尾落盘前），随后聚合落库
        mark_stage("total_ms", (time.perf_counter() - t_start) * 1000)
        # 输出侧留痕（不拦截：流式已把 token 发给前端，事后无法撤回）：
        # 答案疑似复述系统提示词或漏出配置形态时告警并落进 metrics 记录
        if detect_prompt_leak(metrics.answer_content, load_assistant_prompt("system")):
            metrics.output_leak_suspected = True
            logger.warning(f"回答疑似泄露系统提示词/敏感形态（session {session_id}）")
        flush_metrics()
        end_request()
        # 只有完整收尾（收到 done）才清理：ask_confirm/ask_clarify 是中途暂停，续跑还要用挂起状态
        if turn_completed:
            thread_id = str((config.get("configurable") or {}).get("thread_id") or session_id)
            await _prune_turn_checkpoints(thread_id)


async def _prune_turn_checkpoints(thread_id: str) -> None:
    """一轮完整结束后只留最新 checkpoint，避免旧 checkpoint/writes/blob 无限累积。

    ``aprune(keep_latest)`` 保留最新 checkpoint 及其上的 pending writes（挂起续跑不受影响），
    回收更早的 checkpoint、对应 writes 和不再被引用的 blobs。清理是存储优化，失败只告警，
    不能让已被前端收到的回答变成异常。
    """
    try:
        await get_checkpointer().aprune([thread_id], strategy="keep_latest")
    except Exception as exc:
        logger.warning(f"checkpoint 清理失败（thread {thread_id}）：{exc}")


async def stream_assistant(
    assistant_input: dict | Command, config: dict, session_id: str
) -> AsyncIterator[dict]:
    """兼容旧调用：注入当前图，领域事件由 ``app.engine.assistant.events`` 产出。"""
    async for event in _stream_assistant_events(get_graph(), assistant_input, config, session_id):
        yield event


def _hanging_write_count(snapshot: Any) -> int:
    """挂起的写盘调用数 = 各中断 payload 的 ``action_requests`` 总和（无快照时兜底 1）。

    HITL 把一轮所有待确认调用打包进同一个 interrupt；resume 的 decisions 数必须与之一致。
    """
    count = 0
    for task in getattr(snapshot, "tasks", ()):
        for intr in getattr(task, "interrupts", ()):
            value = getattr(intr, "value", None)
            if isinstance(value, dict):
                count += len(value.get("action_requests") or ())
    return max(count, 1)
