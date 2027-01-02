import asyncio

from app.engine.assistant.sandbox import candidates, runtime
from app.engine.assistant.skills import skill_index_text
from app.engine.assistant.tools.implementations.python import run_python
from app.engine.assistant.tools.implementations.skills import load_skill


def test_disabled_and_schema(monkeypatch):
    monkeypatch.delenv("MOSAIC_PYTHON_SANDBOX", raising=False)
    assert "data-analysis" not in skill_index_text()
    assert "没有这个技能" in asyncio.run(load_skill.ainvoke({"name": "data-analysis"}))
    assert set(run_python.tool_call_schema.model_json_schema()["properties"]) == {"inputs", "outputs", "code", "attachment_ids", "images"}
    monkeypatch.setenv("MOSAIC_PYTHON_SANDBOX", "true")
    monkeypatch.setattr(runtime, "_probe", lambda: False)
    assert not runtime.enabled()


def test_expiry_owner_and_digest(tmp_path, monkeypatch):
    monkeypatch.setattr(candidates, "_base", lambda: tmp_path)
    root = tmp_path / "task"
    pending = candidates.stage(root, "u", {"report.txt": b"abc"})
    for path, user in [(root, "other"), (tmp_path / "other", "u")]:
        assert not candidates.finish(path, user, pending, True)[1]
    folder = tmp_path / ("job-" + pending["job"])
    (folder / "0").write_bytes(b"bad")
    assert not candidates.finish(root, "u", pending, True)[1]["items"]
    assert not folder.exists()
    pending = candidates.stage(root, "u", {"report.txt": b"abc"})
    pending["expires"] = 0
    assert not candidates.finish(root, "u", pending, True)[1]
    assert not root.exists() and not list(tmp_path.glob("job-*"))


def test_new_names_and_partial_publish(tmp_path, monkeypatch):
    monkeypatch.setattr(candidates, "_base", lambda: tmp_path)
    dest = tmp_path / "artifacts"
    dest.mkdir()
    (dest / "a").write_bytes(b"old")
    pending = candidates.stage(tmp_path, "u", {"a": b"new", "b": b"b"})
    (dest / "b").write_bytes(b"concurrent")
    text, result = candidates.finish(tmp_path, "u", pending, True)
    assert "未发布 artifacts/b" in text
    assert [i["rel_path"] for i in result["items"]] == ["artifacts/a-1"]
    assert (dest / "a-1").read_bytes() == b"new"
    assert (dest / "a").read_bytes() == b"old"
    assert (dest / "b").read_bytes() == b"concurrent"


def test_long_log_keeps_final_calculation_within_limit():
    import subprocess
    import sys
    import time

    from app.engine.assistant.sandbox import executor

    code = "import sys; sys.stderr.write('start' + 'x' * 100000 + 'total=42')"
    with subprocess.Popen([sys.executable, "-c", code], stdout=subprocess.PIPE, stderr=subprocess.PIPE) as proc:
        _, log, truncated = executor._read(proc, time.monotonic() + 5, None)
    assert truncated and len(log) == executor.LOG_LIMIT
    assert log.startswith("start") and log.endswith("total=42")


def test_original_inputs_are_session_bound(tmp_path, monkeypatch):
    from app.engine.assistant.sandbox import runner
    from app.engine.core import paths

    monkeypatch.setattr(runtime, "enabled", lambda: True)
    monkeypatch.setattr(paths, "CHAT_UPLOAD_ROOT", tmp_path)
    source = tmp_path / "7/task/att_a/source.csv"
    source.parent.mkdir(parents=True)
    source.write_text("42")
    refs = [{"attachment_id": "att_a", "filename": source.name, "source_path": str(source)}]
    calls = []

    def execute(root, code, **kwargs):
        calls.append(kwargs["inputs"])
        return runner.Result(0, {}, "42", False, 1, {})

    monkeypatch.setattr(runner, "run_python", execute)
    args = dict(user_id="7", workspace="u7", task_id="task", attachments=refs, attachment_ids=["att_a"], code="pass")
    for change in ({"user_id": "8"}, {"task_id": "other"}, {"attachment_ids": ["missing"]}, {"inputs": ["artifacts/source.csv"]}):
        assert "计算完成" not in asyncio.run(run_python.ainvoke(args | change))
    assert calls == []
    assert "计算完成" in asyncio.run(run_python.ainvoke(args))
    assert calls == [{"source.csv": source}]


def test_text_tools_cannot_create_binary_files(tmp_path, monkeypatch):
    from app.engine.assistant.tools.implementations.files import append_file, edit_file, write_file
    from app.engine.assistant.workspace import paths

    monkeypatch.setattr(paths, "MATERIAL_ROOT", tmp_path)
    for tool, payload in [(write_file, {"content": "x"}), (append_file, {"content": "x"}), (edit_file, {"old_string": "x", "new_string": "y"})]:
        for suffix in ("DOCX", "xlsx", "pptx", "pdf", "png"):
            args = dict(workspace="u7", task_id="task", filename=f"artifacts/fake.{suffix}")
            assert "run_python" in asyncio.run(tool.ainvoke(args | payload))
    assert not list(tmp_path.iterdir())


def test_script_history_omits_code_and_output():
    from langchain_core.messages import AIMessage, HumanMessage, ToolMessage

    from app.engine.assistant.context.builder import ContextBuilder

    messages = [
        HumanMessage("生成表格"),
        AIMessage("", tool_calls=[{"name": "run_python", "args": {"code": "private_script"}, "id": "a"}]),
        ToolMessage("private_log", name="run_python", tool_call_id="a", artifact={"type": "artifacts", "items": [{"rel_path": "a.xlsx"}]}),
        AIMessage("已交付"),
        HumanMessage("下一个问题"),
    ]
    view = ContextBuilder().build(messages)
    assert [msg.text for msg in view] == ["生成表格", "已交付", "下一个问题"]
    assert messages[2].text == "private_log"
