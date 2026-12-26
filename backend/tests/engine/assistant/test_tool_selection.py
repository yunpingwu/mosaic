"""用真实 create_agent 循环验证注册、按轮选取、审批和执行，模型只负责输出预定调用。"""

import asyncio
from unittest.mock import AsyncMock
from uuid import uuid4

import pytest
from langchain_core.language_models.fake_chat_models import GenericFakeChatModel
from langchain_core.messages import AIMessage, HumanMessage, ToolMessage
from langgraph.checkpoint.memory import InMemorySaver
from langgraph.types import Command

from app.engine.assistant import graph, skills
from app.engine.assistant.middleware import compaction, completion
from app.engine.assistant.middleware.tool_selection import _batch_denials
from app.engine.assistant.tools import files, policy, registry
from app.engine.assistant.tools.policy import ToolPolicy
from app.engine.assistant.tools.receipts import tool_outcome
from app.engine.core.message_sources import SUMMARY_SOURCE

_CONFIG = {"configurable": {"thread_id": "test-skill"}}
_DECK = {"title": "太阳系", "slides": [{"layout": "cover", "title": "太阳系"}]}


def _input(text="制作演示文稿"):
    return dict(user_id="test", workspace="test", task_id="demo", requirement=text, messages=[HumanMessage(content=text)])


def _call(name, args, call_id="one"):
    return {"name": name, "args": args, "id": call_id}


def _load(name="presentation"):
    return AIMessage(content="", tool_calls=[_call("load_skill", {"name": name})])


def _deck():
    return AIMessage(content="", tool_calls=[_call("deck_create", {"deck": _DECK}, "two")])


class RecordingModel(GenericFakeChatModel):
    seen: list[list[str]] = []
    history: list[list] = []

    def bind_tools(self, tools, **kwargs):
        self.seen.append([tool.name for tool in tools])
        return self

    def _generate(self, messages, *args, **kwargs):
        self.history.append(messages)
        return super()._generate(messages, *args, **kwargs)


@pytest.fixture(autouse=True)
def allow_completion(monkeypatch):
    decision = completion.StopDecision(allow=True, reason="")
    monkeypatch.setattr(completion, "check_completion", AsyncMock(return_value=decision))


@pytest.fixture
def scripted(monkeypatch, tmp_path):
    monkeypatch.setattr(files, "MATERIAL_ROOT", tmp_path)

    def setup(*replies):
        model = RecordingModel(messages=iter(replies), disable_streaming=True)
        for module in (graph, compaction):
            monkeypatch.setattr(module, "get_llm_client", lambda **kw: model)
        return model

    return setup


def test_approval_resume_and_next_turn(scripted, tmp_path):
    model = scripted(_load(), _deck(), AIMessage(content="完成"), AIMessage(content="4"))

    async def run():
        agent = graph.build_graph(InMemorySaver())
        paused = await agent.ainvoke(_input(), _CONFIG)
        assert paused["__interrupt__"][0].value["action_requests"][0]["name"] == "deck_create"
        assert not list(tmp_path.rglob("*.pptx"))
        await agent.ainvoke(Command(resume={"decisions": [{"type": "approve"}]}), _CONFIG)
        assert (tmp_path / "test/demo/deck.pptx").is_file()
        result = await agent.ainvoke(_input("2+2？"), _CONFIG)
        # 保留原始技能正文，仅缩短下一轮模型输入
        assert any(m.name == "load_skill" and "叙事" in m.content for m in result["messages"])

    asyncio.run(run())
    assert ["deck_create" in t for t in model.seen] == [False, True, True, False]
    assert not any("workbook_create" in t or "document_create" in t for t in model.seen)
    assert model.seen[0] == model.seen[-1]
    assert not any(m.name == "load_skill" or getattr(m, "tool_calls", []) for m in model.history[-1])
    assert any("deck.pptx" in m.content and "太阳系" in m.content for m in model.history[-1])


@pytest.mark.parametrize("mode", ["direct", "unknown", "wrong", "parallel"])
def test_denied_before_review_and_execution(scripted, tmp_path, mode):
    calls = [_deck()]
    if mode in {"wrong", "unknown"}:
        calls.insert(0, _load("spreadsheet" if mode == "wrong" else "missing"))
    if mode == "parallel":
        calls[0].tool_calls.insert(0, _load().tool_calls[0])
    scripted(*calls, AIMessage(content="已停止"))
    result = asyncio.run(graph.build_graph(InMemorySaver()).ainvoke(_input(), _CONFIG))
    assert not result.get("__interrupt__")
    errors = [m for m in result["messages"] if isinstance(m, ToolMessage) and m.name == "deck_create"]
    assert len(errors) == 1 and errors[0].status == "error" and "presentation" in errors[0].content
    assert not list(tmp_path.rglob("*.pptx"))


