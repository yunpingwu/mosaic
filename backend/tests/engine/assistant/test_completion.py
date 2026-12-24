import asyncio
import json
from unittest.mock import AsyncMock, Mock

from langchain_core.messages import AIMessage, ToolMessage

from app.engine.assistant.context.completion_receipts import build_completion_receipts
from app.engine.assistant.middleware import completion
from app.engine.assistant.middleware.budget import SessionBudgetMiddleware
from app.engine.config import budget_config
from app.engine.trace import end_request, start_request


def test_completion_uses_bounded_receipts_and_structured_client(monkeypatch):
    checker = AsyncMock()
    checker.ainvoke.return_value = completion.StopDecision(allow=False, reason="未全部发布")
    monkeypatch.setattr(completion, "get_llm_client", Mock())
    monkeypatch.setattr(completion, "bind_structured_output", lambda client, schema: checker)
    tool = ToolMessage(
        name="run_python",
        content="输出" * 500,
        tool_call_id="py",
        artifact={"type": "artifacts", "partial": True, "items": [{"type": "artifact", "rel_path": "artifacts/a.txt"}]},
    )
    decision = asyncio.run(completion.check_completion("生成两个文件", [tool], "完成"))
    assert not decision.allow
    call = checker.ainvoke.await_args
    data = json.loads(call.args[0][-1].text)
    assert data["receipts"] == [
        {"tool": "run_python", "status": "success", "outcome": "partial", "files": ["artifacts/a.txt"], "result": "输出" * 250, "truncated": True}
    ]
    assert "trace_role:completion" in call.kwargs["config"]["tags"]


def test_check_cost_is_folded_and_cannot_trigger_correction_over_budget(monkeypatch):
    monkeypatch.setattr(budget_config, "limit", 10)
    check = AsyncMock(return_value=completion.StopDecision(allow=False, reason="缺少文件"))
    monkeypatch.setattr(completion, "check_completion", check)
    middleware = completion.TaskCompletionMiddleware(SessionBudgetMiddleware(cost_fn=lambda: 11))
    state = {"messages": [ToolMessage("成功", tool_call_id="one"), AIMessage("完成", id="a")], "requirement": "生成文件"}
    metrics = start_request("test", "生成文件")
    try:
        updates = asyncio.run(middleware.aafter_model(state, None))
        assert updates["session_cost"] == 11 and "jump_to" not in updates
        assert metrics.context["completion"] == "budget"
        assert middleware.budget.fold_cost({**state, **updates}) is None
        assert asyncio.run(middleware.aafter_model({**state, **updates}, None)) is None
        check.assert_awaited_once()
    finally:
        end_request()


def test_completion_prioritizes_current_evidence_over_long_history(monkeypatch):
    checker = AsyncMock()
    checker.ainvoke.return_value = completion.StopDecision(allow=True, reason="")
    monkeypatch.setattr(completion, "get_llm_client", Mock())
    monkeypatch.setattr(completion, "bind_structured_output", lambda client, schema: checker)
    artifact = {"type": "artifact", "rel_path": "a.xlsx", "sha256": "new", "path": "/private/a.xlsx"}
    evidence = {"checks": {"workbook_match": False}, "issues": ["B3 内容不符"], "summary": ["B3 合计 42"]}
    current = ToolMessage("已写入", name="workbook_create", tool_call_id="new", artifact={**artifact, "verification": evidence})
    previous = ToolMessage(
        "旧问题", name="workbook_create", tool_call_id="old",
        artifact={**artifact, "sha256": "old", "verification": {"issues": ["旧问题"]}},
    )
    history = [ToolMessage("x" * 700, name="list_files", tool_call_id=str(i)) for i in range(60)]
    asyncio.run(completion.check_completion("求总数", [previous, current, *history], "合计 24"))
    data = checker.ainvoke.await_args.args[0][-1].text
    assert len(data) <= 24000 and "/private" not in data
    assert "旧问题" not in data
    assert [r["verification"] for r in json.loads(data)["receipts"] if "verification" in r] == [evidence]
    old, new = build_completion_receipts([previous, current], 24000)
    assert "verification" not in old and "旧问题" not in old["result"]
    assert new["verification"] == evidence


