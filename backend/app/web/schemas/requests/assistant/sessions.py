"""会话级操作请求实体：分叉、裁剪另存与原地截断。"""

from __future__ import annotations

from pydantic import BaseModel, Field


class ForkRequest(BaseModel):
    """从指定 AI 回答处开启新对话，保留截至该回答的全部历史。"""

    turn_index: int = Field(..., ge=0, description="分叉点的问答对下标（从 0 开始）")


class TrimRequest(BaseModel):
    """选择若干完整问答轮次另存为新对话。"""

    turn_indexes: list[int] = Field(
        ...,
        min_length=1,
        max_length=200,
        description="要保留的问答对下标（从 0 开始，按原顺序保存）",
    )


class TruncateRequest(BaseModel):
    """原地截断尾部：只保留前 keep_turns 轮。"""

    keep_turns: int = Field(..., ge=1, description="保留的完整问答轮数")
