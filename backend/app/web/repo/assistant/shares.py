"""对话分享数据访问：新增快照与按 share_id 读取。"""

from __future__ import annotations

from typing import Any

from sqlalchemy.ext.asyncio import AsyncSession

from app.web.models import Share


class ShareRepository:
    """分享快照仓储；一个请求一个实例，事务由 service 显式提交。"""

    def __init__(self, session: AsyncSession) -> None:
        self._session = session

    async def add(self, row: dict[str, Any]) -> Share:
        share = Share(**row)
        self._session.add(share)
        await self._session.flush()
        return share

    async def get(self, share_id: str) -> Share | None:
        return await self._session.get(Share, share_id)

    async def commit(self) -> None:
        await self._session.commit()

    async def rollback(self) -> None:
        await self._session.rollback()
