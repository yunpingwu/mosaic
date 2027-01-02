"""大工具结果外溢：全文落盘、消息只留预览与 full_path。"""

import asyncio

from langchain_core.messages import ToolMessage
from langgraph.prebuilt.tool_node import ToolCallRequest

from app.engine.assistant.middleware.tool_result_offload import ToolResultOffloadMiddleware
from app.engine.assistant.workspace import paths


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
    monkeypatch.setattr(paths, "MATERIAL_ROOT", tmp_path)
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
    assert (tmp_path / "u1/t1" / full_path).read_text(encoding="utf-8") == full
    assert result.artifact["chunks"] == [{"id": "ch1"}], "原有元数据不能丢"


def test_small_result_is_untouched(monkeypatch) -> None:
    middleware = ToolResultOffloadMiddleware(threshold_chars=10_000)

    async def handler(_request):
        return _result("小结果")

    result = asyncio.run(middleware.awrap_tool_call(_request(), handler))
    assert result.content == "小结果"
    assert "offloaded" not in result.artifact


def test_missing_workspace_is_skipped(tmp_path, monkeypatch) -> None:
    monkeypatch.setattr(paths, "MATERIAL_ROOT", tmp_path)
    middleware = ToolResultOffloadMiddleware(threshold_chars=10)

    async def handler(_request):
        return _result("x" * 100)

    result = asyncio.run(middleware.awrap_tool_call(_request(), handler))
    assert result.content == "x" * 100
    assert "offloaded" not in result.artifact, "没有沙箱时不能落盘，应原样返回"


def test_reused_call_id_does_not_replace_previous_full_text(tmp_path, monkeypatch):
    monkeypatch.setattr(paths, "MATERIAL_ROOT", tmp_path)
    middleware = ToolResultOffloadMiddleware(threshold_chars=1000)
    request = _request(state={"workspace":"u1", "task_id":"t1"})

    async def run(content):
        async def handle(_request):
            return _result(content)
        result = await middleware.awrap_tool_call(request, handle)
        return tmp_path / "u1/t1" / result.artifact["full_path"]

    first = asyncio.run(run("A" * 40000))
    second = asyncio.run(run("B" * 40000))
    assert first != second
    assert first.read_text() == "A" * 40000 and second.read_text() == "B" * 40000


def test_turn_budget_counts_args_and_parallelism(tmp_path, monkeypatch):
    from langchain_core.messages import AIMessage, HumanMessage

    monkeypatch.setattr(paths, "MATERIAL_ROOT", tmp_path)
    state = {
        "workspace": "u1", "task_id": "t1",
        "messages": [
            HumanMessage("任务"),
            _result("旧" * 2000),
            AIMessage("", tool_calls=[{"id": str(i), "name": "lookup", "args": {"code": "字" * 600}} for i in range(2)]),
        ],
    }
    middleware = ToolResultOffloadMiddleware(turn_chars=6000)

    async def handler(_):
        return ToolMessage(content="正文" * 900, name="lookup", tool_call_id="1")

    result = asyncio.run(middleware.awrap_tool_call(_request(state=state), handler))
    assert result.artifact["full_chars"] == 1800
    assert "content" not in result.artifact
    assert (tmp_path / "u1/t1" / result.artifact["full_path"]).read_text() == "正文" * 900
    state["messages"].append(HumanMessage("下一轮"))
    assert asyncio.run(middleware.awrap_tool_call(_request(state=state), handler)).artifact is None


def test_preserve_approval_error_and_reread(tmp_path, monkeypatch):
    monkeypatch.setattr(paths, "MATERIAL_ROOT", tmp_path)
    middleware = ToolResultOffloadMiddleware(threshold_chars=1000)
    request = _request(state={"workspace": "u1", "task_id": "t1"})

    async def handler(_):
        return msg

    for fields in (
        {"artifact": {"type": "python_pending"}},
        {"artifact": {"verification": {"issues": ["未通过"]}}},
        {"status": "error"},
        {"name": "read_file", "artifact": {"rel_path": "tool_results/c1.md"}},
    ):
        msg = ToolMessage(content="x" * 4000, tool_call_id="c1", **fields)
        assert asyncio.run(middleware.awrap_tool_call(request, handler)) is msg
    assert not list(tmp_path.iterdir())
