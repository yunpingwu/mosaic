"""用真实 create_agent 循环验证注册、按轮选取、审批和执行，模型只负责输出预定调用。"""

import asyncio
from uuid import uuid4

import pytest
from langchain_core.language_models.fake_chat_models import GenericFakeChatModel
from langchain_core.messages import AIMessage, HumanMessage, ToolMessage
from langgraph.checkpoint.memory import InMemorySaver
from langgraph.types import Command

from app.engine.assistant import graph, skills
from app.engine.assistant.middleware import compaction
from app.engine.assistant.tools import files, policy, registry
from app.engine.assistant.tools.policy import ToolPolicy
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
    monkeypatch.setattr(policy.embedding_config, "model_path", "")
    state = dict(_input(), kb_catalog=None)
    assert "knowledge_list" in select.denials(state)
    state["kb_catalog"] = []
    assert "knowledge_list" not in select.denials(state)
    state["kb_catalog"] = [{"kb_id": "a", "collection_name": "abc", "document_count": 1}]
    denied = select.denials(state)
    assert "knowledge_search" in denied and "knowledge_outline" not in denied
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


def test_python_shared_event_stream(scripted, tmp_path, monkeypatch):
    from app.engine.assistant.events import stream_assistant
    from app.engine.assistant.sandbox import candidates, runner, runtime

    monkeypatch.setattr(runtime, "enabled", lambda: True)
    monkeypatch.setattr(candidates, "_base", lambda: tmp_path)
    files_out = {"a.txt": b"a", "b.txt": b"b"}
    monkeypatch.setattr(runner, "run_python", lambda *a, **kw: runner.Result(0, files_out, "", False, 1, {}))
    action = AIMessage(content="", tool_calls=[_call("run_python", {"code": "print(42)", "outputs": list(files_out)}, "exec")])
    scripted(action, AIMessage(content="结束"))

    async def run():
        agent = graph.build_graph(InMemorySaver())

        async def events(data):
            return [event async for event in stream_assistant(agent, data, _CONFIG, "test-skill")]

        result = await events(_input())
        for name in ["run_python", "publish_python"]:
            assert result[-1]["type"] == "ask_confirm"
            assert result[-1]["actions"][0]["name"] == name
            assert not any(event["type"] == "artifact" for event in result)
            result = await events(Command(resume={"decisions": [{"type": "approve"}]}))
        paths = ["artifacts/a.txt", "artifacts/b.txt"]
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