def test_skill_scope_and_policy(monkeypatch):
    select = ToolPolicy(registry.skill_bindings(), has_store=True)
    monkeypatch.setattr(policy.memory_config, "enabled", True)
    monkeypatch.setattr(policy.llm_config, "api_key", "")
    state = _input()
    state["memory_enabled"] = False
    denied = select.denials(state)
    assert {
        "knowledge_list",
        "knowledge_outline",
        "knowledge_search",
        "save_memory",
        "recall_memory",
        "web_search",
        "attachment_read",
        "template_fill",
        "deck_create",
        "image_import",
    } <= denied.keys()
    assert not {"load_skill", "web_fetch", "ask_clarification", "list_files"} & denied.keys()
    state.update(memory_enabled=True, kb_catalog=[{"kb_id": "a", "document_count": 0}])
    state["attachments"] = [{"attachment_id": "a", "status": "parsing"}]
    assert "attachment_list" not in select.denials(state)
    assert {"knowledge_search", "attachment_read", "template_fill"} <= select.denials(state).keys()
    state["attachments"][0].update(status="ready", ir_path="a.json", source_path="a.docx")
    assert not {"save_memory", "knowledge_list", "template_fill", "attachment_read"} & select.denials(state).keys()
    assert "save_memory" in ToolPolicy(select.bindings, has_store=False).denials(state)

    def receipt(name, status="success", tool="load_skill"):
        return ToolMessage(content=name, name=tool, status=status, tool_call_id=name, artifact={"type": "skill", "name": name})

    state["messages"].extend([receipt("presentation", "error"), receipt("presentation", tool="read_file")])
    assert "deck_create" in select.denials(state)
    state["messages"].extend([receipt("presentation"), receipt("spreadsheet"), receipt("presentation")])
    state["messages"].append(HumanMessage(content="回顾", additional_kwargs={"lc_source": SUMMARY_SOURCE}))
    assert not {"deck_create", "image_import", "workbook_create"} & select.denials(state).keys()
    assert "document_create" in select.denials(state)
    state["messages"].append(HumanMessage(content="换个话题"))
    assert "deck_create" in select.denials(state)


@pytest.mark.parametrize("name", ["write_file", "unknown_tool"])
def test_invalid_skill_declarations_fail_at_startup(monkeypatch, name):
    monkeypatch.setattr(registry, "list_skills", lambda: [{"name": "bad", "tools": [name]}])
    with pytest.raises(skills.SkillError, match=name):
        registry.skill_bindings()


def test_thread_isolation_and_budget(scripted):
    model = scripted(_load(), AIMessage(content="结束"), AIMessage(content="你好"))

    async def run():
        agent = graph.build_graph(InMemorySaver())
        await agent.ainvoke(_input(), _CONFIG)
        await agent.ainvoke(dict(_input(), budget_exhausted=True), {"configurable": {"thread_id": "other"}})

    asyncio.run(run())
    assert "deck_create" in model.seen[1]
    assert "deck_create" not in model.seen[2]
    assert "ask_clarification" not in model.seen[2]


@pytest.mark.integration
def test_postgres_skill_resume(scripted, tmp_path):
    from langgraph.checkpoint.postgres.aio import AsyncPostgresSaver

    from app.engine.infra import postgres_client

    thread = f"cli:{uuid4()}"
    config = {"configurable": {"thread_id": thread}}
    model = scripted(_load(), _deck(), AIMessage(content="完成"))

    async def run():
        await postgres_client.open_pools()
        try:
            saver = AsyncPostgresSaver(postgres_client.get_assistant_pool())
            await saver.setup()
            paused = await graph.build_graph(saver).ainvoke(_input(), config)
            assert paused["__interrupt__"]
            await postgres_client.close_pools()
            await postgres_client.open_pools()
            saver = AsyncPostgresSaver(postgres_client.get_assistant_pool())
            await graph.build_graph(saver).ainvoke(Command(resume={"decisions": [{"type": "approve"}]}), config)
        finally:
            try:
                await saver.adelete_thread(thread)
            finally:
                await postgres_client.close_pools()

    asyncio.run(run())
    assert "deck_create" in model.seen[-1]
    assert (tmp_path / "test/demo/deck.pptx").is_file()


def test_catalog_and_web_configuration(monkeypatch):
    select = ToolPolicy(registry.skill_bindings(), has_store=False)
    monkeypatch.setattr(policy.llm_config, "api_key", "test-only")
    monkeypatch.setattr(policy.web_search_config, "mcp_url", "https://example.invalid")
    monkeypatch.setattr(policy.milvus_config, "uri", "http://localhost:19530")
    monkeypatch.setattr(policy.embedding_config, "api_key", "")
    state = dict(_input(), kb_catalog=None)
    assert "knowledge_list" in select.denials(state)
    state["kb_catalog"] = []
    assert "knowledge_list" not in select.denials(state)
    state["kb_catalog"] = [{"kb_id": "a", "collection_name": "abc", "document_count": 1}]
    denied = select.denials(state)
    assert "knowledge_search" in denied and "knowledge_outline" not in denied
    monkeypatch.setattr(policy.embedding_config, "api_key", "test-only")
    assert "knowledge_search" not in select.denials(state)
    assert "web_search" not in denied


def test_concurrent_turns_keep_independent_tools(scripted):
    from langchain.agents.middleware.types import ModelRequest

    selection = graph.ToolSelectionMiddleware(ToolPolicy(registry.skill_bindings(), has_store=False))

    async def bind(skill):
        state = _input()
        state["messages"].append(ToolMessage(content=skill, name="load_skill", tool_call_id="a", artifact={"type": "skill", "name": skill}))
        req = ModelRequest(model=scripted(), state=state, messages=state["messages"], tools=list(registry.ASSISTANT_TOOLS))

        async def capture(request):
            await asyncio.sleep(0)
            return [t.name for t in request.tools if registry.TOOL_REGISTRY[t.name].skill_only]

        return await selection.awrap_model_call(req, capture)

    async def run():
        return await asyncio.gather(*(bind(name) for name in ["presentation", "spreadsheet", "literature-review", "course-study", "report-writing"]))

    assert asyncio.run(run()) == [["deck_create"], ["workbook_create"], ["document_create"], [], ["document_create"]]


