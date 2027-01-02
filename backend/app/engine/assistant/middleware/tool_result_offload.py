"""大工具结果外溢：全文落任务目录，消息只留 head/tail + 指针。

checkpoint 里最占体积的是检索原文（``artifact.content``）。外溢后 state 只存预览与
文件路径，完整原文仍在工作区，模型可 ``read_file`` 回读；history 回显也能从
``artifact.full_path`` 取回全文。
"""

from __future__ import annotations

from collections.abc import Awaitable, Callable
from pathlib import Path
from tempfile import NamedTemporaryFile
from typing import Any

from langchain.agents.middleware import AgentMiddleware
from langchain_core.messages import ToolMessage
from langgraph.prebuilt.tool_node import ToolCallRequest
from langgraph.types import Command

from app.engine.assistant.state import AssistantState
from app.engine.assistant.workspace.paths import resolve, task_root
from app.engine.core import logger
from app.engine.core.safety import wrap_untrusted
from app.engine.trace import get_metrics

# 超过这个字符量才外溢；检索结果 p50 约 9k，这条只挡真正的大块
DEFAULT_THRESHOLD_CHARS = 30_000
_PREVIEW_HEAD = 4_000
_PREVIEW_TAIL = 1_000


class ToolResultOffloadMiddleware(AgentMiddleware[AssistantState]):
    """``content_and_artifact`` 工具的大结果落盘；其他工具/小结果原样放行。"""

    state_schema = AssistantState

    def __init__(self, threshold_chars: int = DEFAULT_THRESHOLD_CHARS) -> None:
        super().__init__()
        self.threshold_chars = threshold_chars

    async def awrap_tool_call(
        self,
        request: ToolCallRequest,
        handler: Callable[[ToolCallRequest], Awaitable[ToolMessage | Command[Any]]],
    ) -> ToolMessage | Command[Any]:
        result = await handler(request)
        if not isinstance(result, ToolMessage):
            return result
        artifact = result.artifact if isinstance(result.artifact, dict) else {}
        content = artifact.get("content")
        if not isinstance(content, str) or len(content) < self.threshold_chars:
            return result
        state = getattr(request, "state", None) or {}
        try:
            root = task_root(state.get("workspace"), state.get("task_id"))
        except ValueError:
            logger.warning("工具结果外溢跳过：任务沙箱未初始化")
            return result

        tool_call_id = str(request.tool_call.get("id") or "result")
        safe_name = "".join(ch if ch.isalnum() or ch in "-_" else "_" for ch in tool_call_id)[:80]
        try:
            path = resolve(root, f"tool_results/{safe_name}.md")
            path.parent.mkdir(parents=True, exist_ok=True)
            # 不同轮次可能复用工具调用 ID，历史全文不能被新结果覆盖。
            try:
                with path.open("x", encoding="utf-8") as stream:
                    stream.write(content)
            except FileExistsError:
                with NamedTemporaryFile("w", dir=path.parent, suffix=".md", delete=False, encoding="utf-8") as stream:
                    stream.write(content)
                    path = Path(stream.name)
        except (OSError, ValueError) as exc:
            logger.warning(f"工具结果外溢失败，保留原结果: {exc}")
            return result

        preview = (
            content[:_PREVIEW_HEAD]
            + f"\n\n…（完整内容已落盘：{path.relative_to(root).as_posix()}；可用 read_file 分页读取）\n\n"
            + content[-_PREVIEW_TAIL:]
        )
        # 外溢后的预览仍来自外部工具：模型侧继续包边界，不能因为裁剪而漏掉防护
        label = "知识库" if artifact.get("chunks") else "工具结果"
        preview = wrap_untrusted(preview, label)
        new_artifact = {
            **artifact,
            "content": preview,
            "full_path": str(path),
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


__all__ = ["DEFAULT_THRESHOLD_CHARS", "ToolResultOffloadMiddleware"]
