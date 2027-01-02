"""在连接级临时表上验证建表、旧会话回填、裁剪、并发与删除。"""

import asyncio
from contextlib import asynccontextmanager
from types import SimpleNamespace
from unittest.mock import AsyncMock

import psycopg
import pytest
from langchain_core.messages import AIMessage, HumanMessage

from app.engine.config import postgres_config
from app.web.repo.assistant import sessions as repo
from app.web.services.assistant import read_models


@pytest.mark.integration
def test_postgres_session_index(monkeypatch):
    async def exercise():
        async with await psycopg.AsyncConnection.connect(postgres_config.uri, connect_timeout=5) as conn:
            @asynccontextmanager
            async def connection():
                yield conn

            monkeypatch.setattr(repo, "get_assistant_pool", lambda: SimpleNamespace(connection=connection))
            monkeypatch.setattr(repo, "assistant_schema", lambda: "pg_temp")
            await conn.execute("""
                CREATE TEMP TABLE checkpoints (
                    thread_id text, checkpoint_ns text, checkpoint_id text,
                    checkpoint jsonb DEFAULT jsonb_build_object('ts',now()),
                    PRIMARY KEY (thread_id, checkpoint_ns, checkpoint_id)
                )
            """)
            await conn.execute("""
                INSERT INTO pg_temp.checkpoints (thread_id,checkpoint_ns,checkpoint_id)
                VALUES ('7:a','','1'),('7:a','sub','2'),('71:a','','1'),('cli:a','','1')
            """)
            await repo.setup_sessions()
            assert len(await repo.list_threads("7:")) == 1
            graph = AsyncMock()
            graph.aget_state.return_value = SimpleNamespace(
                config={"configurable": {"checkpoint_id": "1"}},
                values={"messages": [HumanMessage("第一问"), AIMessage("答复")]}, next=(),
            )
            monkeypatch.setattr(read_models, "get_graph", lambda: graph)
            first = await read_models.sessions(7)
            assert first[0]["title"] == "第一问" and first[0]["message_count"] == 2
            await repo.setup_sessions()
            assert await read_models.sessions(7) == first
            graph.aget_state.assert_awaited_once()
            await conn.execute("INSERT INTO pg_temp.checkpoints (thread_id,checkpoint_ns,checkpoint_id) VALUES ('7:a','','2')")
            await repo.save_summary("7:a", "2", {"title": "新"})
            await repo.save_summary("7:a", "1", {"title": "旧"})
            await conn.execute("DELETE FROM pg_temp.checkpoints WHERE thread_id='7:a' AND checkpoint_id='1'")
            assert (await read_models.sessions(7))[0]["title"] == "新"
            await conn.execute("DELETE FROM pg_temp.checkpoints WHERE thread_id='7:a'")
            assert await read_models.sessions(7) == []
            assert len(await repo.list_threads("71:")) == 1

    asyncio.run(exercise())
