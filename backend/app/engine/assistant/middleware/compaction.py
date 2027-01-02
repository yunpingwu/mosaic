"""会话压缩：把模型视图收成「最新回顾 + 最近若干轮」，state 原文一条不动。

只追加回顾并推进 ``compacted_upto`` 水位线；摘要失败或产出为空时 state 原样保留。
"""

from __future__ import annotations

import time
from collections.abc import Awaitable, Callable
from typing import Any

from langchain.agents.middleware import AgentMiddleware, ModelRequest, ModelResponse
from langchain_core.messages import AnyMessage, HumanMessage
from langchain_core.messages.utils import get_buffer_string
from langgraph.runtime import Runtime

from app.engine.assistant.context.builder import ContextBuilder
from app.engine.assistant.prompts import load_assistant_prompt
from app.engine.assistant.state import AssistantState
from app.engine.config import current_context_window
from app.engine.core import logger
from app.engine.core.message_sources import SUMMARY_SOURCE, is_plan_recitation, is_summary_message
from app.engine.infra.llm import get_llm_client
from app.engine.trace import get_metrics, mark_stage

# 中文正文的 token 折算口径：logs 里 192 次真实调用实测的中位数（p5 0.76 / p95 1.57 字符）
CHARS_PER_TOKEN = 1.3
TRIGGER_RATIO = 0.9
# 压缩后视图里保留的最近轮数（按 HumanMessage 数）：留给指代消解与追问足够的上下文
KEEP_TURNS = 2
# 可压部分至少占触发线这么多才值得压：不然只是把上一份回顾回炉，越摘越糊
MIN_DROPPED_RATIO = 0.1
# 请求里不随消息走的固定开销（静态壳 + 工具 schema ≈ 8k token，实测），兜底估算时补上
FIXED_OVERHEAD_TOKENS = 8_000
# 摘要调用在观测里的角色标签（口径见 app/engine/trace/llm_usage.py 的 _ROLE_TAG）
_SUMMARY_ROLE_TAG = "trace_role:summary"


# ── 纯函数：视图、触发、切点（都不依赖 state，单独可测）──────────────


def estimate_state_chars(messages: list[AnyMessage]) -> int:
    """估算 state 正文体积（字符）：正文 + 工具调用实参。

    这是 checkpoint 体积的代理指标；真实 checkpoint 字节要等归档层落地后再测。
    """
    chars = 0
    for message in messages:
        chars += len(str(message.content))
        for call in getattr(message, "tool_calls", None) or ():
            chars += len(str(call.get("args")))
    return chars


def estimate_tokens(messages: list[AnyMessage]) -> int:
    """字符口径的 token 估算（兜底用）：正文 + 工具调用实参的字符数按实测比例折算。"""
    return int(estimate_state_chars(messages) / CHARS_PER_TOKEN)


def reported_tokens(messages: list[AnyMessage]) -> int | None:
    """取最后一条 AI 消息里 provider 上报的 ``total_tokens``（含系统提示词与工具 schema，比字符估算可信）；没上报返回 None。"""
    for message in reversed(messages):
        if message.type != "ai":
            continue
        usage = getattr(message, "usage_metadata", None) or {}
        total = usage.get("total_tokens")
        return int(total) if isinstance(total, int) else None
    return None


def view_messages(messages: list[AnyMessage], bookmark: str | None) -> list[AnyMessage]:
    """按水位线裁出模型视图：最新回顾置顶 + 水位线之后的消息。

    水位线缺失时保留完整对话。旧 checkpoint 中的计划重述指令仅在模型视图中过滤。
    """
    # 先定位再过滤，旧水位线本身也可能是一条计划重述消息。
    index = next((i for i, m in enumerate(messages) if m.id == bookmark), None) if bookmark else None
    latest = latest_summary(messages)
    if index is None:
        # 归档会移除水位线消息。仅在摘要明确对应当前水位线时去重并置顶，保留全部真实消息。
        if not bookmark or latest is None or latest.additional_kwargs.get("compacted_upto") != bookmark:
            return [m for m in messages if not is_plan_recitation(m)]
        index = -1
    kept = [m for m in messages[index + 1 :] if not is_summary_message(m) and not is_plan_recitation(m)]
    return [latest, *kept] if latest is not None else kept