def test_no_workspace_no_approval_or_file(scripted, tmp_path):
    write = AIMessage(content="", tool_calls=[_call("write_file", {"filename": "test.txt", "content": "test"})])
    scripted(write, AIMessage(content="没有工作区"))
    result = asyncio.run(graph.build_graph(InMemorySaver()).ainvoke(dict(_input(), workspace=""), _CONFIG))
    assert not result.get("__interrupt__")
    assert any(isinstance(m, ToolMessage) and m.status == "error" for m in result["messages"])
    assert not list(tmp_path.rglob("*.txt"))


def test_word_edit_requires_skill_and_approval_and_detects_stale_version(scripted, tmp_path):
    from app.engine.assistant.tools.exporters import Document, document_create

    doc = Document.model_validate({"title": "活动", "sections": [{"heading": "计划", "level": 1}]})
    edit = AIMessage(content="", tool_calls=[_call("artifact_edit", {
        "filename": "report.docx", "edits": [{"old_string": "计划", "new_string": "日程"}],
    }, "patch")])
    model = scripted(edit, _load("word-edit"), edit.model_copy(update={"id":"retry"}), AIMessage(content="停止"))

    async def run():
        _, raw = await document_create.coroutine(document=doc, workspace="test", task_id="demo")
        agent = graph.build_graph(InMemorySaver())
        state = _input("把计划改成日程")
        state["messages"][:0] = [
            HumanMessage(content="生成活动"),
            AIMessage(content="", tool_calls=[_call("document_create", {"document": doc.model_dump()}, "create")]),
            ToolMessage(name="document_create", content="完成", artifact=raw, tool_call_id="create"),
        ]
        paused = await agent.ainvoke(state, _CONFIG)
        assert paused["__interrupt__"][0].value["action_requests"][0]["name"] == "artifact_edit"
        assert [("artifact_edit" in tools) for tools in model.seen] == [False, False, True]
        assert "artifact_read" in model.seen[0] and "document_create" not in model.seen[-1]
        path = tmp_path / "test/demo/report.docx"
        path.write_bytes(b"external change")
        result = await agent.ainvoke(Command(resume={"decisions":[{"type":"approve"}]}), _CONFIG)
        assert path.read_bytes() == b"external change"
        errors = [m for m in result["messages"] if m.name=="artifact_edit"]
        assert errors[0].status=="error" and "不一致" in errors[1].content

    asyncio.run(run())


@pytest.mark.parametrize("decision", ["approve", "reject", "deny_execution"])
def test_python_review(scripted, tmp_path, monkeypatch, decision):
    from app.engine.assistant.sandbox import candidates, runner, runtime
    from app.engine.assistant.turn_artifacts import collect_artifacts

    monkeypatch.setattr(runtime, "enabled", lambda: True)
    monkeypatch.setattr(candidates, "_base", lambda: tmp_path)
    calls = []

    def execute(root, code, **kwargs):
        calls.append(code)
        return runner.Result(0, {"report.txt": b"42"}, "42", False, 1, {})

    monkeypatch.setattr(runner, "run_python", execute)
    action = AIMessage(content="", tool_calls=[_call("run_python", {"code": "print(42)", "outputs": ["report.txt"]}, "exec")])
    model = scripted(action, AIMessage(content="结束"), AIMessage(content="4"))

    async def run():
        agent = graph.build_graph(InMemorySaver())
        paused = await agent.ainvoke(_input("计算"), _CONFIG)
        review = paused["__interrupt__"][0].value["action_requests"][0]
        assert review["name"] == "run_python" and "print(42)" in review["description"]
        assert not calls
        first = "reject" if decision == "deny_execution" else "approve"
        result = await agent.ainvoke(Command(resume={"decisions": [{"type": first}]}), _CONFIG)
        if first == "approve":
            assert result["__interrupt__"][0].value["action_requests"][0]["name"] == "publish_python"
            assert not collect_artifacts(result["messages"]) and not list(tmp_path.rglob("report.txt"))
            result = await agent.ainvoke(Command(resume={"decisions": [{"type": decision}]}), _CONFIG)
        assert len(calls) == int(first == "approve")
        assert not list(tmp_path.glob("job-*"))
        assert bool(collect_artifacts(result["messages"])) == (decision == "approve")
        assert (tmp_path / "test/demo/artifacts/report.txt").exists() == (decision == "approve")
        await agent.ainvoke(_input("2+2"), _CONFIG)

    asyncio.run(run())
    assert completion.check_completion.await_count == int(decision == "approve")
    assert ["run_python" in tools for tools in model.seen] == [True, decision == "approve", True]


def test_python_unavailable_cannot_execute(scripted, monkeypatch):
    from app.engine.assistant.sandbox import runner, runtime

    monkeypatch.setattr(runtime, "enabled", lambda: False)
    monkeypatch.setattr(runner, "run_python", lambda *a, **kw: pytest.fail("沙箱关闭时不应执行"))
    action = AIMessage(content="", tool_calls=[_call("run_python", {"code": "print(42)"})])
    model = scripted(action, AIMessage(content="不可用"))

    async def run():
        agent = graph.build_graph(InMemorySaver())
        result = await agent.ainvoke(_input("计算"), _CONFIG)
        assert not result.get("__interrupt__")
        assert any(m.type == "tool" and m.name == "run_python" and m.status == "error" for m in result["messages"])

    asyncio.run(run())
    assert all("run_python" not in tools for tools in model.seen)


