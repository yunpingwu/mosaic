"""助手事件流：消费图执行，产出领域事件。

这里只产出 ``thought`` / ``token`` / ``answer_reset`` / ``tool`` / ``ask_confirm`` / ``ask_clarify`` / ``done``
这类领域事件，不拼 ``data: ...`` 帧，也不 import FastAPI。图由调用方注入（而不是读全局
单例），这样 web 层可以换假图做单测，助手也不需要知道 checkpointer 的装配方式。
"""

from __future__ import annotations

import time
from collections.abc import AsyncIterator
from typing import Any

from langchain_core.messages import ToolMessage
from langgraph.types import Command, Interrupt

from app.engine.assistant.tools.human_review import write_target
from app.engine.assistant.turns.messages import current_turn_messages
from app.engine.assistant.turns.results import artifact_refs_from_tool, collect_artifacts, collect_citations
from app.engine.core.safety import strip_boundary
from app.engine.core.tool_outcome import tool_outcome
from app.engine.trace import get_metrics, mark_stage


def pending_interrupt(snapshot: Any) -> Interrupt | None:
    """展示和恢复始终针对同一个中断，一次审批可包含多项操作。"""
    if getattr(snapshot, "next", None):
        return next((intr for intr in snapshot.interrupts if isinstance(intr.value, dict)), None)
    return None


