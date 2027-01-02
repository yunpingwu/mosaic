"""SSE 收尾清理：只有完整 done 才调 aprune(keep_latest)，暂停/失败不清理。

桩：假图（只给 aget_state/astream）、假 checkpointer 记录 aprune 调用；
"""

import asyncio
from types import SimpleNamespace
from typing import Any

from app.web.services.assistant import chat as chat_service


class _FakeGraph:
    def __init__(self, snapshot: Any, *, fail: Exception | None = None) -> None:
        self._snapshot = snapshot
        self._fail = fail

    async def aget_state(self, config) -> Any:
        return self._snapshot

    async def astream(self, run_input, *, config, stream_mode, durability):
        if self._fail is not None:
            raise self._fail
        if False:  # pragma: no cover - 只为让函数成为异步生成器
            yield None


class _FakeCheckpointer:
    def __init__(self, *, fail: Exception | None = None) -> None:
        self.calls: list[tuple[list[str], str]] = []
        self._fail = fail

    async def aprune(self, thread_ids, *, strategy: str = "keep_latest") -> None:
        self.calls.append((list(thread_ids), strategy))
        if self._fail is not None:
            raise self._fail


def _snapshot(*, pending_interrupt: dict | None = None) -> SimpleNamespace:
    """正常收尾（无中断）或带挂起中断的快照；next 非空且有 interrupts 才判中断。"""
    if pending_interrupt is None:
        return SimpleNamespace(values={"messages": []}, tasks=(), next=None)
    intr = SimpleNamespace(id="current", value=pending_interrupt)
    return SimpleNamespace(values={"messages": []}, interrupts=(intr,), next=("model",))


def _run(
    monkeypatch,
    tmp_path,
    *,
    snapshot: SimpleNamespace,
    checkpointer: _FakeCheckpointer,
    config: dict | None = None,
    fail: Exception | None = None,
) -> list[str]:
    monkeypatch.setattr(chat_service, "get_graph", lambda: _FakeGraph(snapshot, fail=fail))
    monkeypatch.setattr(chat_service, "get_checkpointer", lambda: checkpointer)
    run_config = config or {"configurable": {"thread_id": "7:s1"}}

    async def collect() -> list[str]:
        return [frame async for frame in chat_service.chat_events({}, run_config, "s1", "问题")]

    return asyncio.run(collect())


def test_done_prunes_current_thread_keep_latest(monkeypatch, tmp_path) -> None:
    """完整收尾后清理当前 thread：只保留最新 checkpoint，不误清其他线程。"""
    checkpointer = _FakeCheckpointer()

    frames = _run(monkeypatch, tmp_path, snapshot=_snapshot(), checkpointer=checkpointer)

    assert any('"type": "done"' in frame for frame in frames)
    assert checkpointer.calls == [(["7:s1"], "keep_latest")]


def test_pending_confirm_does_not_prune(monkeypatch, tmp_path) -> None:
    """写盘确认是中途暂停：挂起状态后续还要续跑，不能触发清理。"""
    checkpointer = _FakeCheckpointer()
    snapshot = _snapshot(
        pending_interrupt={
            "action_requests": [{"name": "write_file", "args": {"filename": "a.md"}, "description": "写文件"}],
            "review_configs": [],
        }
    )

    frames = _run(monkeypatch, tmp_path, snapshot=snapshot, checkpointer=checkpointer)

    assert any('"type": "ask_confirm"' in frame for frame in frames)
    assert checkpointer.calls == []


def test_error_does_not_prune(monkeypatch, tmp_path) -> None:
    """流执行报错走 error 帧，没有 done，不清理半途状态。"""
    checkpointer = _FakeCheckpointer()

    frames = _run(
        monkeypatch,
        tmp_path,
        snapshot=_snapshot(),
        checkpointer=checkpointer,
        fail=ValueError("知识库未登记"),
    )

    assert any('"type": "error"' in frame for frame in frames)
    assert checkpointer.calls == []


def test_prune_failure_does_not_break_done_stream(monkeypatch, tmp_path) -> None:
    """清理失败只告警：done 帧必须照常送达，不能让已完成的回答变成异常。"""
    checkpointer = _FakeCheckpointer(fail=RuntimeError("db down"))

    frames = _run(monkeypatch, tmp_path, snapshot=_snapshot(), checkpointer=checkpointer)

    assert any('"type": "done"' in frame for frame in frames)
    assert checkpointer.calls == [(["7:s1"], "keep_latest")]


def test_prune_falls_back_to_session_id_without_thread_config(monkeypatch, tmp_path) -> None:
    """config 缺 thread_id 时用 session_id 兜底，不把空线程名传给 aprune。"""
    checkpointer = _FakeCheckpointer()

    _run(
        monkeypatch,
        tmp_path,
        snapshot=_snapshot(),
        checkpointer=checkpointer,
        config={"configurable": {}},
    )

    assert checkpointer.calls == [(["s1"], "keep_latest")]


def test_index_failure_preserves_answer_and_prior_checkpoint(monkeypatch, tmp_path):
    from unittest.mock import AsyncMock

    save = AsyncMock(side_effect=RuntimeError("index unavailable"))
    monkeypatch.setattr(chat_service, "index_snapshot", save)
    saver = _FakeCheckpointer()
    frames = _run(monkeypatch, tmp_path, snapshot=_snapshot(), checkpointer=saver)
    assert any('"type": "done"' in frame for frame in frames)
    assert save.await_count == 2 and not saver.calls
