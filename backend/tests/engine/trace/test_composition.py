"""离线检查最终绑定的工具、历史调用和供应商实际用量各自独立计量。"""

import json

import httpx
from langchain_core.messages import AIMessage, HumanMessage, SystemMessage, ToolMessage
from langchain_openai import ChatOpenAI

from app.engine.assistant.skills import skill_index_text
from app.engine.assistant.tools.implementations.python import run_python
from app.engine.core.message_sources import SUMMARY_SOURCE, TURN_INSTRUCTION_SOURCE
from app.engine.trace.composition import measure
from app.engine.trace.llm_usage import LLMMetricsCallbackHandler


def test_final_bound_tools_and_provider_usage():
    def respond(request):
        payload = json.loads(request.content)
        assert [t["function"]["name"] for t in payload["tools"]] == ["run_python"]
        return httpx.Response(
            200,
            json={
                "id": "local",
                "model": "offline",
                "object": "chat.completion",
                "created": 1,
                "choices": [{"index": 0, "finish_reason": "stop", "message": {"role": "assistant", "content": "ok"}}],
                "usage": {"prompt_tokens": 500, "completion_tokens": 3, "total_tokens": 503, "prompt_tokens_details": {"cached_tokens": 80}},
            },
        )

    handler = LLMMetricsCallbackHandler()
    messages = [
        SystemMessage(content="系统\n\n" + skill_index_text()),
        HumanMessage(content="回顾", additional_kwargs={"lc_source": SUMMARY_SOURCE}),
        HumanMessage(content="旧问题"),
        AIMessage(content="运行", tool_calls=[{"name": "run_python", "args": {"code": "print('hidden_script')"}, "id": "a"}]),
        ToolMessage(content="hidden_result", name="run_python", tool_call_id="a"),
        HumanMessage(content="新问题"),
        SystemMessage(content="本轮", additional_kwargs={"lc_source": TURN_INSTRUCTION_SOURCE}),
    ]
    with httpx.Client(transport=httpx.MockTransport(respond)) as client:
        model = ChatOpenAI(api_key="offline", model="offline", http_client=client, max_retries=0)
        model.bind_tools([run_python]).invoke(messages, config={"callbacks": [handler]})
    record = handler.steps[0].to_record()
    assert record["tokens"] == {"in": 500, "cached": 80, "out": 3}
    info = record["composition"]
    assert info["tool_count"] == 1 and info["message_count"] == len(messages)
    assert info["estimated_tokens"] == sum(info["parts"].values())
    assert set(info["parts"]) == {
        "system",
        "skill_index",
        "summary",
        "instruction",
        "schemas",
        "history_user",
        "history_ai",
        "history_calls",
        "history_results",
        "current_user",
        "framing",
    }
    assert info["by_tool"]["run_python"] == {key: info["parts"][key] for key in ("schemas", "history_calls", "history_results")}
    assert "hidden_" not in json.dumps(info)


def test_current_calls_without_duplicate_args_or_hidden_artifacts():
    call = {"name": "load_skill", "args": {"name": "presentation"}, "id": "a"}
    messages = [
        HumanMessage(content="问题"),
        AIMessage(content="", tool_calls=[call]),
        ToolMessage(content="技能正文", name="load_skill", tool_call_id="a", artifact={"hidden": "x" * 10000}),
    ]
    before = measure(messages, {})
    messages[1].additional_kwargs["tool_calls"] = [{"function": {"name": "load_skill", "arguments": "x" * 2000}}]
    messages[2].artifact = {}
    assert before == measure(messages, {})
    assert before["parts"]["skill_body"] > 0 and "current_results" not in before["parts"]
    assert before["by_tool"]["load_skill"]["current_calls"] > 0
    assert before["tool_count"] == 0


def test_non_chat_and_missing_usage():
    handler = LLMMetricsCallbackHandler()
    handler.on_llm_start({}, ["hello"], run_id="x")
    handler.on_llm_error(ValueError(), run_id="x")
    record = handler.steps[0].to_record()
    assert record["composition"]["parts"]["prompt"] > 0
    assert record["status"] == "error" and "tokens" not in record