async def stream_assistant(
    graph: Any,
    assistant_input: dict | Command,
    config: dict,
    session_id: str,
) -> AsyncIterator[dict]:
    """以领域事件流消费助手的一轮执行（新会话与断点续跑共用）。

    ``graph`` 由 web 层的 lifecycle 注入；本函数不持有图单例。
    """
    t0 = time.perf_counter()
    first_token = False
    first_event = False
    emitted = set()

    def mark_first_event() -> None:
        """首个用户可见事件（thought / tool / token 任一）的延迟：前端真开始出现字的时刻。"""
        nonlocal first_event
        if not first_event:
            mark_stage("llm_first_event_ms", (time.perf_counter() - t0) * 1000)
            first_event = True

    async for mode, payload in graph.astream(
        assistant_input, config=config, stream_mode=["messages", "custom"], durability="sync"
    ):
        if mode == "custom":
            if payload == "answer_reset":
                yield {"type": "answer_reset"}
            if not isinstance(payload, ToolMessage):
                continue
            chunk, node = payload, "tools"
        else:
            chunk, meta = payload
            node = (meta or {}).get("langgraph_node")
        if node == "model":
            # 工具调用回合：模型先"说"的一段（如「已定位到相关章节…我再取回代码」）放在 content，
            real_calls = [tc for tc in (getattr(chunk, "tool_call_chunks", None) or []) if tc.get("name")]
            speech = getattr(chunk, "content", "") or ""
            reasoning = getattr(chunk, "reasoning_content", None)
            if not reasoning:
                reasoning = (getattr(chunk, "additional_kwargs", {}) or {}).get("reasoning_content")
            if real_calls:
                seg = (str(reasoning) if reasoning else "") + ("\n" if reasoning and speech else "") + speech
                if seg.strip():
                    mark_first_event()
                    yield {"type": "thought", "content": seg.strip()}
                continue
            # 纯正文回合：推理 → thought；正文 → 最终回答 token
            if reasoning:
                mark_first_event()
                yield {"type": "thought", "content": str(reasoning)}
            if speech:
                mark_first_event()
                if not first_token:
                    # 首个回答正文 token 距开始执行的延迟（首 token 延迟）
                    mark_stage("llm_first_token_ms", (time.perf_counter() - t0) * 1000)
                    first_token = True
                yield {"type": "token", "content": speech}
        elif node == "tools" or (isinstance(chunk, ToolMessage) and node == "HumanInTheLoopMiddleware.after_model"):
            # 工具结果：前端展示。展示走 artifact 的干净原文 / 剥掉边界标记（与 /history 回显同一策略）：
            # 模型侧 content 已包外部资料边界、带随机串，不该漏给用户看（见 app/engine/core/safety.py）
            tm_name = getattr(chunk, "name", None)
            if tm_name:
                mark_first_event()
                artifact = getattr(chunk, "artifact", None) or {}
                display = artifact.get("content") or strip_boundary(getattr(chunk, "content", "") or "")
                event = {"type": "tool", "status": "done", "name": tm_name, "content": display}
                event["outcome"] = tool_outcome(chunk)
                event["id"] = getattr(chunk, "id", None)
                yield event
                for ref in artifact_refs_from_tool(chunk):
                    if ref["rel_path"] in emitted:
                        continue
                    emitted.add(ref["rel_path"])
                    yield {"type":"artifact", "path":ref["rel_path"],"filename":ref["filename"],"format":ref["format"]}

    # 回答生成结束（含工具调用与最终回答），记录生成阶段总耗时
    mark_stage("llm_total_ms", (time.perf_counter() - t0) * 1000)

    # 检测是否停留在中断（HumanInTheLoop 写盘确认 / 澄清反问），按类型分发事件
    snapshot = await graph.aget_state(config)
    # 停在中断（next 非空且 tasks 带 interrupts）→ 等确认/作答；否则正常收尾
    if intr := pending_interrupt(snapshot):
        interrupt_value = intr.value
        if interrupt_value and interrupt_value.get("type") == "clarify":
            # 澄清反问：把问题（及校验失败提示）原样抛给前端
            yield {
                "type": "ask_clarify",
                "interrupt_id": intr.id,
                "session_id": session_id,
                "questions": interrupt_value.get("questions") or [],
                "max_questions": interrupt_value.get("max_questions", 3),
                "error": interrupt_value.get("error") or "",
            }
        else:
            actions = _public_review_actions(interrupt_value, snapshot.values)
            prompt = "助手准备写入文件，请确认以下操作："
            if any(action["name"] == "run_python" for action in actions):
                prompt = "请审核 Python 代码、输入文件和预期输出，再确认是否执行以下操作。"
            elif any(action["name"] == "publish_python" for action in actions):
                prompt = "Python 执行已结束，请确认是否发布以下文件。"
            yield {
                "type": "ask_confirm",
                "interrupt_id": intr.id,
                "session_id": session_id,
                "message": prompt,
                "actions": actions,
            }
    else:
        metrics = get_metrics()
        done_event = {"type": "done", "session_id": session_id}
        # 引用卡片与产物都从 checkpoint 的本轮消息回溯：确认中断后续跑时旧工具消息不会重放，
        # 只看流里的增量会漏掉确认前的检索证据与写文件结果。
        messages = (snapshot.values or {}).get("messages") or []
        # 纠错前的流式正文只作过程展示，最终答案以持久化的本轮末条消息为准。
        turn = current_turn_messages(messages)
        if turn and turn[-1].type == "ai" and not getattr(turn[-1], "tool_calls", None):
            done_event["answer_content"] = turn[-1].text
            if metrics is not None:
                metrics.answer_content = turn[-1].text
        done_event["citations"] = collect_citations(turn)
        done_event["artifacts"] = collect_artifacts(turn)
        for message in turn:
            if getattr(message, "name", None) == "run_python":
                for ref in artifact_refs_from_tool(message):
                    if ref["rel_path"] not in emitted:
                        emitted.add(ref["rel_path"])
                        yield {"type": "artifact", "path": ref["rel_path"], "filename": ref["filename"], "format": ref["format"]}
        if metrics is not None:
            # 附带观测字段便于评测脚本与客户端直接关联回答和检索证据；
            # 同一份数据随后仍会由 flush_metrics 写入 metrics.log。
            done_event.update(
                {
                    "request_id": metrics.request_id,
                    "retrieved_chunk_ids": list(metrics.retrieved_chunk_ids),
                }
            )
        yield done_event


# HITL 确认卡片只需要展示参数，不把整段文件正文/模板数据原样推给前端：
# 这些正文可能很大，且确认信息已在 description 里截断展示。
_REVIEW_ARG_KEYS: dict[str, tuple[str, ...]] = {
    "write_file": ("filename",),
    "append_file": ("filename",),
    "edit_file": ("filename", "replace_all"),
}


def _public_review_actions(interrupt_value: dict | None, state: dict) -> list[dict]:
    """把 HITL 的 action_requests 收窄成前端确认卡片所需的字段。"""
    actions: list[dict] = []
    for request in (interrupt_value or {}).get("action_requests") or ():
        if not isinstance(request, dict):
            continue
        name = str(request.get("name") or "")
        args = request.get("args") if isinstance(request.get("args"), dict) else {}
        keys = _REVIEW_ARG_KEYS.get(name, ())
        brief = {key: args.get(key) for key in keys if args.get(key) not in (None, "")}
        if name and (target := write_target(request, state)):
            brief["filename"] = target.as_posix()
        actions.append(
            {
                "name": name,
                "description": str(request.get("description") or ""),
                "args": brief,
            }
        )
    return actions
