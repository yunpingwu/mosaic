"""长期记忆请求模型（面板新增/编辑）。"""

from __future__ import annotations

from typing import Literal

from pydantic import BaseModel, Field

MemoryKind = Literal["fact", "preference", "goal", "project", "procedure", "progress"]
MemoryStatus = Literal["active", "candidate", "superseded", "archived"]


class MemoryCreateRequest(BaseModel):
    content: str = Field(..., min_length=1, max_length=1000, description="一条简洁、稳定的记忆")
    kind: MemoryKind = Field(default="fact", description="记忆类型")
    importance: int = Field(default=3, ge=1, le=5, description="重要度 1-5，轮首选择时优先")
    project_id: str | None = Field(default=None, max_length=64, description="可选项目 ID")
    tags: list[str] = Field(default_factory=list, max_length=20, description="可选标签")


class MemoryUpdateRequest(BaseModel):
    content: str | None = Field(default=None, min_length=1, max_length=1000)
    kind: MemoryKind | None = None
    importance: int | None = Field(default=None, ge=1, le=5)
    status: MemoryStatus | None = None
    project_id: str | None = Field(default=None, max_length=64)


__all__ = ["MemoryCreateRequest", "MemoryKind", "MemoryStatus", "MemoryUpdateRequest"]
