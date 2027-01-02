"""真实 Agent 图和内存持久层，仅替换模型，不访问 API 或数据库。"""

import asyncio
from unittest.mock import AsyncMock

import pytest
from langchain_core.language_models.fake_chat_models import GenericFakeChatModel
from langchain_core.messages import AIMessage

from app.agent import cli
from app.engine.assistant import graph
from app.engine.assistant.middleware import compaction, completion
from app.engine.assistant.workspace import paths
from app.engine.trace import get_metrics


class ScriptedModel(GenericFakeChatModel):
    def bind_tools(self, tools, **kwargs):
        return self


def call(name, **args):
    return AIMessage(content="", tool_calls=[{"name": name, "args": args, "id": "c1"}])


@pytest.fixture(autouse=True)
def allow_completion(monkeypatch):
    decision = completion.StopDecision(allow=True, reason="")
    monkeypatch.setattr(completion, "check_completion", AsyncMock(return_value=decision))


@pytest.fixture
def run(monkeypatch, tmp_path):
    monkeypatch.setattr(paths, "MATERIAL_ROOT", tmp_path)
    monkeypatch.setattr(cli.memory_config, "enabled", True)
    monkeypatch.setattr(cli.memory_config, "semantic_enabled", False)

    def execute(replies, inputs=(), query=None, inspect_session="first"):
        answers = iter(inputs)
        monkeypatch.setattr("builtins.input", lambda prompt: next(answers))
        model = ScriptedModel(messages=iter(replies), disable_streaming=True)
        for module in (graph, compaction):
            monkeypatch.setattr(module, "get_llm_client", lambda **kw: model)

        async def drive():
            async with cli.storage(False) as (saver, store):
                agent = graph.build_graph(checkpointer=saver, store=store)
                result = await cli.chat(agent, store, "first", query)
                assert get_metrics() is None
                snapshot = await agent.aget_state({"configurable": {"thread_id": f"cli:{inspect_session}"}})
                return result, snapshot

        return asyncio.run(drive())

    return execute


def test_direct_answer_and_usage(run, capsys):
    reply = AIMessage(content="四", usage_metadata={"input_tokens": 8, "output_tokens": 1, "total_tokens": 9})
    code, state = run([reply], query="二加二？")
    out = capsys.readouterr().out
    assert code == 0 and not state.interrupts
    assert "Agent > 四" in out and "模型调用 1" in out and "工具回执 0" in out
    assert "输入 8 / 输出 1" in out


def test_followup_and_new_session(run):
    _, state = run([AIMessage(content=s) for s in ("甲", "乙", "丙")], ["第一问", "追问", "/new", "新问题", "/exit"])
    assert [m.content for m in state.values["messages"] if m.type == "human"] == ["第一问", "追问"]


def test_new_session_retains_preference_only(run, monkeypatch):
    monkeypatch.setattr(cli, "uuid4", lambda: "second")
    save = call("save_memory", content="偏好简洁回答", kind="preference")
    _, state = run(
        [save, AIMessage(content="已记录"), AIMessage(content="好的")],
        ["记住我喜欢简洁回答", "/new", "你好", "/exit"],
        inspect_session="second",
    )
    assert "偏好简洁回答" in state.values["user_profile"]
    assert [m.content for m in state.values["messages"] if m.type == "human"] == ["你好"]


def test_cli_streaming_entrypoint(monkeypatch, capsys):
    model = ScriptedModel(messages=iter([AIMessage(content="hello world")]))
    for module in (graph, compaction):
        monkeypatch.setattr(module, "get_llm_client", lambda **kw: model)
    monkeypatch.setattr(cli.llm_config, "provider", "alibaba")
    monkeypatch.setattr(cli.llm_config, "api_key", "offline-test")
    monkeypatch.setattr("sys.argv", ["cli", "-q", "你好"])
    assert cli.cli() == 0
    assert "Agent > hello world" in capsys.readouterr().out