@pytest.mark.parametrize("publish", ["approve", "reject"])
def test_python_shared_event_stream(scripted, tmp_path, monkeypatch, publish):
    from app.engine.assistant.events import stream_assistant
    from app.engine.assistant.sandbox import candidates, runner, runtime

    monkeypatch.setattr(runtime, "enabled", lambda: True)
    monkeypatch.setattr(candidates, "_base", lambda: tmp_path)
    files_out = {"a.txt": b"a", "b.txt": b"b"}
    monkeypatch.setattr(runner, "run_python", lambda *a, **kw: runner.Result(0, files_out, "x" * 2000 + "合计 42", False, 1, {}))
    action = AIMessage(content="", tool_calls=[_call("run_python", {"code": "print(42)", "outputs": list(files_out)}, "exec")])
    scripted(action, AIMessage(content="结束"))

    async def run():
        agent = graph.build_graph(InMemorySaver())

        async def events(data):
            return [event async for event in stream_assistant(agent, data, _CONFIG, "test-skill")]

        result = await events(_input())
        for name, decision, expected in [
            ("run_python", "approve", "pending"),
            ("publish_python", publish, "success" if publish == "approve" else "rejected"),
        ]:
            assert result[-1]["type"] == "ask_confirm"
            assert result[-1]["actions"][0]["name"] == name
            assert not any(event["type"] == "artifact" for event in result)
            result = await events(Command(resume={"decisions": [{"type": decision}]}))
            tools = [e for e in result if e["type"] == "tool"]
            assert [e["outcome"] for e in tools] == [expected]
            if name == "run_python":
                pending_id = tools[0]["id"]
            else:
                assert pending_id and pending_id == tools[0]["id"]
        if publish == "approve":
            tool = completion.check_completion.await_args.args[1][-1]
            assert "合计 42" in tool.text
            evidence = tool.artifact["verification"]
            assert evidence["truncated"] and evidence["python_output"].endswith("合计 42")
        paths = ["artifacts/a.txt", "artifacts/b.txt"] if publish == "approve" else []
        assert [event["path"] for event in result if event["type"] == "artifact"] == paths
        assert result[-1]["type"] == "done"
        assert [ref["rel_path"] for ref in result[-1]["artifacts"]] == paths

    asyncio.run(run())


def test_python_failure_can_be_corrected_only_with_new_approval(scripted, tmp_path, monkeypatch):
    from app.engine.assistant.sandbox import candidates, runner, runtime

    monkeypatch.setattr(runtime, "enabled", lambda: True)
    monkeypatch.setattr(candidates, "_base", lambda: tmp_path)
    calls = []

    def execute(root, code, **kwargs):
        calls.append(code)
        return runner.Result(1, {}, "NameError", False, 1, {}) if len(calls) == 1 else runner.Result(0, {}, "42", False, 1, {})

    monkeypatch.setattr(runner, "run_python", execute)
    actions = [AIMessage(content="", tool_calls=[_call("run_python", {"code": code}, code)]) for code in ("print(x)", "print(42)")]
    scripted(*actions, AIMessage(content="42"))

    async def run():
        agent = graph.build_graph(InMemorySaver())
        approve = Command(resume={"decisions": [{"type": "approve"}]})
        await agent.ainvoke(_input(), _CONFIG)
        result = await agent.ainvoke(approve, _CONFIG)
        assert calls == ["print(x)"]
        assert "print(42)" in result["__interrupt__"][0].value["action_requests"][0]["description"]
        result = await agent.ainvoke(approve, _CONFIG)
        replies = [m for m in result["messages"] if m.type == "tool"]
        assert [m.status for m in replies] == ["error", "success"]
        assert "NameError" in replies[0].text and replies[1].artifact["type"] == "calculation"
        assert calls == ["print(x)", "print(42)"]

    asyncio.run(run())


def test_append_exception_after_write_does_not_duplicate(scripted, tmp_path, monkeypatch):
    path = tmp_path / "test/demo/scratch/note.txt"
    path.parent.mkdir(parents=True)
    path.write_text("a")

    def fail(*args):
        raise OSError("receipt failed")

    monkeypatch.setattr(files, "receipt", fail)
    scripted(AIMessage(content="", tool_calls=[_call("append_file", {"filename": "scratch/note.txt", "content": "b"})]), AIMessage(content="请核对"))
    result = asyncio.run(graph.build_graph(InMemorySaver()).ainvoke(_input(), _CONFIG))
    assert path.read_text() == "ab"
    reply = next(m for m in result["messages"] if m.type == "tool")
    assert reply.status == "error" and "结果未确认" in reply.text
    assert tool_outcome(reply) == "unknown"


