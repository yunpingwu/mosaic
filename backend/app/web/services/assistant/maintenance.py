"""为完整轮次的即时清理兜底。只处理长期空闲且已结束的 Web 会话。"""

import asyncio
from datetime import UTC, datetime, timedelta

from app.engine.core import logger
from app.web.repo.assistant.sessions import stale_threads
from app.web.services.assistant.lifecycle import get_checkpointer, get_graph
from app.web.services.assistant.read_models import index_snapshot


async def prune_stale_threads() -> int:
    cutoff = datetime.now(UTC) - timedelta(days=1)
    after = ""
    count = 0
    while threads := await stale_threads(after):
        for thread_id in threads:
            try:
                state = await get_graph().aget_state({"configurable": {"thread_id": thread_id}})
                if state.next or state.tasks or state.interrupts or not state.created_at:
                    continue
                if datetime.fromisoformat(state.created_at) >= cutoff:
                    continue
                if getattr(state, "config", None):
                    await index_snapshot(thread_id, state)
                await get_checkpointer().aprune([thread_id], strategy="keep_latest")
                count += 1
            except Exception as exc:
                logger.warning(f"会话快照维护跳过异常线程：{type(exc).__name__}")
        after = threads[-1]
    return count


async def maintain_sessions() -> None:
    while True:
        try:
            await prune_stale_threads()
        except Exception as exc:
            logger.warning(f"会话快照维护失败：{type(exc).__name__}")
        await asyncio.sleep(86400)
