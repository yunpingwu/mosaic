"""消息来源标记：用 ``additional_kwargs["lc_source"]`` 区分回顾、本轮指令等非对话消息。

常量与判据只在本文件定义，回显与会话计数一律复用，别再抄字面量。
"""

from __future__ import annotations

from langchain_core.messages import AnyMessage

# 会话压缩注入的回顾（由 tests/engine/test_message_sources.py 钉住）
SUMMARY_SOURCE = "summarization"
# 本轮指令（知识库名 + 任务目标），见 assistant/middleware/prompt.py 的 record_turn_instruction
TURN_INSTRUCTION_SOURCE = "turn_instruction"
# 计划重述（把当前 todos 顶回注意力尾部），见 assistant/middleware/planning.py
PLAN_RECITATION_SOURCE = "plan_recitation"


def is_summary_message(message: AnyMessage) -> bool:
    """该消息是否为会话压缩注入的整篇回顾（回显与会话计数一律排除它）。"""
    return (message.additional_kwargs or {}).get("lc_source") == SUMMARY_SOURCE


def is_plan_recitation(message: AnyMessage) -> bool:
    """该消息是否为计划重述（回显/计数不应把它当用户或系统正文）。"""
    return (message.additional_kwargs or {}).get("lc_source") == PLAN_RECITATION_SOURCE
