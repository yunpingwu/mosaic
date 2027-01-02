from collections.abc import Iterator

from langchain_core.messages import AIMessage, ToolMessage

from app.engine.core.message_sources import is_summary_message


def current_turn_messages(messages: list) -> list:
    """本轮消息切片：最后一条非摘要用户消息之后；摘要回顾不算轮边界。"""
    for index in range(len(messages) - 1, -1, -1):
        message = messages[index]
        if message.type == "human" and not is_summary_message(message):
            return messages[index + 1 :]
    return messages


def turn_receipts(messages: list) -> Iterator[tuple[dict, ToolMessage]]:
    """本轮逐批配对，避免模型在后续批次复用 tool_call_id 时串用结果。"""
    calls = {}
    for msg in current_turn_messages(messages):
        if isinstance(msg, AIMessage):
            calls = {c["id"]: c for c in msg.tool_calls}
        elif isinstance(msg, ToolMessage):
            call = calls.get(msg.tool_call_id)
            if call and call["name"] == msg.name:
                yield call, msg