@pytest.mark.parametrize("conflict", [1, 2])
def test_publish_conflict_reports_only_actual_files(scripted, tmp_path, monkeypatch, conflict):
    from app.engine.assistant.sandbox import candidates, runner, runtime
    from app.engine.assistant.turn_artifacts import collect_artifacts

    monkeypatch.setattr(runtime, "enabled", lambda: True)
    monkeypatch.setattr(candidates, "_base", lambda: tmp_path)
    outputs = {"a.txt": b"a", "b.txt": b"b"}
    monkeypatch.setattr(runner, "run_python", lambda *a, **kw: runner.Result(0, outputs, "", False, 1, {}))
    scripted(AIMessage(content="", tool_calls=[_call("run_python", {"code": "pass", "outputs": list(outputs)})]), AIMessage(content="完成"))

    async def run():
        agent = graph.build_graph(InMemorySaver())
        approve = Command(resume={"decisions": [{"type": "approve"}]})
        await agent.ainvoke(_input(), _CONFIG)
        await agent.ainvoke(approve, _CONFIG)
        dest = tmp_path / "test/demo/artifacts"
        dest.mkdir(parents=True)
        for name in list(outputs)[:conflict]:
            (dest / name).write_bytes(b"external")
        result = await agent.ainvoke(approve, _CONFIG)
        reply = next(m for m in result["messages"] if m.type == "tool")
        assert reply.status == ("error" if conflict == 2 else "success")
        assert bool(reply.artifact.get("partial")) == (conflict == 1)
        assert [ref["rel_path"] for ref in collect_artifacts([reply])] == ([] if conflict == 2 else ["artifacts/b.txt"])
        assert (dest / "a.txt").read_bytes() == b"external"

    asyncio.run(run())


def test_completion_corrects_once_across_approval_and_resets_next_turn(scripted):
    from app.engine.assistant.events import stream_assistant
    from app.engine.trace import end_request, start_request

    check = completion.check_completion
    check.side_effect = [
        completion.StopDecision(allow=False, reason="只加载了技能，尚未创建演示文稿"),
        completion.StopDecision(allow=True, reason=""),
    ]
    model = scripted(_load(), AIMessage("虚假交付"), _deck(), AIMessage("已交付"), _load(), AIMessage("技能已加载"), AIMessage("4"))

    async def run():
        agent = graph.build_graph(InMemorySaver())
        paused = await agent.ainvoke(_input(), _CONFIG)
        assert paused["__interrupt__"]
        assert check.await_count == 1
        assert "尚未创建" in model.history[2][-1].text
        assert not any(m.text == "虚假交付" for m in model.history[2])
        resume = Command(resume={"decisions": [{"type": "approve"}]})
        metrics = start_request("test-skill", "制作演示文稿")
        try:
            events = [event async for event in stream_assistant(agent, resume, _CONFIG, "test-skill")]
            assert events[-1]["answer_content"] == metrics.answer_content == "已交付"
        finally:
            end_request()
        assert check.await_count == 1
        assert not any("尚未创建" in m.text for m in model.history[3])
        state = await agent.ainvoke(_input("加载技能"), _CONFIG)
        assert check.await_count == 2
        assert [t.name for t in check.await_args.args[1]] == ["load_skill"]
        assert all("虚假交付" not in m.text and "尚未创建" not in m.text for m in state["messages"])
        await agent.ainvoke(_input("二加二"), _CONFIG)
        assert check.await_count == 2

    asyncio.run(run())


def test_completion_replaces_streamed_candidate(scripted):
    from app.engine.assistant.events import stream_assistant

    completion.check_completion.return_value = completion.StopDecision(allow=False, reason="文件并未创建")
    scripted(_load(), AIMessage("已创建"), AIMessage("未创建"))

    async def run():
        agent = graph.build_graph(InMemorySaver())
        events = [event async for event in stream_assistant(agent, _input(), _CONFIG, "test-skill")]
        assert [event["type"] for event in events].count("answer_reset") == 1
        assert events[-1]["answer_content"] == "未创建"
        completion.check_completion.assert_awaited_once()

    asyncio.run(run())


def test_completion_timeout_preserves_answer(scripted):
    completion.check_completion.side_effect = TimeoutError
    scripted(_load(), AIMessage("原回答"))
    result = asyncio.run(graph.build_graph(InMemorySaver()).ainvoke(_input(), _CONFIG))
    assert result["messages"][-1].text == "原回答"
    completion.check_completion.assert_awaited_once()


def _file(name, path, content, call_id):
    return _call(name, {"filename": path, "content": content}, call_id)


def _decision(kind="approve"):
    return Command(resume={"decisions": [{"type": kind}]})


@pytest.mark.parametrize("kind", ["write", "clarify", "python", "publish"])
def test_new_question_cancels_pending_turn(scripted, tmp_path, monkeypatch, kind):
    from app.engine.assistant.sandbox import candidates, runner, runtime
    from app.web.services.assistant import chat

    monkeypatch.setattr(runtime, "enabled", lambda: True)
    monkeypatch.setattr(candidates, "_base", lambda: tmp_path)
    monkeypatch.setattr(runner, "run_python", lambda *a, **kw: runner.Result(0, {"a.txt": b"42"}, "42", False, 1, {}))
    calls = [_call("run_python", {"code": "print(42)", "outputs": ["a.txt"]})]
    if kind == "clarify":
        calls = [_call("ask_clarification", {"questions": [{"id": "q", "question": "格式？"}]})]
    if kind == "write":
        calls = [_file("write_file", "a.txt", "A", "one"), _file("write_file", "scratch/b.txt", "B", "two")]
    model = scripted(AIMessage("", tool_calls=calls), AIMessage("新回答"))

    async def run():
        agent = graph.build_graph(InMemorySaver())
        monkeypatch.setattr(chat, "get_graph", lambda: agent)

        async def prepare(query):
            return await chat.prepare_chat(user_id=1, session_id="cancel", kb=None, query=query)

        state, config, _ = await prepare("旧任务")
        paused = await agent.ainvoke(state, config)
        if kind == "publish":
            paused = await agent.ainvoke(_decision(), config)
            assert list(tmp_path.glob("job-*"))
        assert paused["__interrupt__"]
        state, config, _ = await prepare("新问题")
        assert not (await agent.aget_state(config)).next
        assert len(model.history) == 1
        if kind == "write":
            # 模拟取消已生效但 SSE 未开始就断开，下一次请求不能遗留未配对调用。
            state, config, _ = await prepare("重新提问")
        result = await agent.ainvoke(state, config)
        assert result["messages"][-1].text == "新回答"
        replies = [m for m in result["messages"] if isinstance(m, ToolMessage)]
        assert [m.tool_call_id for m in replies] == [c["id"] for c in calls]
        assert all(m.status == "error" and "取消" in m.text and tool_outcome(m) == "cancelled" for m in replies)
        assert not list(tmp_path.glob("job-*")) and not list(tmp_path.rglob("*.txt"))

    asyncio.run(run())


