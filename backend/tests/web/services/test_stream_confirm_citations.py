"""SSE 事件：ask_confirm 带确认卡片明细，done 带本轮引用来源。

HITL 续跑不重放确认前的工具消息，因此 done 的引用必须从 checkpoint 的本轮消息回溯，
不能只在流里累积——这里用假图钉住这条路径。
"""

import asyncio
from types import SimpleNamespace
from typing import Any

from langchain_core.messages import AIMessage, HumanMessage, ToolMessage

from app.web.services import assistant as svc


def _run(monkeypatch, snapshot: Any) -> list[dict]:
    class _Graph:
        async def aget_state(self, config) -> Any:
            return snapshot

        async def astream(self, run_input, *, config, stream_mode, durability):
            if False:  # pragma: no cover - 只提供异步生成器形态，不产出 chunk
                yield None

    monkeypatch.setattr(svc.lifecycle, "assistant_graph", _Graph())
    return asyncio.run(_collect())


async def _collect() -> list[dict]:
    return [event async for event in svc.stream_assistant({}, {"configurable": {}}, "s1")]


def _citation(cid: str) -> dict:
    return {
        "id": cid,
        "chunk_id": f"{cid}_full",
        "kind": "kb",
        "kb_name": "数据库系统概论",
        "location": "第3章 > 3.1",
        "snippet": "数据库系统的三级模式结构。",
    }


def test_done_collects_citations_from_turn_tool_artifacts(monkeypatch) -> None:
    """done 事件带本轮引用；用最后一条用户消息划界，不把上一轮的来源混进来。"""
    messages = [
        HumanMessage(content="上一轮问题"),
        ToolMessage(
            content="旧结果",
            tool_call_id="old",
            name="knowledge_search",
            artifact={"citations": [_citation("ch_old")]},
        ),
        AIMessage(content="上一轮回答"),
        HumanMessage(content="这一轮问题"),
        ToolMessage(
            content="新结果",
            tool_call_id="new",
            name="knowledge_search",
            artifact={"citations": [_citation("ch_new")]},
        ),
        AIMessage(content="这一轮回答"),
    ]
    snapshot = SimpleNamespace(values={"messages": messages}, tasks=(), next=None)

    events = _run(monkeypatch, snapshot)

    done = next(event for event in events if event["type"] == "done")
    assert [citation["id"] for citation in done["citations"]] == ["ch_new"]


def test_done_collects_artifacts_from_turn_tools(monkeypatch) -> None:
    """done 事件带本轮产物：写文件工具看 tool_calls 参数，内部目录与上一轮产物不算。"""
    messages = [
        HumanMessage(content="上一轮"),
        AIMessage(content="", tool_calls=[{"name": "write_file", "args": {"filename": "旧.md"}, "id": "old"}]),
        ToolMessage(content="旧写入", tool_call_id="old", name="write_file"),
        AIMessage(content="上一轮回答"),
        HumanMessage(content="这一轮"),
        AIMessage(
            content="",
            tool_calls=[
                {"name": "write_file", "args": {"filename": "artifacts/总结.md"}, "id": "w1"},
                {"name": "append_file", "args": {"filename": "scratch/草稿.md"}, "id": "w2"},
                {"name": "deck_create", "args": {}, "id": "d1"},
            ],
        ),
        ToolMessage(content="已写入", tool_call_id="w1", name="write_file"),
        ToolMessage(content="已追加", tool_call_id="w2", name="append_file"),
        ToolMessage(
            content="已生成 PPT",
            tool_call_id="d1",
            name="deck_create",
            artifact={"type": "artifact", "rel_path": "汇报.pptx", "filename": "汇报.pptx", "format": "pptx"},
        ),
        AIMessage(content="这一轮回答"),
    ]
    snapshot = SimpleNamespace(values={"messages": messages}, tasks=(), next=None)

    events = _run(monkeypatch, snapshot)

    done = next(event for event in events if event["type"] == "done")
    assert done["artifacts"] == [
        {"filename": "总结.md", "rel_path": "artifacts/总结.md", "format": "md"},
        {"filename": "汇报.pptx", "rel_path": "汇报.pptx", "format": "pptx"},
    ]


def test_ask_confirm_carries_action_cards_without_full_content(monkeypatch) -> None:
    """ask_confirm 带 name/description/收窄后的 args；完整正文不推给前端，卡片只靠预览。"""
    value = {
        "action_requests": [
            {
                "name": "write_file",
                "args": {"filename": "artifacts/报告.md", "content": "整篇正文" * 5000},
                "description": "写入（同名文件会被整体覆盖）：artifacts/报告.md",
            }
        ],
        "review_configs": [{"action_name": "write_file", "allowed_decisions": ["approve", "reject"]}],
    }
    snapshot = SimpleNamespace(
        values={"messages": []},
        interrupts=(SimpleNamespace(id="current", value=value),),
        next=("model",),
    )

    events = _run(monkeypatch, snapshot)

    confirm = next(event for event in events if event["type"] == "ask_confirm")
    assert confirm["interrupt_id"] == "current"
    assert confirm["actions"][0]["name"] == "write_file"
    assert confirm["actions"][0]["args"] == {"filename": "artifacts/报告.md"}
    assert "整篇正文" not in str(confirm), "确认事件泄漏了完整文件正文"
    assert "artifacts/报告.md" in confirm["actions"][0]["description"]


def test_citations_keep_order_and_latest_metadata_after_refresh(monkeypatch):
    from app.web.services.assistant.read_models import build_history

    messages = [
        HumanMessage("比较"),
        ToolMessage("1", name="knowledge_search", tool_call_id="1", artifact={"citations": [_citation("a"), _citation("b")]}),
        ToolMessage("2", name="knowledge_search", tool_call_id="2", artifact={"citations": [dict(_citation("a"), snippet="更新")]}),
        AIMessage("完成"),
    ]
    expected = [dict(_citation("a"), snippet="更新"), _citation("b")]
    assert build_history(messages)[-1]["citations"] == expected
    events = _run(monkeypatch, SimpleNamespace(values={"messages": messages}, next=None))
    assert events[-1]["citations"] == expected
