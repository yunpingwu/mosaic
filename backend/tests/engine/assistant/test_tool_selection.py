"""用真实 create_agent 循环验证注册、按轮选取、审批和执行，模型只负责输出预定调用。"""

import asyncio
from unittest.mock import AsyncMock

import pytest
from langchain_core.messages import AIMessage, HumanMessage, ToolMessage
from langgraph.checkpoint.memory import InMemorySaver
from langgraph.types import Command

from app.engine.assistant import graph
from app.engine.assistant.middleware import completion
from app.engine.assistant.middleware.tool_selection import _batch_denials
from app.engine.assistant.tools import policy, registry
from app.engine.assistant.tools.implementations import files
from app.engine.assistant.tools.policy import ToolPolicy
from app.engine.core.tool_outcome import tool_outcome

_CONFIG = {"configurable": {"thread_id": "test-skill"}}


def _input(text="制作演示文稿"):
    return dict(user_id="test", workspace="test", task_id="demo", requirement=text, messages=[HumanMessage(content=text)])


def _call(name, args, call_id="one"):
    return {"name": name, "args": args, "id": call_id}


def _load(name="presentation"):
    return AIMessage(content="", tool_calls=[_call("load_skill", {"name": name})])


def _outline():
    return AIMessage(content="", tool_calls=[_call("write_file", {"filename": "artifacts/outline.md", "content": "# 提纲"}, "two")])


@pytest.fixture(autouse=True)
def allow_completion(monkeypatch):
    decision = completion.StopDecision(allow=True, reason="")
    monkeypatch.setattr(completion, "check_completion", AsyncMock(return_value=decision))


def test_skill_instructions_do_not_register_format_tools(scripted):
    model = scripted(_load(), AIMessage("完成"))
    asyncio.run(graph.build_graph(InMemorySaver()).ainvoke(_input(), _CONFIG))
    removed = {
        "template_inspect",
        "artifact_read",
        "deck_create",
        "workbook_create",
        "document_create",
        "template_fill",
        "artifact_edit",
        "artifact_export",
        "image_import",
    }
    assert removed.isdisjoint(registry.TOOL_REGISTRY)
    assert "python-pptx" in model.history[1][-1].text


def test_skill_scope_and_policy(monkeypatch):
    select = ToolPolicy(has_store=True)
    monkeypatch.setattr(policy.memory_config, "enabled", True)
    monkeypatch.setattr(policy.deepseek_config, "api_key", "")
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
    } <= denied.keys()
    assert not {"load_skill", "web_fetch", "ask_clarification", "list_files"} & denied.keys()
    state.update(memory_enabled=True, kb_catalog=[{"kb_id": "a", "document_count": 0}])
    state["attachments"] = [{"attachment_id": "a", "status": "parsing"}]
    assert "attachment_list" not in select.denials(state)
    assert {"knowledge_search", "attachment_read"} <= select.denials(state).keys()
    state["attachments"][0].update(status="ready", ir_path="a.json", source_path="a.docx")
    assert not {"save_memory", "knowledge_list", "attachment_read"} & select.denials(state).keys()
    assert "save_memory" in ToolPolicy(has_store=False).denials(state)


def test_catalog_and_web_configuration(monkeypatch):
    select = ToolPolicy(has_store=False)
    monkeypatch.setattr(policy.deepseek_config, "api_key", "test-only")
    monkeypatch.setattr(policy.web_search_config, "enabled", True)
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


def test_no_workspace_no_approval_or_file(scripted, tmp_path):
    write = AIMessage(content="", tool_calls=[_call("write_file", {"filename": "test.txt", "content": "test"})])
    scripted(write, AIMessage(content="没有工作区"))
    result = asyncio.run(graph.build_graph(InMemorySaver()).ainvoke(dict(_input(), workspace=""), _CONFIG))
    assert not result.get("__interrupt__")
    assert any(isinstance(m, ToolMessage) and m.status == "error" for m in result["messages"])
    assert not list(tmp_path.rglob("*.txt"))


