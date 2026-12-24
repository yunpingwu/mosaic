"""审批仅对事件中展示的中断生效。"""

import asyncio
from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest
from fastapi import HTTPException

from app.web.services.assistant import chat


@pytest.mark.parametrize("decision", ["approve", "reject"])
def test_resume_scoped_to_displayed_actions(monkeypatch, decision):
    intr = SimpleNamespace(id="a", value={"action_requests": [{}, {}]})
    other = SimpleNamespace(id="b", value={"action_requests": [{}]})
    snap = SimpleNamespace(values={}, next=("model",), interrupts=(intr, other))
    graph = AsyncMock()
    graph.aget_state.return_value = snap
    monkeypatch.setattr(chat, "get_graph", lambda: graph)
    args = dict(user_id=1, session_id="s", query="", kb=None)
    cmd, _, _ = asyncio.run(chat.prepare_chat(**args, decision=decision, interrupt_id="a"))
    assert cmd.resume == {"a": {"decisions": [{"type": decision}] * 2}}
    for invalid in ({"decision": decision}, {"decision": decision, "interrupt_id": "b"}, {"clarify_answers": [], "interrupt_id": "a"}):
        with pytest.raises(HTTPException) as exc:
            asyncio.run(chat.prepare_chat(**args, **invalid))
        assert exc.value.status_code == 409
    graph.aupdate_state.assert_not_called()