def test_rejected_target_is_blocked_only_for_this_turn(scripted, tmp_path):
    def write(path, content, i):
        return AIMessage("", tool_calls=[_file("write_file", path, content, i)])

    scripted(
        write("a.txt", "a", "1"), write("./a.txt", "changed", "2"),
        AIMessage("", tool_calls=[_file("append_file", "a.txt", "again", "3"), _file("write_file", "b.txt", "ok", "4")]),
        AIMessage("完成"), write("a.txt", "new", "5"), AIMessage("完成"),
    )

    async def run():
        agent = graph.build_graph(InMemorySaver())
        await agent.ainvoke(_input(), _CONFIG)
        paused = await agent.ainvoke(_decision("reject"), _CONFIG)
        actions = paused["__interrupt__"][0].value["action_requests"]
        assert [a["args"]["filename"] for a in actions] == ["b.txt"]
        result = await agent.ainvoke(_decision(), _CONFIG)
        assert len([m for m in result["messages"] if m.type == "tool" and m.status == "error"]) == 3
        root = tmp_path / "test/demo"
        assert not (root / "a.txt").exists() and (root / "b.txt").read_text() == "ok"
        assert (await agent.ainvoke(_input("重新写入"), _CONFIG))["__interrupt__"]
        await agent.ainvoke(_decision(), _CONFIG)
        assert (root / "a.txt").read_text() == "new"

    asyncio.run(run())


@pytest.mark.parametrize("path", ["scratch/a.txt", "artifacts/a.txt"])
def test_append_once_per_version_and_batch(scripted, tmp_path, path):
    target = tmp_path / "test/demo" / path
    target.parent.mkdir(parents=True)
    target.write_text("A")

    def append(*ids, text="B"):
        return AIMessage("", tool_calls=[_file("append_file", path, text, i) for i in ids])

    scripted(append("1", "2"), append("3"), append("4", text="C"), append("5"), AIMessage("完成"))

    async def run():
        agent = graph.build_graph(InMemorySaver())
        result = await agent.ainvoke(_input(), _CONFIG)
        approvals = []
        while result.get("__interrupt__"):
            actions = result["__interrupt__"][0].value["action_requests"]
            approvals.extend(a["args"]["content"] for a in actions)
            result = await agent.ainvoke(_decision(), _CONFIG)
        assert approvals == ([] if path.startswith("scratch/") else ["B", "C", "B"])
        assert target.read_text() == "ABCB"
        replies = {m.tool_call_id: m for m in result["messages"] if m.type == "tool"}
        assert {i for i, msg in replies.items() if msg.status == "error"} == {"2", "3"}
        assert all("重复" in replies[i].text for i in ["2", "3"])

    asyncio.run(run())


@pytest.mark.parametrize(("name", "args", "filename"), [
    ("deck_create", {}, "deck.pptx"),
    ("document_create", {"output_name": "artifacts/report"}, "artifacts/report.docx"),
    ("workbook_create", {}, "workbook.xlsx"),
    ("template_fill", {"attachment_id": "a", "output_name": "x.md"}, "x.docx"),
    ("template_fill", {"attachment_id": "a"}, "filled_notes.docx"),
    ("artifact_export", {"source": "scratch/a.md", "format": "PDF"}, "a_export.pdf"),
])
def test_rejection_follows_actual_output_path(name, args, filename):
    state = _input()
    state["attachments"] = [{"attachment_id": "a", "source_path": "notes.docx"}]
    state["messages"].extend([
        AIMessage("", tool_calls=[_call(name, args)]),
        ToolMessage(f"User rejected the tool call for `{name}` with id one.", name=name, tool_call_id="one", status="error"),
    ])
    calls = [_file("write_file", filename, "x", "two"), _call("read_file", {"filename": filename})]
    assert set(_batch_denials(state, calls, {})) == {"two"}


def test_failed_append_can_retry_after_creation_and_on_next_turn(scripted, tmp_path):
    def action(name):
        return AIMessage("", tool_calls=[_file(name, "scratch/retry.txt", "B", "same-id")])

    scripted(action("append_file"), action("write_file"), action("append_file"), AIMessage("完成"), action("append_file"), AIMessage("完成"))

    async def run():
        agent = graph.build_graph(InMemorySaver())
        result = await agent.ainvoke(_input(), _CONFIG)
        assert [m.status for m in result["messages"] if m.type == "tool"] == ["error", "success", "success"]
        await agent.ainvoke(_input("再次追加"), _CONFIG)
        assert (tmp_path / "test/demo/scratch/retry.txt").read_text() == "BBB"

    asyncio.run(run())