def latest_summary(messages: list[AnyMessage]) -> AnyMessage | None:
    """取最后一条回顾消息（压缩只保留最新一份进视图）。"""
    return next((m for m in reversed(messages) if is_summary_message(m)), None)


def summarize_cutoff(view: list[AnyMessage], keep_turns: int) -> int:
    """保留区起点：倒数第 ``keep_turns`` 条**用户提问**的下标；不够则 0（无可压）。

    回顾本身是 HumanMessage，数轮次时要排除，否则它会被当成一轮用户提问。
    """
    humans = [i for i, m in enumerate(view) if m.type == "human" and not is_summary_message(m)]
    return humans[-keep_turns] if len(humans) >= keep_turns else 0


# ── 中间件 ──────────────────────────────────────────────


class HistoryCompactionMiddleware(AgentMiddleware[AssistantState]):
    """轮边界压缩：超线才动、压完只追加、失败不写。

    Args:
        llm: 摘要模型；缺省取主模型并关思考（带 ``trace_role:summary`` 标签）。
        context_window: 模型窗口（token）；缺省按当前供应商配置取。
    """

    state_schema = AssistantState

    def __init__(
        self,
        *,
        llm: Any = None,
        context_window: int | None = None,
        trigger_ratio: float = TRIGGER_RATIO,
        keep_turns: int = KEEP_TURNS,
    ) -> None:
        super().__init__()
        self.llm = llm if llm is not None else get_llm_client(enable_thinking=False).with_config(tags=[_SUMMARY_ROLE_TAG])
        self.window = context_window if context_window is not None else current_context_window()
        self.trigger_ratio = trigger_ratio
        self.keep_turns = keep_turns

    def _window(self, state: AssistantState) -> int:
        return min(self.window, state.get("context_window") or self.window)

    # ── 轮首：要不要压 ────────────────────────────────────

    async def abefore_agent(self, state: AssistantState, runtime: Runtime) -> dict[str, Any] | None:
        """超线且确有可压内容时生成回顾，返回 state 增量；否则原样返回 None（不动 state）。"""
        messages = state.get("messages") or []
        metrics = get_metrics()
        if metrics is not None:
            metrics.context["state_message_count"] = len(messages)
            metrics.context["state_estimated_chars"] = estimate_state_chars(messages)
        bookmark = state.get("compacted_upto")
        view = view_messages(messages, bookmark)
        window = self._window(state)
        threshold = max(int(window * self.trigger_ratio), 1)
        trigger = self._trigger(ContextBuilder().build(view), threshold)
        if trigger is None:
            return None

        cutoff = summarize_cutoff(view, self.keep_turns)
        if cutoff <= 0:
            return None
        dropped, kept = view[:cutoff], view[cutoff:]
        if all(is_summary_message(message) for message in dropped):
            return None  # 回顾本身再长也不能成为唯一的摘要输入。
        dropped_tokens = estimate_tokens(dropped)
        if dropped_tokens < threshold * MIN_DROPPED_RATIO:
            # 可压的只剩上一份回顾：硬压等于把回顾反复回炉，等信息攒够再说
            logger.info(f"会话已超触发线但可压内容太薄（≈{dropped_tokens} token），本轮不压缩")
            return None

        start = time.perf_counter()
        summary = await self._summarize(dropped, state.get("kb_name") or "未选择知识库（通用对话）", window)
        mark_stage("compaction_ms", (time.perf_counter() - start) * 1000)
        if not summary:
            return None

        # 新水位线 = 被压掉消息里最后一条**真实消息**的 id（回顾不占水位线）
        new_bookmark = next(
            (str(message.id) for message in reversed(dropped) if not is_summary_message(message) and message.id),
            None,
        ) or bookmark
        logger.info(
            f"会话压缩（{trigger['source']} {trigger['tokens']} ≥ {threshold}）：压掉 {len(dropped)} 条"
            f"（≈{dropped_tokens} token），保留最近 {len(kept)} 条；等待归档后移出 checkpoint"
        )
        if metrics is not None:
            metrics.compacted = {
                "context_window": window,
                "threshold": threshold,
                "trigger_tokens": trigger["tokens"],
                "trigger_source": trigger["source"],
                "trigger_reported": trigger["reported"],
                "trigger_estimated": trigger["estimated"],
                "dropped_msgs": len(dropped),
                "dropped_tokens": dropped_tokens,
                "kept_msgs": len(kept),
                "bookmark": new_bookmark,
            }
        # 只追加：回顾进消息流（打标，回显与计数会过滤掉），水位线写 state 供视图裁剪
        return {
            "messages": [HumanMessage(content=summary, additional_kwargs={"lc_source": SUMMARY_SOURCE, "compacted_upto": new_bookmark})],
            "compacted_upto": new_bookmark,
        }

    async def awrap_model_call(
        self,
        request: ModelRequest,
        handler: Callable[[ModelRequest], Awaitable[ModelResponse]],
    ) -> ModelResponse:
        """按水位线裁请求视图：回顾置顶 + 水位线之后的消息（过滤旧计划重述）。

        只测视图构建耗时，不含模型调用等待；state 消息数与字符数是 checkpoint 体积的代理读数。
        """
        bookmark = (request.state or {}).get("compacted_upto")
        messages = request.messages or []
        start = time.perf_counter()
        view = view_messages(messages, bookmark)
        build_ms = (time.perf_counter() - start) * 1000
        metrics = get_metrics()
        if metrics is not None:
            metrics.context["state_message_count"] = len(messages)
            metrics.context["view_message_count"] = len(view)
            metrics.context["view_build_ms"] = round(build_ms, 2)
            metrics.context["view_build_total_ms"] = round(
                float(metrics.context.get("view_build_total_ms") or 0.0) + build_ms, 2
            )
        if not bookmark and len(view) == len(messages):
            return await handler(request)
        return await handler(request.override(messages=view))

    # ── 内部 ────────────────────────────────────────────

    def _trigger(self, view: list[AnyMessage], threshold: int | None = None) -> dict[str, Any] | None:
        """到线返回触发读数，否则 None。

        口径取「上报值」与「字符估算」的较大者：两者量的不是同一刻——上报值是**上一次调用**
        的用量，估算量的是**当前视图**（多一条新提问、可能多几段工具结果），所以估算常常略大，
        这不是异常。只有**压根没有上报读数**才说明服务端没回 usage、口径真的退化了，那时才告警。
        """
        reported = reported_tokens(view)
        estimated = estimate_tokens(view) + FIXED_OVERHEAD_TOKENS
        used = max(reported or 0, estimated)
        if used < (threshold or int(self.window * self.trigger_ratio)):
            return None
        if reported is None:
            logger.warning(f"会话压缩触发口径没有 provider 上报读数（服务端没回 usage？），退化为字符估算 ≈{estimated}")
        return {
            "tokens": used,
            "source": "reported" if reported is not None else "estimated",
            "reported": reported,
            "estimated": estimated,
        }

    async def _summarize(self, dropped: list[AnyMessage], scope: str, window: int | None = None) -> str:
        # 补一个空轮次边界，让最后一个被归档的轮次也走与主模型相同的历史投影。
        history = ContextBuilder().build([*dropped, HumanMessage("")])[:-1]
        body = get_buffer_string(history, format="xml")
        template = load_assistant_prompt("summary")
        # 按序列化后的长度分段，预留模板和输出空间。任一段失败都不推进归档。
        size = int((window or self.window) * 0.75) - len(template) - len(scope)
        if size < 128:
            logger.warning("摘要输入超出本次可处理范围，保留原始消息")
            return ""
        summaries = []
        for start in range(0, len(body), size):
            prompt = template.format(scope=scope, messages=body[start:start + size])
            try:
                response = await self.llm.ainvoke(prompt)
            except Exception as exc:
                logger.warning(f"会话压缩调用失败，本轮保留完整历史（下轮再试）: {exc!r}")
                return ""
            text = str(getattr(response, "text", "") or "").strip()
            if not text:
                return ""
            summaries.append(text)
        return "\n\n".join(summaries)


__all__ = [
    "CHARS_PER_TOKEN",
    "HistoryCompactionMiddleware",
    "estimate_state_chars",
    "estimate_tokens",
    "latest_summary",
    "reported_tokens",
    "summarize_cutoff",
    "view_messages",
]
