"""同批按顺序计数，本轮已拦截的操作不计作执行。"""

from langchain_core.messages import AIMessage, ToolMessage

from app.engine.assistant.middleware.tool_selection import _batch_denials


def test_identical_calls_share_a_limit_across_parallel_batches():
    calls = [{"name": "list_files", "args": {}, "id": str(i)} for i in range(6)]
    state = {"messages": [
        AIMessage("", tool_calls=calls[:2]),
        ToolMessage("成功", name="list_files", tool_call_id="0"),
        ToolMessage("拦截", name="list_files", tool_call_id="1", status="error", artifact={"type": "blocked"}),
    ]}
    assert set(_batch_denials(state, calls[2:], {})) == {"4", "5"}


def test_signature_distinguishes_tools_and_arguments_but_ignores_key_order():
    def call(i, name="knowledge_search", **args):
        return {"name": name, "args": args, "id": str(i)}

    calls = [call(i, query="a", limit=5) for i in range(3)]
    calls.extend([call(3, query="b", limit=5), call(4, "web_search", query="a", limit=5), call(5, limit=5, query="a")])
    assert set(_batch_denials({}, calls, {})) == {"5"}