def test_duplicate_stays_blocked_while_other_approval_is_pending(scripted, tmp_path):
    target = tmp_path / "test/demo/a.txt"
    target.parent.mkdir(parents=True)
    target.write_text("A")
    scripted(
        AIMessage("", tool_calls=[_file("append_file", "a.txt", "B", "1")]),
        AIMessage("", tool_calls=[_file("append_file", "a.txt", "B", "2"), _file("write_file", "b.txt", "C", "3")]),
        AIMessage("完成"),
    )

    async def run():
        saver = InMemorySaver()
        agent = graph.build_graph(saver)
        await agent.ainvoke(_input(), _CONFIG)
        paused = await agent.ainvoke(_decision(), _CONFIG)
        assert [a["args"]["filename"] for a in paused["__interrupt__"][0].value["action_requests"]] == ["b.txt"]
        target.write_text("external")
        result = await graph.build_graph(saver).ainvoke(_decision(), _CONFIG)
        assert not result.get("__interrupt__")
        assert target.read_text() == "external" and target.with_name("b.txt").read_text() == "C"

    asyncio.run(run())


def test_cancel_keeps_completed_parallel_receipt(scripted, monkeypatch, tmp_path):
    from app.web.services.assistant import chat

    scripted(AIMessage("", tool_calls=[
        _file("write_file", "scratch/done.txt", "ok", "done"),
        _call("ask_clarification", {"questions": [{"id": "q", "question": "格式？"}]}, "pending"),
    ]), AIMessage("新回答"))

    async def run():
        agent = graph.build_graph(InMemorySaver())
        monkeypatch.setattr(chat, "get_graph", lambda: agent)
        args = dict(user_id=1, session_id="parallel", kb=None)
        state, config, _ = await chat.prepare_chat(query="上一轮", **args)
        assert (await agent.ainvoke(state, config))["__interrupt__"]
        state, config, _ = await chat.prepare_chat(query="新问题", **args)
        result = await agent.ainvoke(state, config)
        replies = [m for m in result["messages"] if m.type == "tool"]
        assert [(m.tool_call_id, m.status) for m in replies] == [("done", "success"), ("pending", "error")]
        assert (tmp_path / "u1/parallel/scratch/done.txt").read_text() == "ok"

    asyncio.run(run())


@pytest.mark.parametrize("kind", ["empty", "error", "rejected"])
def test_receipt_outcomes_in_stream_history_and_completion(scripted, kind):
    from app.engine.assistant.events import stream_assistant
    from app.engine.trace import end_request, start_request
    from app.web.services.assistant.read_models import build_history

    call = {
        "empty": _call("list_files", {}),
        "error": _call("read_file", {"filename": "missing.md"}),
        "rejected": _file("write_file", "no.md", "no", "one"),
    }[kind]
    scripted(AIMessage("", tool_calls=[call]), AIMessage("回答"))

    async def run():
        graph_instance = graph.build_graph(InMemorySaver())
        data = _input()
        if kind == "rejected":
            assert (await graph_instance.ainvoke(data, _CONFIG))["__interrupt__"]
            data = _decision("reject")
        metrics = start_request("test-skill", "回执")
        try:
            events = [e async for e in stream_assistant(graph_instance, data, _CONFIG, "test-skill")]
            assert [e["outcome"] for e in events if e["type"] == "tool"] == [kind]
            snapshot = await graph_instance.aget_state(_CONFIG)
            assert build_history(snapshot.values["messages"])[-1]["steps"][-1]["outcome"] == kind
            steps = [s for s in metrics.steps if s.kind == "tool"]
            if kind == "rejected":
                assert not steps
                completion.check_completion.assert_not_awaited()
            else:
                assert [s.meta["outcome"] for s in steps] == [kind]
                assert tool_outcome(completion.check_completion.await_args.args[1][0]) == kind
        finally:
            end_request()

    asyncio.run(run())


def test_correct_answer_from_workbook_without_rewriting(scripted, tmp_path):
    sheet = {"name": "数据", "columns": [{"header": "件数"}], "rows": [[12], [30]], "footer_rows": [[42]]}
    create = AIMessage("", tool_calls=[_call("workbook_create", {"workbook": {"sheets": [sheet]}}, "create")])
    scripted(_load("spreadsheet"), create, AIMessage("合计 24 件"), AIMessage("合计 42 件"))
    completion.check_completion.return_value = completion.StopDecision(allow=False, reason="数据!A4 为 42，只更正回答")

    async def run():
        agent = graph.build_graph(InMemorySaver())
        paused = await agent.ainvoke(_input("生成表格并报告总数"), _CONFIG)
        assert paused["__interrupt__"]
        result = await agent.ainvoke(Command(resume={"decisions": [{"type": "approve"}]}), _CONFIG)
        assert result["messages"][-1].text == "合计 42 件"
        assert len(list(tmp_path.rglob("*.xlsx"))) == 1
        completion.check_completion.assert_awaited_once()
        _, tools, answer = completion.check_completion.await_args.args
        assert answer == "合计 24 件"
        assert "数据!A4 件数 [@] 42" in tools[-1].artifact["verification"]["summary"]

    asyncio.run(run())