def test_read_of_new_version_invalidates_earlier_evidence():
    write = ToolMessage("旧问题", tool_call_id="w", artifact={
        "type": "artifact", "rel_path": "a", "sha256": "1", "verification": {"issues": ["旧问题"]},
    })
    read = ToolMessage("最新内容", tool_call_id="r", artifact={"type": "file_read", "rel_path": "a", "sha256": "2"})
    assert "旧问题" not in str(build_completion_receipts([write, read], 24000))


def test_batch_keeps_current_file_evidence_and_drops_unscoped_log(tmp_path, monkeypatch):
    from app.engine.assistant.sandbox import candidates

    monkeypatch.setattr(candidates, "_base", lambda: tmp_path)
    pending = candidates.stage(tmp_path, "u", {"report.xlsx": b"report", "summary.txt": b"summary"})
    text, artifact = candidates.finish(tmp_path, "u", pending, True)
    first, second = artifact["items"]
    artifact["verification"] = {"python_output": "旧合计 123"}
    second["verification"]["summary"] = ["旧汇总"]
    batch = ToolMessage(text + " 旧合计 123", tool_call_id="py", name="run_python", artifact=artifact)
    read = ToolMessage("回读", tool_call_id="r", name="read_file", artifact={
        "type": "file_read", "rel_path": second["rel_path"], "sha256": second["sha256"],
    })
    original = batch.model_dump()
    current, _ = build_completion_receipts([batch, read], 24000)
    assert current["verification"] == artifact["verification"]
    assert current["files"] == [first["rel_path"], second["rel_path"]]
    assert current["file_verification"][first["rel_path"]]["checks"] == {"content_match": True}

    read.artifact["sha256"] = "new"
    changed, _ = build_completion_receipts([batch, read], 24000)
    assert changed["files"] == [first["rel_path"]]
    assert changed["superseded_files"] == [second["rel_path"]]
    assert changed["file_verification"] == {first["rel_path"]: first["verification"]}
    assert "verification" not in changed and "旧合计" not in str(changed) and "旧汇总" not in str(changed)
    assert changed["truncated"] and batch.model_dump() == original
    edit = ToolMessage("已修改", tool_call_id="edit", artifact={**first, "sha256": "changed"})
    superseded = build_completion_receipts([batch, read, edit], 24000)[0]
    assert superseded["files"] == [] and superseded["superseded_files"] == current["files"]
    assert "file_verification" not in superseded and "verification" not in superseded


def test_new_batch_supersedes_old_files_and_prioritizes_remaining_issue():
    def batch(key, paths):
        items = [{"type": "artifact", "rel_path": p, "sha256": key} for p in paths]
        return ToolMessage(key, name="run_python", tool_call_id=key, artifact={"type": "artifacts", "items": items})

    old = batch("old", ["a", "b", "c"])
    old.artifact["items"][1]["verification"] = {"issues": ["b 内容不符"], "path": "/private"}
    new = batch("new", ["a", "c"])
    result, latest = build_completion_receipts([old, new], 24000)
    assert result["files"] == ["b"] and result["superseded_files"] == ["a", "c"]
    assert result["file_verification"] == {"b": {"issues": ["b 内容不符"]}}
    assert latest["files"] == ["a", "c"]
    size = len(json.dumps(result, ensure_ascii=False))
    assert build_completion_receipts([old, new], size) == [result]
    assert build_completion_receipts([old, new], size - 1) == [latest]
    assert build_completion_receipts([old, new], 0) == []


def test_word_revision_and_unchanged_receipts_invalidate_obsolete_evidence():
    old = ToolMessage("旧问题", name="document_create", tool_call_id="w", artifact={
        "type": "artifact", "rel_path": "a.docx", "revision": "old", "sha256": "1", "verification": {"issues": ["旧问题"]},
    })
    for item in [
        {"type": "word_read", "rel_path": "a.docx", "revision": "new"},
        {"type": "artifact", "rel_path": "a.docx", "sha256": "2", "change": "unchanged"},
    ]:
        latest = ToolMessage("新版本", tool_call_id="r", artifact=item)
        previous, _ = build_completion_receipts([old, latest], 24000)
        assert previous["files"] == [] and previous["superseded_files"] == ["a.docx"]
        assert "旧问题" not in str(previous)
