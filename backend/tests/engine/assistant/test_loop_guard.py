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
    def call(i, name="list_files", **args):
        return {"name": name, "args": args, "id": str(i)}

    calls = [call(i, query="a", limit=5) for i in range(3)]
    calls.extend([call(3, query="b", limit=5), call(4, "web_search", query="a", limit=5), call(5, limit=5, query="a")])
    assert set(_batch_denials({}, calls, {})) == {"5"}


def test_search_dedup_preserves_other_scopes_and_retries():
    def search(index, **args):
        return {"id": str(index), "name": "knowledge_search", "args": args}

    calls = [search(1, kb_id="a", query="Q"), search(2, query=" Q "), search(3, query="Q", chapter="1"),
             search(4, kb_id="b", query="Q"), search(5, kb_id="all", query="Q")]
    state = {"default_kb_id": "a"}
    assert set(_batch_denials(state, calls, {})) == {"2"}
    first = AIMessage("", tool_calls=calls[:1])
    reply = ToolMessage("结果", tool_call_id="1", name="knowledge_search")
    state["messages"] = [first, reply]
    assert set(_batch_denials(state, calls[1:], {})) == {"2"}
    state["messages"] = [first, reply.model_copy(update={"status": "error"})]
    assert not _batch_denials(state, calls[1:], {})
