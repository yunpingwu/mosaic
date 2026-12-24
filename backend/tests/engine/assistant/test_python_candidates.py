import asyncio

from app.engine.assistant.sandbox import candidates, runtime
from app.engine.assistant.skills import skill_index_text
from app.engine.assistant.tools.python import run_python
from app.engine.assistant.tools.skills import load_skill


def test_disabled_and_schema(monkeypatch):
    monkeypatch.delenv("MOSAIC_PYTHON_SANDBOX", raising=False)
    assert "data-analysis" not in skill_index_text()
    assert "没有这个技能" in asyncio.run(load_skill.ainvoke({"name": "data-analysis"}))
    assert set(run_python.tool_call_schema.model_json_schema()["properties"]) == {"inputs", "outputs", "code"}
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

    from app.engine.assistant.sandbox import runner

    code = "import sys; sys.stderr.write('start' + 'x' * 100000 + 'total=42')"
    with subprocess.Popen([sys.executable, "-c", code], stdout=subprocess.PIPE, stderr=subprocess.PIPE) as proc:
        _, log, truncated = runner._read(proc, time.monotonic() + 5, None)
    assert truncated and len(log) == runner.LOG_LIMIT
    assert log.startswith("start") and log.endswith("total=42")
