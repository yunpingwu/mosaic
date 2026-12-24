"""有工具回执时，在本轮第一次准备结束时做一次无工具检查。"""

import asyncio
import json
import time

from langchain.agents.middleware import AgentMiddleware, hook_config
from langchain_core.messages import AIMessage, HumanMessage, RemoveMessage, SystemMessage, ToolMessage
from pydantic import BaseModel, Field, StrictBool

from app.engine.assistant.context.completion_receipts import build_completion_receipts
from app.engine.assistant.middleware.budget import SessionBudgetMiddleware
from app.engine.assistant.prompts import load_assistant_prompt
from app.engine.assistant.state import AssistantState
from app.engine.assistant.tools.receipts import tool_outcome
from app.engine.assistant.turn_artifacts import current_turn_messages
from app.engine.config import budget_config
from app.engine.core import logger
from app.engine.core.safety import wrap_untrusted
from app.engine.infra.llm import bind_structured_output, get_llm_client
from app.engine.trace import get_metrics, mark_stage


class StopDecision(BaseModel):
    allow: StrictBool
    reason: str = Field(max_length=400)


async def check_completion(requirement: str, tools: list[ToolMessage], answer: str) -> StopDecision:
    payload = {"requirement": requirement, "receipts": [], "answer": answer}
    remaining = 24000 - len(json.dumps(payload, ensure_ascii=False))
    payload["receipts"] = build_completion_receipts(tools, remaining)
    if not payload["receipts"]:
        return StopDecision(allow=True, reason="")
    data = json.dumps(payload, ensure_ascii=False)
    client = get_llm_client(enable_thinking=False, max_retries=0, timeout=8).model_copy(update={"max_tokens": 256})
    checker = bind_structured_output(client, StopDecision)
    return await checker.ainvoke(
        [SystemMessage(load_assistant_prompt("completion")), HumanMessage(data)],
        config={"tags": ["trace_role:completion", "nostream"]},
    )


class TaskCompletionMiddleware(AgentMiddleware[AssistantState]):
    state_schema = AssistantState

    def __init__(self, budget: SessionBudgetMiddleware | None = None):
        self.budget = budget

    async def awrap_model_call(self, request, handler):
        feedback = request.state.get("completion_feedback")
        if feedback:
            note = SystemMessage(
                "请依据用户原要求和工具回执核对以下意见，仅修复明确遗漏或更正回答。"
                "不要重复成功操作或重试被拒绝的操作。无法继续时如实说明。\n" + wrap_untrusted(feedback, "检查意见")
            )
            request = request.override(messages=[*request.messages, note])
        return await handler(request)

    @hook_config(can_jump_to=["model"])
    async def aafter_model(self, state: AssistantState, runtime):
        feedback = state.get("completion_feedback")
        if feedback is not None:
            # 空串标记已纠错，后续工具循环和审批恢复不再注入或检查。
            return {"completion_feedback": ""} if feedback else None
        answer = state["messages"][-1]
        if not isinstance(answer, AIMessage) or answer.tool_calls or state.get("budget_exhausted"):
            return None
        if self.budget and state.get("session_cost", 0) >= budget_config.limit:
            return None
        tools = [m for m in current_turn_messages(state["messages"]) if isinstance(m, ToolMessage)]
        if not tools or any(tool_outcome(m) in {"rejected", "cancelled", "pending"} for m in tools):
            return None

        start = time.perf_counter()
        reason = ""
        outcome = "allow"
        try:
            async with asyncio.timeout(8):
                decision = await check_completion(state["requirement"], tools, answer.text)
            if not decision.allow:
                reason = decision.reason.strip()
        except Exception as exc:
            outcome = "error"
            logger.warning(f"完成检查不可用，保留原回答（{type(exc).__name__}）")
        mark_stage("completion_ms", (time.perf_counter() - start) * 1000)
        # 预算钩子已先于本钩子执行，补记检查调用的增量。
        updates = (self.budget.fold_cost(state) or {}) if self.budget else {}
        if self.budget and updates.get("session_cost", 0) >= budget_config.limit:
            reason = ""
            outcome = "budget"
        if metrics := get_metrics():
            metrics.context["completion"] = "block" if reason else outcome
        if reason:
            runtime.stream_writer("answer_reset")
            updates.update(
                messages=[RemoveMessage(id=answer.id)],
                completion_feedback=reason,
                jump_to="model",
            )
        return updates or None