def test_file_listing_and_final_answer(run, capsys):
    code, _ = run([call("list_files"), AIMessage(content="目录为空")], query="列出文件")
    out = capsys.readouterr().out
    assert code == 0
    assert out.index("[无结果] list_files") < out.index("Agent > 目录为空")
    assert "模型调用 2" in out and "输入 未知 / 输出 未知 tokens" in out
    assert out.count("[上下文 #") == 2 and "本轮调用" in out and "本轮回执" in out
    assert "技能索引" in out and "本轮指令" in out


def test_clarify_and_resume(run):
    ask = call("ask_clarification", questions=[{"id": "q1", "question": "格式？", "options": [{"label": "文档", "method": "DOCX"}]}])
    _, state = run([ask, AIMessage(content="好的")], ["导出", "1", "/exit"])
    assert not state.interrupts
    assert any(m.type == "tool" and "DOCX" in str(m.content) for m in state.values["messages"])


@pytest.mark.parametrize("decision", ["", "y"])
def test_file_review(run, tmp_path, decision):
    write = call("write_file", filename="artifacts/test.txt", content="内容")
    _, state = run([write, AIMessage(content="结束")], ["写文件", decision, "/exit"])
    assert not state.interrupts
    path = tmp_path / "cli/first/artifacts/test.txt"
    if decision:
        assert path.read_text() == "内容"
    else:
        assert not path.exists()


def test_one_shot_never_approves(run, tmp_path):
    write = call("write_file", filename="artifacts/test.txt", content="内容")
    code, state = run([write], query="写文件")
    assert code == 2 and state.interrupts
    assert not list(tmp_path.rglob("test.txt"))


def test_missing_api_key(monkeypatch, capsys):
    monkeypatch.setattr(cli.llm_config, "provider", "alibaba")
    monkeypatch.setattr(cli.llm_config, "api_key", "")
    monkeypatch.setattr("sys.argv", ["cli", "-q", "你好"])
    assert cli.cli() == 1
    assert "ALIBABA_API_KEY" in capsys.readouterr().err


def test_failed_step_clears_trace(monkeypatch):
    async def broken_stream(*args):
        raise RuntimeError("模型不可用")
        yield

    monkeypatch.setattr(cli, "stream_assistant", broken_stream)

    async def check():
        with pytest.raises(RuntimeError, match="模型不可用"):
            await cli.run_step(None, "first", {}, {})
        assert get_metrics() is None

    asyncio.run(check())


@pytest.mark.integration
def test_postgres_resume_after_reconnect(monkeypatch):
    """本地 PG 集成检查。独立线程，结束时仅删除本测试创建的 checkpoint。"""
    from uuid import uuid4

    session = str(uuid4())
    thread = f"cli:{session}"
    ask = call("ask_clarification", questions=[{"id": "q1", "question": "什么格式？"}])
    monkeypatch.setattr(cli.memory_config, "enabled", False)
    monkeypatch.setattr(cli.memory_config, "semantic_enabled", False)
    answers = iter(["Markdown", "/exit"])
    monkeypatch.setattr("builtins.input", lambda prompt: next(answers))

    async def check():
        try:
            async with cli.storage(True) as (saver, store):
                agent = graph.build_graph(checkpointer=saver, store=store)
                assert await cli.chat(agent, store, session, "写报告") == 2
            async with cli.storage(True) as (saver, store):
                agent = graph.build_graph(checkpointer=saver, store=store)
                assert await cli.chat(agent, store, session) == 0
                state = await agent.aget_state({"configurable": {"thread_id": thread}})
                assert not state.interrupts
                assert state.values["messages"][-1].content == "已确认"
                assert any(m.type == "tool" and "Markdown" in str(m.content) for m in state.values["messages"])
        finally:
            async with cli.storage(True) as (saver, _):
                await saver.adelete_thread(thread)

    model = ScriptedModel(messages=iter([ask, AIMessage(content="已确认")]), disable_streaming=True)
    for module in (graph, compaction):
        monkeypatch.setattr(module, "get_llm_client", lambda **kw: model)
    asyncio.run(check())
