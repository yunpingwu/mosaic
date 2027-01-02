"""验证交付只依据成功写盘回执，拒绝或无变化不产生新产物。"""

import asyncio
import hashlib

import pytest
from langchain_core.messages import AIMessage, ToolMessage

from app.engine.assistant.sandbox import executor, runner, wire
from app.engine.assistant.tools.implementations import files
from app.engine.assistant.turns.results import collect_artifacts
from app.engine.assistant.workspace import paths
from app.engine.assistant.workspace.changes import publish_new
from app.engine.assistant.workspace.paths import resolve, task_root


def test_text_writes(tmp_path, monkeypatch):
    monkeypatch.setattr(paths, "MATERIAL_ROOT", tmp_path)

    def invoke(tool, **args):
        return asyncio.run(
            tool.ainvoke(
                {"name": tool.name, "id": "w", "type": "tool_call", "args": {"workspace": "test", "task_id": "one", "filename": "a.txt", **args}}
            )
        )

    first = invoke(files.write_file, content="first")
    assert first.artifact["change"] == "created"
    assert first.artifact["sha256"] == hashlib.sha256(b"first").hexdigest()
    again = invoke(files.write_file, content="first")
    assert again.artifact["change"] == "unchanged" and not collect_artifacts([again])
    appended = invoke(files.append_file, content="!")
    edited = invoke(files.edit_file, old_string="!", new_string="?", messages=[appended])
    for updated in [appended, edited]:
        assert updated.artifact["change"] == "modified" and updated.artifact["size"] == 6
    assert not collect_artifacts([invoke(files.edit_file, old_string="missing", new_string="?", messages=[edited])])


def test_batch_and_legacy_rejections(tmp_path):
    one = publish_new(tmp_path, "nested/a.txt", b"ok")
    two = publish_new(tmp_path, "b.txt", b"b")
    with pytest.raises(FileExistsError):
        publish_new(tmp_path, "b.txt", b"overwritten")
    assert (tmp_path / "b.txt").read_bytes() == b"b"
    batch = ToolMessage(
        content="ok", name="test", tool_call_id="b", artifact={"type": "artifacts", "items": [one, two, one, {**one, "rel_path": "scratch/file"}]}
    )
    assert [i["rel_path"] for i in collect_artifacts([batch, batch])] == ["nested/a.txt", "b.txt"]
    assert not collect_artifacts([batch.model_copy(update={"status": "error"})])
    ai = AIMessage(content="", tool_calls=[{"name": "write_file", "args": {"filename": "inferred.txt"}, "id": "call"}])
    for text, status in [("拒绝", "error"), ("文件不存在", "success")]:
        assert not collect_artifacts([ai, ToolMessage(content=text, name="write_file", tool_call_id="call", status=status)])


@pytest.mark.parametrize("name", ["../other/secrets", "/a", ".artifacts/test.json", "a/../../b", "link/file"])
def test_paths(tmp_path, name):
    root = task_root("test", "a", base=tmp_path)
    root.mkdir(parents=True)
    (root / "link").symlink_to(tmp_path)
    with pytest.raises(ValueError):
        resolve(root, name)
    with pytest.raises(ValueError):
        task_root("test", "../a", base=tmp_path)


@pytest.mark.parametrize("name", ["scratch/x", "tool_results/x", "assets/image", "a.tmp", ".ARTIFACTS/y"])
def test_hidden(tmp_path, name):
    with pytest.raises(ValueError):
        publish_new(tmp_path, name, b"data")


def test_stage_is_bounded(tmp_path):
    with (tmp_path / "huge").open("wb") as stream:
        stream.truncate(64 * wire.MIB + 1)
    with pytest.raises(ValueError, match="64 MiB"):
        runner.run_python(tmp_path, "", user_id="1", inputs={"data": "huge"})
    for outputs in [("a", "a"), ("../x",), ("a", "b", "c", "d", "e", "f"), ("--help",)]:
        with pytest.raises(ValueError):
            runner.run_python(tmp_path, "", user_id="1", outputs=outputs)


@pytest.mark.parametrize(
    "bad",
    [
        b"{}",
        b'{"code":0,"sizes":[1]}\nx',
        b'{"protocol":2,"code":0,"sizes":[50]}\nx',
        b'{"protocol":2,"code":1,"sizes":[1]}\na',
        b'{"protocol":2,"code":0,"sizes":[-1]}\n',
    ],
)
def test_invalid_result(bad):
    with pytest.raises(ValueError):
        executor._unpack(bad, ("a",))


