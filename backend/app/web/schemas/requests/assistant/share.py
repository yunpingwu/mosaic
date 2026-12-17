"""对话分享请求实体。"""

from __future__ import annotations

from pydantic import BaseModel, Field


class ShareCreateRequest(BaseModel):
    """创建分享链接：按问答对下标选择要公开的轮次（一问一答为最小单元）。"""

    session_id: str = Field(..., min_length=1, max_length=64, description="当前会话 ID")
    turn_indexes: list[int] = Field(
        ...,
        min_length=1,
        max_length=200,
        description="要分享的问答对下标（从 0 开始，对应第 1、2… 轮完整问答）",
    )
