"""长期记忆请求模型（面板手动新增）。"""

from __future__ import annotations

from typing import Literal

from pydantic import BaseModel, Field


class MemoryCreateRequest(BaseModel):
    content: str = Field(..., min_length=1, max_length=1000, description="一条简洁、稳定的记忆")
    kind: Literal["fact", "preference", "goal", "project"] = Field(
        default="fact", description="fact/preference/goal/project"
    )