def test_recovery_only_removes_owned_job(tmp_path, monkeypatch):
    stale = tmp_path / "input-old"
    stale.mkdir()
    keep = tmp_path / "other"
    keep.mkdir()
    calls = []

    def docker(args, **kwargs):
        calls.append(args)
        return executor.subprocess.CompletedProcess(args, 0, stdout="mosaic-python-input-old abc\nmosaic-python-input-other xyz\n")

    monkeypatch.setattr(executor.subprocess, "run", docker)
    executor._recover(tmp_path)
    assert f"label={executor.LABEL}" in calls[0]
    assert calls[1:] == [["docker", "rm", "-f", "abc"]]
    assert not stale.exists() and keep.exists()


def test_empty_receipt_is_a_failed_tool_not_a_successful_write(tmp_path, monkeypatch):
    from app.engine.trace.llm_usage import LLMMetricsCallbackHandler

    monkeypatch.setattr(paths, "MATERIAL_ROOT", tmp_path)
    trace = LLMMetricsCallbackHandler()

    def call(tool, filename, **args):
        return asyncio.run(
            tool.ainvoke(
                {"name": tool.name, "id": "id", "type": "tool_call", "args": {"workspace": "u", "task_id": "t", "filename": filename, **args}},
                config={"callbacks": [trace]},
            )
        )

    missing = call(files.read_file, "missing.txt")
    failed = call(files.append_file, "missing.txt", content="new")
    scratch = call(files.write_file, "scratch/note.txt", content="draft")
    write = call(files.write_file, "report.txt", content="a")
    same = call(files.write_file, "report.txt", content="a")
    assert [msg.status for msg in (missing, failed, scratch, write, same)] == ["error", "error", "success", "success", "success"]
    assert [step.status for step in trace.steps] == ["error", "error", "ok", "ok", "ok"]
    assert not collect_artifacts([missing, failed, scratch, same])
    assert "内容未变化" in same.text and str(tmp_path) not in write.text
    assert collect_artifacts([write])[0]["rel_path"] == "report.txt"


@pytest.mark.parametrize("driver", ["systemd", "cgroupfs"])
def test_runsc_requires_host_cgroup_limits(tmp_path, monkeypatch, driver):
    cid = "a" * 64
    group = tmp_path / (f"system.slice/docker-{cid}.scope" if driver == "systemd" else f"docker/{cid}")
    group.mkdir(parents=True)
    info = executor.subprocess.CompletedProcess([], 0, stdout=f"runsc {cid}")
    monkeypatch.setattr(executor.subprocess, "run", lambda *a, **kw: info)
    limits = {"cpu.max": "100000 100000", "memory.max": str(512 << 20), "memory.swap.max": "0", "pids.max": "64"}
    for key, value in limits.items():
        (group / key).write_text(value)
    executor._check_runsc("job", tmp_path)
    for key, value in limits.items():
        (group / key).write_text("200000 100000" if key == "cpu.max" else "999999999")
        with pytest.raises(RuntimeError):
            executor._check_runsc("job", tmp_path)
        (group / key).write_text(value)
    info.stdout = f"runc {cid}"
    with pytest.raises(RuntimeError, match="未使用 runsc"):
        executor._check_runsc("job", tmp_path)


def test_runsc_waits_for_host_before_script(monkeypatch):
    import subprocess
    import sys
    import time

    checks = []
    monkeypatch.setattr(executor, "_check_runsc", checks.append)
    child = "import sys; print('?',end='',flush=True); assert sys.stdin.read()=='1'; print('done')"
    with subprocess.Popen([sys.executable, "-c", child], stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.PIPE) as proc:
        data, log, _ = executor._read(proc, time.monotonic() + 5, None, "job")
    assert checks == ["job"] and data == b"done\n" and not log


def test_runtime_rejects_unknown_choice(tmp_path, monkeypatch):
    monkeypatch.setenv("MOSAIC_SANDBOX_RUNTIME", "unknown")
    with pytest.raises(ValueError, match="MOSAIC_SANDBOX_RUNTIME"):
        executor.execute(tmp_path, (), 1, None)
