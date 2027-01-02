"""从已裁过摘要水位线的消息构建模型视图。只投影完整往轮，不向 state 写回。"""

import re
from collections.abc import Iterator
from dataclasses import dataclass

from langchain_core.messages import AIMessage, AnyMessage, ToolMessage

from app.engine.assistant.context.failures import LEGACY_CREATORS, compact_error, failure_target
from app.engine.assistant.context.tool_history import compact_reply, has_verification_issues
from app.engine.assistant.tools.registry import TOOL_REGISTRY, HistoryPolicy
from app.engine.assistant.turns.messages import current_turn_messages
from app.engine.assistant.turns.results import artifact_ref_from_tool
from app.engine.core.message_sources import TURN_INSTRUCTION_SOURCE, is_summary_message
from app.engine.core.tool_outcome import tool_outcome


@dataclass(frozen=True)
class CallGroup:
    start: int
    ai: AIMessage
    replies: list[ToolMessage]


def complete_groups(history: list[AnyMessage]) -> Iterator[CallGroup]:
    """仅在连续的同一批次中按 ID 配对。跨轮可能复用 ID，回执顺序也可能颠倒。"""
    for i, ai in enumerate(history):
        if not isinstance(ai, AIMessage) or not ai.tool_calls or ai.invalid_tool_calls:
            continue
        if not isinstance(ai.content, str):
            continue  # 多模态块可能同时携带工具实参，保留原始协议
        ids = [call.get("id") for call in ai.tool_calls]
        if not all(ids) or len(set(ids)) != len(ids):
            continue
        end = i + 1
        while end < len(history) and isinstance(history[end], ToolMessage):
            end += 1
        replies = {m.tool_call_id: m for m in history[i + 1 : end]}
        if end - i - 1 != len(ids) or set(ids) != replies.keys():
            continue
        ordered = [replies[key] for key in ids]
        if all(r.name == c["name"] for c, r in zip(ai.tool_calls, ordered, strict=True)):
            yield CallGroup(i, ai, ordered)


def _record(call: dict, reply: ToolMessage) -> tuple[str, str] | None:
    """返回（结构化产物路径或空串，简短记录）。不能确认成功的调用保留原始消息。"""
    name, args = call["name"], call["args"]
    spec = TOOL_REGISTRY.get(name)
    outcome = tool_outcome(reply)
    if outcome == "rejected":
        if reply.artifact == {"type": "python_rejected"}:
            return "", "代码已执行，用户拒绝发布，没有交付文件。未经用户重新要求不要重试。"

        target = args.get("filename") or args.get("output_name") or ""
        return "", f"用户拒绝了 {name} {target}，未执行。未经用户重新要求不要重试。"
    if has_verification_issues(reply):
        return None
    data = reply.artifact if isinstance(reply.artifact, dict) else {}
    if outcome == "unchanged" and data.get("rel_path"):
        return "", "内容未变化"
    if outcome != "success":
        return None
    if name == "run_python" and data.get("type") in {"calculation", "artifacts"}:
        return "", ""
    if name in LEGACY_CREATORS:
        ref = artifact_ref_from_tool(reply, call)
        return (ref["rel_path"], "") if ref else None
    if spec is None and name != "artifact_read":
        return None
    if name == "artifact_read":
        return "", ""
    if spec.history == HistoryPolicy.SKILL:
        if data.get("type") == "skill" and data.get("name") == args.get("name"):
            return "", ""
    if spec.history == HistoryPolicy.FILE_WRITE:
        ref = artifact_ref_from_tool(reply, call)
        if ref:
            return "", ""
        if data.get("type") == "internal_write":
            return "", ""
    return None


def _without_workspace_body(message: AnyMessage) -> AnyMessage:
    """混合批次或失败调用仍保留配对协议，去掉往轮文件正文和镜像参数。"""
    if isinstance(message, AIMessage) and message.tool_calls:
        calls = []
        for call in message.tool_calls:
            spec = TOOL_REGISTRY.get(call["name"])
            if spec is None or spec.review:
                args = {k: v for k, v in call["args"].items() if k in {"output_name", "filename", "source", "format"}}
                call = {**call, "args": args}
            calls.append(call)
        if calls != message.tool_calls:
            kwargs = {k: v for k, v in message.additional_kwargs.items() if k != "tool_calls"}
            return message.model_copy(update={"tool_calls": calls, "additional_kwargs": kwargs})
    if (
        isinstance(message, ToolMessage)
        and message.name == "run_python"
        and tool_outcome(message) == "success"
        and not has_verification_issues(message)
    ):
        return message.model_copy(update={"content": "往轮脚本输出已省略。", "artifact": None})
    if isinstance(message, ToolMessage) and message.status == "success" and message.name in {"read_file", "artifact_read", "list_files"}:
        return message.model_copy(update={"content": "往轮工作区读取已省略，需要时重新读取。", "artifact": None})
    return message


class ContextBuilder:
    def build(self, messages: list[AnyMessage]) -> list[AnyMessage]:
        messages = [compact_error(m) if isinstance(m, ToolMessage) and tool_outcome(m) == "error" else m for m in messages]
        boundary = len(messages) - len(current_turn_messages(messages)) - 1
        if boundary <= 0:
            return messages
        history = messages[:boundary]
        replacements: dict[int, list[AnyMessage]] = {}
        cited = {}
        turns = []
        turn = 0
        for msg in history:
            if msg.type == "human" and not is_summary_message(msg):
                turn += 1
            if isinstance(msg, AIMessage) and not msg.tool_calls:
                cited.setdefault(turn, set()).update(re.findall(r"\[([\w.-]+)\]", msg.text))
            turns.append(turn)
        successes = set()
        failures = {}
        for group in reversed(list(complete_groups(history))):
            calls = group.ai.tool_calls
            records = [_record(c, r) for c, r in zip(calls, group.replies, strict=True)]
            if len(calls) == 1:
                call, reply = calls[0], group.replies[0]
                key = (turns[group.start], call["name"])
                if records[0] and records[0][0]:
                    successes.add((*key, records[0][0]))
                else:
                    path = failure_target(call, reply)
                    if path:
                        target = (*key, path)
                        if target in successes or failures.get(target) == (call["args"], reply.text):
                            records = [("", "")]
                        failures[target] = (call["args"], reply.text)
            paths = [record[0] for record in records if record and record[0]]
            if None in records or len(paths) != len(set(paths)):
                # 同批并发写同一路径时无法推断胜出者。混合批次保留调用协议。
                for i in range(group.start + 1, group.start + 1 + len(calls)):
                    reply = history[i]
                    replacements[i] = [compact_reply(reply, cited.get(turns[i]))]
                continue
            parts = [group.ai.content] if group.ai.content else []
            parts.extend(text for _, text in records if text)
            replacements[group.start] = [AIMessage(content="\n".join(parts))] if parts else []
            for i in range(group.start + 1, group.start + 1 + len(calls)):
                replacements[i] = []

        view = []
        for i, message in enumerate(history):
            if message.type == "system" and message.additional_kwargs.get("lc_source") == TURN_INSTRUCTION_SOURCE:
                continue  # 当时的目标已由用户原话保留，过期的动态指令不再发送
            for item in replacements.get(i, [message]):
                view.append(_without_workspace_body(item))
        return [*view, *messages[boundary:]]
