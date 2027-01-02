"""工具正文去重与外置。软预算计入同轮的实参、已保留正文和并发调用。"""

from __future__ import annotations

import asyncio
import json
from collections.abc import Awaitable, Callable
from pathlib import Path
from tempfile import NamedTemporaryFile
from typing import Any

from langchain.agents.middleware import AgentMiddleware
from langchain_core.messages import AIMessage, ToolMessage
from langgraph.prebuilt.tool_node import ToolCallRequest
from langgraph.types import Command

from app.engine.assistant.context.tool_history import has_verification_issues
from app.engine.assistant.state import AssistantState
from app.engine.assistant.turns.messages import current_turn_messages
from app.engine.assistant.workspace.paths import resolve, task_root
from app.engine.config import agent_config
from app.engine.core import logger
from app.engine.core.safety import strip_boundary, wrap_untrusted
from app.engine.core.tool_outcome import tool_outcome
from app.engine.trace import get_metrics


def _remaining(state: dict, budget: int) -> int:
    parallel = 1
    for msg in current_turn_messages(state.get("messages") or []):
        if isinstance(msg, ToolMessage):
            budget -= len(msg.text)
        elif isinstance(msg, AIMessage) and msg.tool_calls:
            budget -= sum(len(json.dumps(call["args"], ensure_ascii=False)) for call in msg.tool_calls)
            # 同一批工具共享同一个输入快照，按调用数分配，避免并发各自花完整预算。
            parallel = len(msg.tool_calls)
    return max(0, budget // parallel)


def _store(root: Path, name: str, content: str) -> Path:
    path = resolve(root, f"tool_results/{name}.md")
    path.parent.mkdir(parents=True, exist_ok=True)
    try:
        stream = path.open("x", encoding="utf-8")
    except FileExistsError:
        stream = NamedTemporaryFile("w", dir=path.parent, suffix=".md", delete=False, encoding="utf-8")
    with stream:
        stream.write(content)
    return Path(stream.name)


class ToolResultOffloadMiddleware(AgentMiddleware[AssistantState]):
    """保留审批、验证和错误证据。外置失败时原样返回。"""

    state_schema = AssistantState

    def __init__(self, threshold_chars: int | None = None, turn_chars: int | None = None) -> None:
        super().__init__()
        self.threshold_chars = threshold_chars or agent_config.tool_result_chars
        self.turn_chars = turn_chars or agent_config.turn_tool_chars

    async def awrap_tool_call(
        self,
        request: ToolCallRequest,
        handler: Callable[[ToolCallRequest], Awaitable[ToolMessage | Command[Any]]],
    ) -> ToolMessage | Command[Any]:
        result = await handler(request)
        if not isinstance(result, ToolMessage):
            return result
        if not isinstance(result.content, str) or (result.artifact is not None and not isinstance(result.artifact, dict)):
            return result
        artifact = result.artifact or {}
        if tool_outcome(result) != "success" or has_verification_issues(result) or result.name == "load_skill":
            return result
        if artifact.get("offloaded") or (result.name == "read_file" and str(artifact.get("rel_path")).startswith("tool_results/")):
            return result  # 分页回读不能再次外置
        clean = strip_boundary(result.content)
        content = artifact.get("content", clean)
        if not isinstance(content, str) or not content:
            return result
        state = getattr(request, "state", None) or {}
        remaining = _remaining(state, self.turn_chars)
        if len(content) < self.threshold_chars and (len(content) <= remaining or len(content) <= 1000):
            if "content" in artifact and content == clean:
                metadata = {k: v for k, v in artifact.items() if k != "content"}
                return result.model_copy(update={"artifact": {**metadata, "inline_content": True}})
            return result
        try:
            root = task_root(state.get("workspace"), state.get("task_id"))
        except ValueError:
            logger.warning("工具结果外溢跳过：任务沙箱未初始化")
            return result

        tool_call_id = str(request.tool_call.get("id") or "result")
        safe_name = "".join(ch if ch.isalnum() or ch in "-_" else "_" for ch in tool_call_id)[:80]
        try:
            path = await asyncio.to_thread(_store, root, safe_name or "result", content)
        except (OSError, ValueError) as exc:
            logger.warning(f"工具结果外溢失败，保留原结果: {exc}")
            return result

        size = min(5000, max(600, remaining - 160), max(2, len(content) // 2))
        tail = max(1, size // 5)
        preview = (
            content[:size - tail]
            + f"\n\n…（完整内容已落盘：{path.relative_to(root).as_posix()}；可用 read_file 分页读取）\n\n"
            + content[-tail:]
        )
        # 外溢后的预览仍来自外部工具：模型侧继续包边界，不能因为裁剪而漏掉防护
        label = "知识库" if artifact.get("chunks") else "工具结果"
        preview = wrap_untrusted(preview, label)
        new_artifact = {
            **{k: v for k, v in artifact.items() if k != "content"},
            "full_path": path.relative_to(root).as_posix(),
            "full_chars": len(content),
            "offloaded": True,
        }
        metrics = get_metrics()
        if metrics is not None:
            metrics.context["tool_output_offloaded"] = int(
                metrics.context.get("tool_output_offloaded") or 0
            ) + 1
            metrics.context["tool_output_offloaded_chars"] = int(
                metrics.context.get("tool_output_offloaded_chars") or 0
            ) + len(content)
        logger.info(f"工具结果外溢: {safe_name} {len(content)} 字符 → {path}")
        return result.model_copy(update={"content": preview, "artifact": new_artifact})


__all__ = ["ToolResultOffloadMiddleware"]