@pytest.mark.parametrize("decision", ["approve", "reject", "deny_execution"])
def test_python_review(scripted, tmp_path, monkeypatch, decision):
    from app.engine.assistant.sandbox import candidates, runner, runtime
    from app.engine.assistant.turns.results import collect_artifacts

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
    from app.engine.assistant.turns.results import collect_artifacts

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
    model = scripted(_load(), AIMessage("虚假交付"), _outline(), AIMessage("已交付"), _load(), AIMessage("技能已加载"), AIMessage("4"))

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
        write("a.txt", "a", "1"),
        write("./a.txt", "changed", "2"),
        AIMessage("", tool_calls=[_file("append_file", "a.txt", "again", "3"), _file("write_file", "b.txt", "ok", "4")]),
        AIMessage("完成"),
        write("a.txt", "new", "5"),
        AIMessage("完成"),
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

    scripted(
        AIMessage(
            "",
            tool_calls=[
                _file("write_file", "scratch/done.txt", "ok", "done"),
                _call("ask_clarification", {"questions": [{"id": "q", "question": "格式？"}]}, "pending"),
            ],
        ),
        AIMessage("新回答"),
    )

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
    scripted(
        AIMessage(
            "",
            tool_calls=[
                _file("write_file", "a.txt", "A", "1"),
                _file("write_file", "./a.txt", "B", "2"),
                _file("write_file", "b.txt", "C", "3"),
            ],
        ),
        AIMessage("完成"),
    )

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


@pytest.mark.parametrize("changed", [False, True])
def test_edit_uses_version_from_before_approval(scripted, tmp_path, changed):
    path = tmp_path / "test/demo/a.txt"
    path.parent.mkdir(parents=True)
    path.write_text("A")
    scripted(
        AIMessage("", tool_calls=[_call("read_file", {"filename": "a.txt"}, "read")]),
        AIMessage("", tool_calls=[_call("edit_file", {"filename": "a.txt", "old_string": "A", "new_string": "B"}, "edit")]),
        AIMessage("完成"),
    )

    async def run():
        agent = graph.build_graph(InMemorySaver())
        paused = await agent.ainvoke(_input("将 A 改为 B"), _CONFIG)
        assert paused["__interrupt__"][0].value["action_requests"][0]["name"] == "edit_file"
        if changed:
            path.write_text("A 已外部修改")
        result = await agent.ainvoke(_decision(), _CONFIG)
        assert path.read_text() == ("A 已外部修改" if changed else "B")
        assert result["messages"][-2].status == ("error" if changed else "success")

    asyncio.run(run())


def test_last_model_call_reserved_for_answer(scripted, monkeypatch):
    monkeypatch.setattr(graph.agent_config, "model_calls", 2)
    model = scripted(AIMessage("", tool_calls=[_call("list_files", {})]), AIMessage("完成"))
    result = asyncio.run(graph.build_graph(InMemorySaver()).ainvoke(_input(), _CONFIG))
    assert result["messages"][-1].text == "完成"
    assert any("最后一次调用" in m.text for m in model.history[-1])
    completion.check_completion.assert_not_awaited()


@pytest.mark.parametrize(
    "query",
    [
        "查官网公告和网址",
        "请联网搜索公开的政策",
        "查甲库并核对官网",
        "不要联网查官网",
        "解释“联网搜索”的含义",
    ],
)
def test_user_wording_does_not_filter_sources(monkeypatch, query):
    monkeypatch.setattr(policy.web_search_config, "enabled", True)
    monkeypatch.setattr(policy.deepseek_config, "api_key", "fixture")
    monkeypatch.setattr(policy.embedding_config, "api_key", "mock")
    monkeypatch.setattr(policy.milvus_config, "uri", "mock")
    state = dict(_input(query), kb_catalog=[dict(kb_id="a", name="甲库", collection_name="c", document_count=1)])
    denied = ToolPolicy(has_store=False).denials(state)
    assert not {"knowledge_search", "knowledge_list", "web_search", "web_fetch"}.intersection(denied)