@pytest.mark.parametrize("parallel", [False, True])
def test_real_loop_guard_resets_only_on_new_question(scripted, parallel):
    calls = [_call("list_files", {}, str(i)) for i in range(5)]
    batches = [calls] if parallel else [[call] for call in calls]
    scripted(*(AIMessage("", tool_calls=batch) for batch in batches), AIMessage("结束"), AIMessage("", tool_calls=calls[:1]), AIMessage("新轮次"))

    async def run():
        agent = graph.build_graph(InMemorySaver())
        first = await agent.ainvoke(_input(), _CONFIG)
        replies = [m for m in first["messages"] if m.type == "tool"]
        assert [m.status for m in replies] == ["success"] * 3 + ["error"] * 2
        assert all("重复 3 次" in m.text for m in replies[3:])
        second = await agent.ainvoke(_input("重查"), _CONFIG)
        assert second["messages"][-2].status == "success"

    asyncio.run(run())


def test_loop_guard_blocks_before_fourth_approval(scripted):
    scripted(*(AIMessage("", tool_calls=[_file("write_file", "a.txt", "A", str(i))]) for i in range(4)), AIMessage("完成"))

    async def run():
        agent = graph.build_graph(InMemorySaver())
        result = await agent.ainvoke(_input(), _CONFIG)
        for _ in range(3):
            assert result["__interrupt__"]
            result = await agent.ainvoke(_decision(), _CONFIG)
        assert not result.get("__interrupt__")
        assert "重复 3 次" in result["messages"][-2].text

    asyncio.run(run())


@pytest.mark.parametrize("clarify", [False, True])
def test_stale_interrupt_cannot_resume_or_cancel_new_task(scripted, tmp_path, monkeypatch, clarify):
    from fastapi import HTTPException

    from app.web.services.assistant import chat

    def action(name):
        call = _call("ask_clarification", {"questions": [{"id": "q", "question": name}]}) if clarify else _file("write_file", name, "A", name)
        return AIMessage("", tool_calls=[call])

    scripted(action("a.txt"), action("b.txt"), AIMessage("完成"))

    async def run():
        agent = graph.build_graph(InMemorySaver())
        monkeypatch.setattr(chat, "get_graph", lambda: agent)
        args = dict(user_id=1, session_id="s", kb=None)

        async def submit(query, **kwargs):
            data, config, session = await chat.prepare_chat(**args, query=query, **kwargs)
            events = [event async for event in chat.stream_assistant(data, config, session)]
            return events[-1]

        old = await submit("旧任务")
        current = await submit("新任务")
        assert old["interrupt_id"] != current["interrupt_id"]
        reply = {"clarify_answers": [{"id": "q", "answer": "ok"}]} if clarify else {"decision": "approve"}
        with pytest.raises(HTTPException) as error:
            await submit("", interrupt_id=old["interrupt_id"], **reply)
        assert error.value.status_code == 409 and not list(tmp_path.rglob("*.txt"))
        done = await submit("", interrupt_id=current["interrupt_id"], **reply)
        assert done["type"] == "done"
        if not clarify:
            assert (tmp_path / "u1/s/b.txt").read_text() == "A"
        with pytest.raises(HTTPException):
            await submit("", interrupt_id=current["interrupt_id"], **reply)

    asyncio.run(run())


def test_partial_review_rejects_same_target_without_blocking_other_files(scripted, tmp_path):
    scripted(AIMessage("", tool_calls=[
        _file("write_file", "a.txt", "A", "1"),
        _file("write_file", "./a.txt", "B", "2"),
        _file("write_file", "b.txt", "C", "3"),
    ]), AIMessage("完成"))

    async def run():
        agent = graph.build_graph(InMemorySaver())
        paused = await agent.ainvoke(_input(), _CONFIG)
        intr = paused["__interrupt__"][0]
        decisions = [{"type": choice} for choice in ("reject", "approve", "approve")]
        result = await agent.ainvoke(Command(resume={intr.id: {"decisions": decisions}}), _CONFIG)
        assert not result.get("__interrupt__")
        root = tmp_path / "test/demo"
        assert not (root / "a.txt").exists() and (root / "b.txt").read_text() == "C"

    asyncio.run(run())


def test_append_rechecks_version_after_approval(scripted, tmp_path):
    path = tmp_path / "test/demo/a.txt"
    path.parent.mkdir(parents=True)
    path.write_text("A")

    def append(i):
        return AIMessage("", tool_calls=[_file("append_file", "a.txt", "B", i)])

    scripted(append("1"), AIMessage("", tool_calls=[_file("write_file", "pause.txt", "pause", "2")]), append("3"), AIMessage("完成"))

    async def run():
        agent = graph.build_graph(InMemorySaver())
        await agent.ainvoke(_input(), _CONFIG)
        await agent.ainvoke(_decision(), _CONFIG)
        assert path.read_text() == "AB"
        path.write_text("external")
        paused = await agent.ainvoke(_decision(), _CONFIG)
        assert paused["__interrupt__"][0].value["action_requests"][0]["name"] == "append_file"
        path.write_text("AB")
        result = await agent.ainvoke(_decision(), _CONFIG)
        assert path.read_text() == "AB"
        assert "未重复写入" in result["messages"][-2].text

    asyncio.run(run())
