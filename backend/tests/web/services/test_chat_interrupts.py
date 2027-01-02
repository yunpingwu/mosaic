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


@pytest.mark.parametrize("missing", ["kb_catalog", "attachments"])
def test_resume_rechecks_previous_resources(monkeypatch, missing):
    intr = SimpleNamespace(id="a", value={"action_requests": [{}]})
    values = dict(kb_catalog=[dict(kb_id="k", collection_name="c", name="K", document_count=1)],
                  attachments=[dict(attachment_id="a", ir_path="a.json", status="ready")])
    graph = AsyncMock()
    graph.aget_state.return_value = SimpleNamespace(values=values, next=("model",), interrupts=(intr,))
    monkeypatch.setattr(chat, "get_graph", lambda: graph)
    args = dict(user_id=1, session_id="s", query="", kb=None, decision="approve", interrupt_id="a", **values)
    assert asyncio.run(chat.prepare_chat(**args))[0].resume
    args[missing] = []
    with pytest.raises(HTTPException) as exc:
        asyncio.run(chat.prepare_chat(**args))
    assert exc.value.status_code == 409


def test_web_decisions_must_match_displayed_batch(monkeypatch):
    intr = SimpleNamespace(id="a", value={"action_requests":[{},{}]})
    graph = AsyncMock()
    graph.aget_state.return_value = SimpleNamespace(values={}, next=("model",), interrupts=(intr,))
    monkeypatch.setattr(chat, "get_graph", lambda: graph)
    params = dict(user_id=1, session_id="s", query="", kb=None, interrupt_id="a")
    cmd, _, _ = asyncio.run(chat.prepare_chat(**params, decisions=["reject","approve"]))
    assert cmd.resume["a"]["decisions"] == [{"type":"reject"},{"type":"approve"}]
    for invalid in ([],["approve"],["reject","invalid"],["approve"] * 3):
        with pytest.raises(HTTPException):
            asyncio.run(chat.prepare_chat(**params, decisions=invalid))
    with pytest.raises(HTTPException):
        asyncio.run(chat.prepare_chat(**params, decision="approve", decisions=["reject","reject"]))


@pytest.mark.parametrize("requested,expected", [(None,128000),(32000,32000),(200000,128000)])
def test_context_window_is_bounded_per_request(monkeypatch, requested, expected):
    graph = AsyncMock()
    graph.aget_state.return_value = SimpleNamespace(values={"context_window":3000},next=None)
    monkeypatch.setattr(chat, "get_graph", lambda: graph)
    monkeypatch.setattr(chat, "current_context_window", lambda: 128000)
    state, _, _ = asyncio.run(chat.prepare_chat(user_id=1,session_id="s",kb=None,query="继续",context_window=requested))
    assert state["context_window"] == expected


def test_resume_accepts_new_parse_cache_but_rejects_changed_source(monkeypatch):
    ref = dict(attachment_id="att_1", source_path="original.pdf", status="uploaded")
    intr = SimpleNamespace(id="a", value={"action_requests": [{}]})
    graph = AsyncMock()
    graph.aget_state.return_value = SimpleNamespace(values={"attachments": [ref]}, next=("model",), interrupts=(intr,))
    monkeypatch.setattr(chat, "get_graph", lambda: graph)
    current = dict(ref, status="ready", ir_path="ir.json", pages=3)
    args = dict(user_id=1, session_id="s", query="", kb=None, decision="approve", interrupt_id="a", attachments=[current])
    assert asyncio.run(chat.prepare_chat(**args))[0].resume
    current["source_path"] = "other.pdf"
    with pytest.raises(HTTPException) as error:
        asyncio.run(chat.prepare_chat(**args))
    assert error.value.status_code == 409