def test_long_run_reaches_answer_past_previous_limit(scripted, tmp_path, monkeypatch):
    monkeypatch.setattr(graph.agent_config, "model_calls", 80)
    path = tmp_path / "test/demo/notes.txt"
    path.parent.mkdir(parents=True)
    path.write_text("记录\n" * 41)
    calls = [AIMessage("", tool_calls=[_call("read_file", {"filename": "notes.txt", "offset": i, "limit": 1}, str(i))]) for i in range(1, 42)]
    scripted(*calls, AIMessage("共 41 行"))
    result = asyncio.run(graph.build_graph().ainvoke(_input("逐行检查")))
    assert result["messages"][-1].text == "共 41 行"
    assert sum(m.type == "tool" and m.status == "success" for m in result["messages"]) == 41


def test_web_limit_only_removes_exhausted_tool(scripted, monkeypatch):
    from app.engine.assistant.tools.implementations import web

    monkeypatch.setattr(policy.deepseek_config, "api_key", "fixture")
    monkeypatch.setattr(policy.web_search_config, "enabled", True)
    search = AsyncMock(return_value=[])
    monkeypatch.setattr(web, "_search_web", search)
    calls = [_call("web_search", {"query": f"q{i}"}, str(i)) for i in range(8)]
    model = scripted(AIMessage("", tool_calls=calls), AIMessage("结束"))
    asyncio.run(graph.build_graph().ainvoke(_input("联网查资料")))
    assert search.await_count == 8
    assert "web_search" not in model.seen[-1] and "web_fetch" in model.seen[-1]


def test_web_search_requires_deepseek_key_and_switch(monkeypatch):
    select = ToolPolicy(has_store=False)
    monkeypatch.setattr(policy.deepseek_config, "api_key", "")
    monkeypatch.setattr(policy.web_search_config, "enabled", True)
    assert "web_search" in select.denials(_input())
    monkeypatch.setattr(policy.deepseek_config, "api_key", "mock")
    assert "web_search" not in select.denials(_input())
    monkeypatch.setattr(policy.web_search_config, "enabled", False)
    denied = select.denials(_input())
    assert "web_search" in denied and "web_fetch" not in denied


def test_web_switch_survives_approval_and_can_reopen_next_turn(scripted, monkeypatch):
    from app.engine.assistant.tools.implementations import web

    monkeypatch.setattr(policy.deepseek_config, "api_key", "fixture")
    monkeypatch.setattr(policy.web_search_config, "enabled", True)
    monkeypatch.setattr(policy.embedding_config, "api_key", "fixture")
    monkeypatch.setattr(policy.milvus_config, "uri", "fixture")
    search, fetch = AsyncMock(), AsyncMock()
    monkeypatch.setattr(web, "_search_web", search)
    monkeypatch.setattr(web, "_fetch_html", fetch)
    model = scripted(
        _load(),
        _outline(),
        AIMessage(
            "",
            tool_calls=[
                _call("web_search", {"query": "官网"}, "search"),
                _call("web_fetch", {"url": "https://example.org"}, "fetch"),
            ],
        ),
        AIMessage("本轮无法联网核实"),
        AIMessage("已开启"),
    )

    async def run():
        agent = graph.build_graph(InMemorySaver())
        state = dict(
            _input("制作演示文稿并查官网"), web_search_enabled=False, kb_catalog=[dict(kb_id="a", name="甲库", collection_name="c", document_count=1)]
        )
        paused = await agent.ainvoke(state, _CONFIG)
        assert paused["__interrupt__"]
        result = await agent.ainvoke(_decision(), _CONFIG)
        errors = [m for m in result["messages"] if isinstance(m, ToolMessage) and m.status == "error"]
        assert {m.name for m in errors} == {"web_search", "web_fetch"}
        await agent.ainvoke(dict(_input("联网查询"), web_search_enabled=True), _CONFIG)

    asyncio.run(run())
    search.assert_not_awaited()
    fetch.assert_not_awaited()
    for names in model.seen[:-1]:
        assert "knowledge_search" in names
        assert not {"web_search", "web_fetch"}.intersection(names)
    assert {"web_search", "web_fetch"}.issubset(model.seen[-1])


