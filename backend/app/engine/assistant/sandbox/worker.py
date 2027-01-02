"""单机 Worker。套接字只授权给可信 Web 服务，任务之间不共享目录或容器。"""

import fcntl
import logging
import os
import select
import socketserver
import tempfile
import threading
import time
from collections import OrderedDict, deque
from concurrent.futures import CancelledError
from contextlib import contextmanager
from pathlib import Path

from . import executor, wire


class Scheduler:
    """每用户最多一个运行任务。同用户 FIFO，释放槽位时将其剩余队列放到末尾。"""

    def __init__(self, slots):
        if not 1 <= slots <= 16:
            raise ValueError("MOSAIC_SANDBOX_CONCURRENCY 必须在 1 到 16 之间")
        self.slots = slots
        self.changed = threading.Condition()
        self.running = set()
        self.waiting = OrderedDict()

    @contextmanager
    def slot(self, user, cancel):
        ticket = object()
        deadline = time.monotonic() + wire.QUEUE_SECONDS
        with self.changed:
            if len(self.waiting.get(user, ())) >= 3 or sum(map(len, self.waiting.values())) >= 32:
                raise wire.SandboxBusy()
            queue = self.waiting.setdefault(user, deque())
            queue.append(ticket)
            try:
                while True:
                    if cancel.is_set():
                        raise CancelledError()
                    if time.monotonic() >= deadline:
                        raise wire.SandboxBusy()
                    first = next((key for key in self.waiting if key not in self.running), None)
                    if len(self.running) < self.slots and first == user and queue[0] is ticket:
                        self.running.add(user)
                        break
                    self.changed.wait(0.2)
            finally:
                queue.remove(ticket)
                if not queue:
                    del self.waiting[user]
                self.changed.notify_all()
        try:
            yield
        finally:
            with self.changed:
                self.running.remove(user)
                if user in self.waiting:
                    self.waiting.move_to_end(user)
                self.changed.notify_all()


class Handler(socketserver.StreamRequestHandler):
    timeout = 15

    def is_set(self):
        # 请求体读完后客户端保持连接，提前断开表示撤销排队或执行。
        return bool(select.select([self.connection], [], [], 0)[0])

    def handle(self):
        try:
            spec = wire.receive(self.rfile)
            wire.validate(**spec)
            with self.server.scheduler.slot(spec["user_id"], self):
                wire.send(self.connection, {"status": "ready"})
                with tempfile.TemporaryDirectory(prefix="input-", dir=self.server.base) as folder:
                    stage = Path(folder)
                    for name, size in {"main.py": spec["code_size"], **spec["inputs"]}.items():
                        target = stage / name
                        with target.open("xb") as out:
                            left = size
                            while left:
                                chunk = self.rfile.read(min(left, wire.MIB))
                                if not chunk:
                                    raise CancelledError()
                                left -= out.write(chunk)
                        target.chmod(0o444)
                    stage.chmod(0o755)
                    if self.is_set():
                        raise CancelledError()
                    result = executor.execute(stage, tuple(spec["outputs"]), spec["timeout"], self)
                wire.send(
                    self.connection,
                    dict(
                        status="done",
                        code=result.code,
                        log=result.log,
                        truncated=result.truncated,
                        wall_seconds=result.wall_seconds,
                        metrics=result.metrics,
                        sizes=list(map(len, result.outputs.values())),
                    ),
                )
                for content in result.outputs.values():
                    self.connection.sendall(content)
        except wire.SandboxBusy:
            wire.send(self.connection, {"status": "busy"})
        except (CancelledError, ConnectionError, TimeoutError):
            return
        except Exception:
            logging.exception("沙箱任务失败")
            wire.send(self.connection, {"status": "failed"})


class Server(socketserver.ThreadingUnixStreamServer):
    request_queue_size = 64

    def __init__(self, path, base, slots):
        self.base = base
        self.scheduler = Scheduler(slots)
        self.capacity = threading.BoundedSemaphore(slots + 36)
        super().__init__(str(path), Handler)

    def process_request(self, request, client_address):
        self.capacity.acquire()
        super().process_request(request, client_address)

    def process_request_thread(self, request, client_address):
        try:
            super().process_request_thread(request, client_address)
        finally:
            self.capacity.release()


def main():
    path = Path(wire.address()).absolute()
    slots = int(os.environ.get("MOSAIC_SANDBOX_CONCURRENCY", "2"))
    path.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
    if path.parent.stat().st_uid != os.getuid() or path.parent.stat().st_mode & 0o022:
        raise RuntimeError("请将套接字放在 Worker 自有、其他用户不可写的目录")
    base = path.parent / "jobs"
    base.mkdir(mode=0o700, exist_ok=True)
    with (base / "lock").open("a") as lock:
        fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        executor._recover(base)
        if path.is_socket():
            path.unlink()
        with tempfile.TemporaryDirectory(prefix="input-", dir=base) as folder:
            stage = Path(folder)
            script = stage / "main.py"
            script.write_text(
                "import docx,pptx,openpyxl,xlsxwriter,pypdf,reportlab,PIL,pandas,matplotlib,shutil; assert shutil.which('soffice'); print('ready')"
            )
            script.chmod(0o444)
            stage.chmod(0o755)
            probe = executor.execute(stage, (), 20, None)
            if probe.code or probe.log.strip() != "ready":
                raise RuntimeError(f"沙箱自检失败 {probe.log[:500]}")
        with Server(path, base, slots) as server:
            path.chmod(0o660)
            print(f"Sandbox ready: {path}, slots={slots}", flush=True)
            try:
                server.serve_forever()
            finally:
                path.unlink(missing_ok=True)


if __name__ == "__main__":
    main()
