"""仅修改模型视图。失败回执去掉框架重复的参数，重试按轮次和实际目标归并。"""

import re

from langchain_core.messages import ToolMessage

from app.engine.assistant.tools.policy import write_target
from app.engine.assistant.tools.registry import TOOL_REGISTRY, HistoryPolicy
from app.engine.core.tool_outcome import tool_outcome


def compact_error(reply: ToolMessage) -> ToolMessage:
    text = reply.text
    if not text.startswith(("Error invoking tool '", "Error executing tool '")) or " with error:\n" not in text:
        return reply
    detail = text.rsplit(" with error:\n", 1)[1].strip()
    detail = re.sub(r", input_value=.*?input_type=[^\]]+\]", "]", detail)
    detail = "\n".join(line for line in detail.splitlines() if not line.strip().startswith(("For further information", "Please fix the error")))
    kind = "参数错误" if text.startswith("Error invoking") else "执行错误"
    return reply.model_copy(update={"content": f"{reply.name} {kind}：{detail[:700]}"})


def failure_target(call: dict, reply: ToolMessage) -> str | None:
    name = call["name"]
    spec = TOOL_REGISTRY.get(name)
    if not spec or spec.history != HistoryPolicy.ARTIFACT:
        return None
    outcome = tool_outcome(reply)
    if outcome == "error" and not reply.artifact and reply.text.startswith("User rejected the tool call"):
        return None  # 早期拒绝回执缺少调用 ID
    if outcome != "error" and not (outcome == "success" and not reply.artifact and _legacy_failure(name, reply.text)):
        return None
    target = write_target(call, {})
    return target.as_posix() if target else None


def _legacy_failure(name: str, text: str) -> bool:
    """只有旧 checkpoint 会把无结构化回执的失败记成 success。"""
    return text.startswith(
        (
            "Error invoking tool '",
            f"{name} 参数错误：",
            f"{name} 执行错误：",
            "原文匹配 ",
            "文档校验失败 ",
            "缺少当前版本或文件已变更",
            f"使用 {name} 前需先单独调用 load_skill",
            "（DOCX 生成失败",
            "（PPT 生成失败",
            "（XLSX 生成失败",
        )
    )