def test_legacy_exhausted_checkpoint_allows_clarification_and_completion(scripted, monkeypatch):
    class LegacyState(graph.AssistantState):
        budget_exhausted: bool
        session_cost: float

    model = scripted(AIMessage("旧回答"), _load(), AIMessage("已加载"))

    async def run():
        saver = InMemorySaver()
        with monkeypatch.context() as patch:
            patch.setattr(graph, "AssistantState", LegacyState)
            old = graph.build_graph(saver)
            await old.ainvoke(dict(_input("旧问题"), budget_exhausted=True, session_cost=1e7), _CONFIG)
            assert (await old.aget_state(_CONFIG)).values["budget_exhausted"]
        agent = graph.build_graph(saver)
        state = await agent.ainvoke(_input("加载技能"), _CONFIG)
        assert any(m.text == "旧回答" for m in state["messages"])
        assert "ask_clarification" in model.seen[1]
        completion.check_completion.assert_awaited_once()

    asyncio.run(run())


@pytest.mark.parametrize("original,new", [(None, "外部创建"), ("旧版", "外部修改"), ("旧版", None)])
def test_write_requires_new_approval_when_target_changes(scripted, tmp_path, original, new):
    path = tmp_path / "test/demo/report.txt"
    path.parent.mkdir(parents=True)
    if original:
        path.write_text(original)

    def write(key):
        return AIMessage("", tool_calls=[_file("write_file", "report.txt", "批准内容", key)])

    scripted(write("first"), write("second"), AIMessage("完成"))

    async def run():
        agent = graph.build_graph(InMemorySaver())
        paused = await agent.ainvoke(_input(), _CONFIG)
        description = paused["__interrupt__"][0].value["action_requests"][0]["description"]
        assert ("新建文件" if not original else "已有文件") in description
        if new is None:
            path.unlink()
        else:
            path.write_text(new)
        paused = await agent.ainvoke(_decision(), _CONFIG)
        assert (path.read_text() if path.exists() else None) == new
        assert "审批期间" in paused["messages"][-2].text
        assert paused["__interrupt__"]
        await agent.ainvoke(_decision(), _CONFIG)
        assert path.read_text() == "批准内容"

    asyncio.run(run())


def test_script_waits_for_dependent_write_in_same_batch():
    calls = [
        _file("write_file", "a.md", "新内容", "w"),
        _call("run_python", {"inputs": ["a.md"]}, "dependent"),
        _call("run_python", {"inputs": ["other.md"]}, "independent"),
    ]
    assert set(_batch_denials(_input(), calls, {})) == {"dependent"}


def test_large_file_result_stream_and_history_match(scripted, tmp_path):
    from app.engine.assistant.events import stream_assistant
    from app.web.services.assistant.read_models import _result_page, build_history

    source = tmp_path / "test/demo/a.txt"
    source.parent.mkdir(parents=True)
    source.write_text("原文" * 20000)
    scripted(AIMessage("", tool_calls=[_call("read_file", {"filename": "a.txt"})]), AIMessage("完成"))

    async def run():
        agent = graph.build_graph(InMemorySaver())
        events = [event async for event in stream_assistant(agent, _input("读文件"), _CONFIG, "demo")]
        tool = next(event for event in events if event["type"] == "tool")
        messages = (await agent.aget_state(_CONFIG)).values["messages"]
        step = build_history(messages)[-1]["steps"][-1]
        assert tool["result_id"] == step["result_id"]
        assert tool["content"] == step["content"] and len(step["content"]) <= 2001
        assert "外部资料·" not in tool["content"]
        page = _result_page(messages, source.parent, tool["result_id"], 10000, 8000)
        assert len(page["content"]) == 8000 and page["next_offset"] == 18000
        assert "原文" in page["content"]
        stored = next(m for m in messages if m.type == "tool")
        assert stored.artifact["offloaded"] and "content" not in stored.artifact
        assert "外部资料·" in stored.content

    asyncio.run(run())
