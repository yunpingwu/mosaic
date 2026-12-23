"""仅修改模型视图。失败回执去掉框架重复的参数，重试按轮次和实际目标归并。"""

import re
from pathlib import PurePosixPath

from langchain_core.messages import ToolMessage

from app.engine.assistant.tools.registry import TOOL_REGISTRY, HistoryPolicy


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
    name, args = call["name"], call["args"]
    spec = TOOL_REGISTRY.get(name)
    if not spec or spec.history != HistoryPolicy.ARTIFACT:
        return None
    if reply.text.startswith("User rejected the tool call"):
        return None
    # 新消息有明确错误状态，旧 checkpoint 才需要识别文本。
    if reply.status != "error" and not reply.text.startswith(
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
    ):
        return None
    if not spec.source_arg:
        return args.get("filename") if isinstance(args.get("filename"), str) else None
    default = spec.tool.args_schema.model_fields["output_name"].default
    path = args.get("output_name", default)
    if not isinstance(path, str):
        return None
    path = path.strip() or default
    return path if PurePosixPath(path).suffix else path + PurePosixPath(default).suffix
