"""对话入口的记忆门禁：临时会话的历史设置优先于本轮请求。"""

from __future__ import annotations

import asyncio
from types import SimpleNamespace

from app.web.services import assistant as svc


def test_temporary_thread_clears_profile_even_if_request_omits_flag(monkeypatch) -> None:
    class _Graph:
        async def aget_state(self, _config):
            return SimpleNamespace(
                values={"memory_enabled": False, "messages": []},
                tasks=(),
                next=None,
            )

    monkeypatch.setattr(svc.lifecycle, "assistant_graph", _Graph())

    assistant_input, _config, _session = asyncio.run(
        svc.prepare_chat(
            user_id=1,
            session_id="s1",
            kb=None,
            user_profile="不该注入的记忆",
            query="继续",
            deep=False,
        )
    )

    assert assistant_input["memory_enabled"] is False
    assert assistant_input["user_profile"] == "", "临时会话的历史设置没有盖住本轮 profile"
