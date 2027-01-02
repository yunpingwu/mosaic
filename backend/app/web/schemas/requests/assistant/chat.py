"""统一助手的对话请求实体。"""

from __future__ import annotations

from typing import Literal

from pydantic import BaseModel, Field


class ClarifyAnswerRequest(BaseModel):
    """人工对单个澄清问题的作答（回应上轮澄清反问时传）。"""

    id: str = Field(..., description="澄清问题 id（对应 ask_clarify 事件里的 questions[].id）")
    answer: str = Field(..., max_length=2000, description="选中的建议选项 method 原文，或用户自定义回答文本")


class ChatRequest(BaseModel):
    """统一助手的对话请求。

    - 新问题：传 kb_id / query（kb_id 指定默认库，留空时仍可按需选库）；
    - 回应上轮写盘确认：传 session_id + interrupt_id + decisions（按顺序逐项 approve/reject），query 可留空；
    - 回应上轮澄清反问：传 session_id + interrupt_id + clarify_answers（每个问题一条），query 可留空。
    """

    kb_id: str | None = Field(
        default=None,
        max_length=64,
        description="本轮默认知识库 ID，可更换。留空时沿用仍可访问的历史选择，也可按需选库",
    )
    query: str = Field(
        ...,
        min_length=0,
        max_length=2000,
        description="用户问题或资料生成要求；仅在回应写盘确认/澄清反问时可留空",
    )
    web_search_enabled: bool = Field(default=True, description="允许本轮按需搜索和读取网页，续跑沿用原设置")
    temporary: bool = Field(
        default=False,
        description="临时会话：不注入长期记忆、不写入记忆；首轮后随 thread checkpoint 锁定",
    )
    session_id: str | None = Field(default=None, description="会话 ID（裸 ID，缺省时后端生成）")
    interrupt_id: str | None = Field(default=None, description="回应确认或澄清时回传当前事件的 interrupt_id")
    context_window: int | None = Field(default=None, ge=1024, description="模型上下文长度（Token），受服务端上限约束")
    decisions: list[Literal["approve", "reject"]] | None = Field(default=None, min_length=1, description="按审批卡片顺序逐项决定")
    decision: str | None = Field(
        default=None,
        description='"approve"|"reject"：回应上轮停在写盘确认的线程（对该次确认的全部操作统一生效）；缺省视为发新问题',
    )
    clarify_answers: list[ClarifyAnswerRequest] | None = Field(
        default=None,
        description="回应上轮停在澄清的线程：每个澄清问题的作答；缺省视为发新问题",
    )
