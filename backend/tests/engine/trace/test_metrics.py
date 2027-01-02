"""请求结束时只输出汇总统计。"""

import asyncio
import json
from typing import Any

from langchain_core.language_models.fake_chat_models import GenericFakeChatModel
from langchain_core.messages import AIMessage, HumanMessage
from langchain_core.outputs import ChatGeneration, LLMResult
from langchain_core.tools import tool

import app.engine.trace.metrics as metrics_mod
from app.engine.trace import end_request, llm_usage, mark_tool, start_request

_USAGE: dict[str, Any] = {
    "input_tokens": 1000,
    "output_tokens": 50,
    "total_tokens": 1050,
    "input_token_details": {"cache_read": 800},
}


def _response(content: str = "", tool_calls: list[dict] | None = None) -> LLMResult:
    """造一份带 usage 的 LLMResult：直接喂 handler 的回调，不经过模型。"""
    message = AIMessage(
        content=content,
        tool_calls=tool_calls or [],
        usage_metadata=dict(_USAGE),
    )
    return LLMResult(generations=[[ChatGeneration(message=message)]])


def test_only_aggregate_metrics(capsys, tmp_path, monkeypatch) -> None:
    monkeypatch.chdir(tmp_path)

    @tool
    async def search_textbook(query: str) -> str:
        """检索"""
        mark_tool(query=query, recall=7, kept=2, chunk_ids=["c9", "c1", "c9"])
        return "片段正文"

    start_request("sess-1", "问题")
    handler = llm_usage.get_handler()
    assert handler is not None
    handler.on_chat_model_start(
        {},
        [[HumanMessage(content="问题")]],
        run_id="run-1",
        tags=None,
    )
    handler.on_llm_end(
        _response("先查教材", tool_calls=[{"id": "call_1", "name": "search_textbook", "args": {"query": "q"}}]),
        run_id="run-1",
    )
    asyncio.run(search_textbook.ainvoke({"query": "q"}))
    metrics_mod.flush_metrics()
    end_request()

    record = json.loads(capsys.readouterr().out)["agent_metrics"]
    assert not list(tmp_path.iterdir())
    assert set(record) == {
        "ts", "stage_ms", "llm_calls", "prompt_tokens", "cached_tokens",
        "tool_output_offloaded", "tool_output_offloaded_chars", "context_editing_cleared", "session_index_failed",
        "completion_tokens", "tool_calls", "compacted", "failed", "output_leak_suspected",
    }
    assert record["llm_calls"] == record["tool_calls"] == 1
    assert record["completion_tokens"] == 50
    assert record["prompt_tokens"] == 1000 and record["cached_tokens"] == 800


def test_tool_internal_model_usage_is_counted(capsys):
    inner = GenericFakeChatModel(messages=iter([AIMessage("结果", usage_metadata=_USAGE)]))

    @tool
    async def nested(query: str) -> str:
        """工具内调用模型。"""
        return (await inner.ainvoke(query)).text

    start_request("nested", "问题")
    try:
        asyncio.run(nested.ainvoke({"query": "问题"}))
        metrics_mod.flush_metrics()
    finally:
        end_request()
    record = json.loads(capsys.readouterr().out)["agent_metrics"]
    assert record["tool_calls"] == record["llm_calls"] == 1
    assert (record["prompt_tokens"], record["cached_tokens"], record["completion_tokens"]) == (1000, 800, 50)
