"""大工具结果外溢：全文落盘、消息只留预览与 full_path。"""

import asyncio
from pathlib import Path

from langchain_core.messages import ToolMessage
from langgraph.prebuilt.tool_node import ToolCallRequest

from app.engine.assistant.middleware.tool_result_offload import ToolResultOffloadMiddleware
from app.engine.assistant.tools import files as file_tools


def _request(call_id: str = "c1", state: dict | None = None) -> ToolCallRequest:
    return ToolCallRequest(
        tool_call={"name": "knowledge_search", "args": {"query": "q"}, "id": call_id},
        tool=None,
        state=state or {},
        runtime=None,
    )


def _result(content: str) -> ToolMessage:
    return ToolMessage(
        content=content,
        tool_call_id="c1",
        name="knowledge_search",
        artifact={"content": content, "chunks": [{"id": "ch1"}]},
    )


def test_large_artifact_is_offloaded(tmp_path, monkeypatch) -> None:
    monkeypatch.setattr(file_tools, "MATERIAL_ROOT", tmp_path)
    (tmp_path / "u1" / "t1").mkdir(parents=True)
    full = "长" * 40_000
    middleware = ToolResultOffloadMiddleware(threshold_chars=1_000)

    async def handler(_request):
        return _result(full)

    result = asyncio.run(
        middleware.awrap_tool_call(_request(state={"workspace": "u1", "task_id": "t1"}), handler)
    )

    assert result.artifact["offloaded"] is True
    assert result.artifact["full_chars"] == len(full)
    assert len(result.content) < len(full)
    full_path = result.artifact["full_path"]
    assert full_path.endswith("tool_results/c1.md")
    assert Path(full_path).read_text(encoding="utf-8") == full
    assert result.artifact["chunks"] == [{"id": "ch1"}], "原有元数据不能丢"


def test_small_result_is_untouched(monkeypatch) -> None:
    middleware = ToolResultOffloadMiddleware(threshold_chars=10_000)

    async def handler(_request):
        return _result("小结果")

    result = asyncio.run(middleware.awrap_tool_call(_request(), handler))
    assert result.content == "小结果"
    assert "offloaded" not in result.artifact


def test_missing_workspace_is_skipped(tmp_path, monkeypatch) -> None:
    monkeypatch.setattr(file_tools, "MATERIAL_ROOT", tmp_path)
    middleware = ToolResultOffloadMiddleware(threshold_chars=10)

    async def handler(_request):
        return _result("x" * 100)

    result = asyncio.run(middleware.awrap_tool_call(_request(), handler))
    assert result.content == "x" * 100
    assert "offloaded" not in result.artifact, "没有沙箱时不能落盘，应原样返回"
