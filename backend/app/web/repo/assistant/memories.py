"""长期记忆数据访问：只做查询/写入，不掺业务规则。"""

from __future__ import annotations

from sqlalchemy import delete, func, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.web.models.assistant import UserMemory


class MemoryRepository:
    """MemoryService 的数据访问依赖；一个请求一个实例。"""

    def __init__(self, session: AsyncSession) -> None:
        self._session = session

    async def list(self, owner_id: int, limit: int = 50) -> list[UserMemory]:
        statement = (
            select(UserMemory)
            .where(UserMemory.owner_id == owner_id)
            .order_by(UserMemory.updated_at.desc(), UserMemory.memory_id.asc())
            .limit(limit)
        )
        return list((await self._session.execute(statement)).scalars().all())

    async def find_by_content(self, owner_id: int, content: str) -> UserMemory | None:
        statement = select(UserMemory).where(
            UserMemory.owner_id == owner_id, UserMemory.content == content
        )
        return (await self._session.execute(statement)).scalar_one_or_none()

    async def upsert(
        self,
        owner_id: int,
        memory_id: str,
        kind: str,
        content: str,
        source: str = "explicit",
    ) -> UserMemory:
        existing = await self._session.get(UserMemory, memory_id)
        if existing is not None and existing.owner_id == owner_id:
            existing.kind = kind
            existing.content = content
            await self._session.flush()
            return existing
        duplicate = await self.find_by_content(owner_id, content)
        if duplicate is not None:
            duplicate.kind = kind
            await self._session.flush()
            return duplicate
        memory = UserMemory(
            memory_id=memory_id,
            owner_id=owner_id,
            kind=kind,
            content=content,
            source=source,
        )
        self._session.add(memory)
        await self._session.flush()
        return memory

    async def delete(self, owner_id: int, memory_id: str) -> bool:
        result = await self._session.execute(
            delete(UserMemory).where(
                UserMemory.owner_id == owner_id, UserMemory.memory_id == memory_id
            )
        )
        return bool(result.rowcount)

    async def count(self, owner_id: int) -> int:
        statement = select(func.count()).select_from(UserMemory).where(UserMemory.owner_id == owner_id)
        return int((await self._session.execute(statement)).scalar_one())

    async def commit(self) -> None:
        await self._session.commit()

    async def rollback(self) -> None:
        await self._session.rollback()
