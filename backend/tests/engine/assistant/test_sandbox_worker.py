"""独立 Worker 的排队顺序、取消及本机传输。无需 Docker。"""

import threading
from concurrent.futures import CancelledError, ThreadPoolExecutor

import pytest

from app.engine.assistant.sandbox import executor, runner, wire, worker


def test_round_robin_and_per_user_bound():
    scheduler = worker.Scheduler(1)
    order = []
    cancel = threading.Event()

    def job(user, name):
        with scheduler.slot(user, cancel):
            order.append(name)

    with ThreadPoolExecutor(6) as pool:
        with scheduler.slot("a", cancel):
            futures = []
            for name in ["a1", "a2", "a3", "b1", "b2", "c1"]:
                user = name[0]
                futures.append(pool.submit(job, user, name))
                with scheduler.changed:
                    assert scheduler.changed.wait_for(lambda user=user, n=int(name[1]): len(scheduler.waiting.get(user, ())) == n, 2)
            with pytest.raises(wire.SandboxBusy):
                job("a", "a4")
        for future in futures:
            future.result(timeout=3)
    assert order == ["b1", "c1", "a1", "b2", "a2", "a3"]
    assert not scheduler.waiting and not scheduler.running


def test_disconnect_releases_queue_and_slot(monkeypatch, tmp_path):
    address = tmp_path / "worker.sock"
    monkeypatch.setenv("MOSAIC_SANDBOX_SOCKET", str(address))
    started = threading.Event()
    cancelled = threading.Event()
    ran = []

    def execute(stage, outputs, timeout, cancel):
        code = (stage / "main.py").read_text()
        ran.append(code)
        if code == "wait":
            started.set()
            for _ in range(150):
                if cancel.is_set():
                    cancelled.set()
                    raise CancelledError()
                threading.Event().wait(0.02)
            pytest.fail("断开连接后仍在执行")
        assert sorted(p.name for p in stage.iterdir()) == ["main.py", "sample.csv"]
        return wire.Result(0, {"out.txt": (stage / "sample.csv").read_bytes()}, "ok", False, 1, {})

    monkeypatch.setattr(executor, "execute", execute)
    with worker.Server(address, tmp_path, 2) as server, ThreadPoolExecutor(3) as pool:
        loop = pool.submit(server.serve_forever, 0.02)
        try:
            stop, drop = threading.Event(), threading.Event()
            first = pool.submit(runner.run_python, tmp_path, "wait", user_id="a", cancel=stop)
            assert started.wait(2)
            second = pool.submit(runner.run_python, tmp_path, "queued", user_id="a", cancel=drop)
            with server.scheduler.changed:
                assert server.scheduler.changed.wait_for(lambda: "a" in server.scheduler.waiting, 2)
            drop.set()
            with pytest.raises(CancelledError):
                second.result(timeout=2)
            (tmp_path / "data").write_bytes(b"abc\x00\n")
            result = runner.run_python(tmp_path, "copy", user_id="b", inputs={"sample.csv": "data"}, outputs=("out.txt",))
            assert result.outputs == {"out.txt": b"abc\x00\n"}
            stop.set()
            with pytest.raises(CancelledError):
                first.result(timeout=2)
            assert cancelled.wait(2)
            assert ran == ["wait", "copy"]
        finally:
            server.shutdown()
            loop.result(timeout=2)
    assert not list(tmp_path.glob("input-*"))


@pytest.mark.parametrize("name", ["../outside", "/absolute", "a/b", "main.py", "x\n", "--flag"])
def test_worker_rejects_untrusted_input_names(name):
    with pytest.raises(ValueError):
        wire.validate("a", 90, 1, {name: 1}, [])
