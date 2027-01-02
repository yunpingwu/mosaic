"""只在模型视图中缩写可恢复的检索结果。"""

from langchain_core.messages import AnyMessage, ToolMessage

from app.engine.assistant.tools.registry import TOOL_REGISTRY, HistoryPolicy
from app.engine.core.safety import wrap_untrusted
from app.engine.core.tool_outcome import tool_outcome

# 回收的体量门槛（字符）：低于它的结果留在上下文里更划算——重取一次的工具往返，
# 成本高于它每轮占的那点 token（检索实测 p50 9.1k 字符，这条只挡住零散小结果）
_MIN_DEMOTE_CHARS = 2000
# 降级标记写在消息自身：同一线程重入（resume 回中断点）据此跳过，不产生二次改写
_DEMOTED_KEY = "tool_history_demoted"
# 降级后的占位正文：不复述「查了什么、在哪」——检索问句在工具调用参数里本就可见、
# 知识库名每轮指令都带，占位只为说明「原文已回收、要依据请重新取用」。内容由代码写死，
# 不含任何外部字段，无需截断/清洗。
_DEMOTED_CONTENT = "（上一轮工具原文已回收：内容已用于当时的回答，需要依据时请重新取用）"


def recoverable_text(message: AnyMessage) -> str:
    """兼容旧版副本、新版单份内联正文及外置预览。"""
    artifact = getattr(message, "artifact", None) or {}
    if isinstance(artifact, dict) and (artifact.get("inline_content") or artifact.get("offloaded")):
        return message.text
    text = artifact.get("content") if isinstance(artifact, dict) else None
    return text if isinstance(text, str) else ""


def has_verification_issues(message: ToolMessage) -> bool:
    artifact = message.artifact
    evidence = artifact.get("verification") if isinstance(artifact, dict) else None
    return isinstance(evidence, dict) and bool(evidence.get("issues"))


def compact_reply(message: ToolMessage, cited: set[str] | None = None) -> ToolMessage:
    spec = TOOL_REGISTRY.get(message.name)
    if not spec or spec.history != HistoryPolicy.RECOVERABLE:
        return message
    if tool_outcome(message) != "success" or has_verification_issues(message):
        return message
    if message.additional_kwargs.get(_DEMOTED_KEY):
        return message
    # 附件和外置结果可通过工作区重新读取，回执未必带原文副本。
    artifact = message.artifact if isinstance(message.artifact, dict) else {}
    if message.name == "attachment_read" and artifact.get("attachment_id"):
        location = f"附件 {artifact['attachment_id']}，块 {artifact.get('start_block', 0)} 至 {artifact.get('end_block', '')}"
        return message.model_copy(update={"content": _DEMOTED_CONTENT + location})
    if not artifact.get("offloaded") and len(recoverable_text(message)) < _MIN_DEMOTE_CHARS:
        return message
    content = _DEMOTED_CONTENT
    if cited and message.name == "knowledge_search":
        excerpts = []
        for ref in message.artifact.get("citations") or []:
            if not isinstance(ref, dict) or ref.get("id") not in cited:
                continue
            source = " · ".join(str(ref[k])[:60] for k in ("kb_name", "filename", "location") if ref.get(k))
            excerpts.append(f"[{ref['id']}] {source} {str(ref.get('snippet') or '')[:180]}")
            if len(excerpts) == 4:
                break
        if excerpts:
            content += "\n" + wrap_untrusted("\n".join(excerpts), "已引用的知识库摘录")
    return message.model_copy(
        update={
            "content": content,
            "additional_kwargs": {**message.additional_kwargs, _DEMOTED_KEY: True},
        }
    )
