"""Web / CLI 的本机沙箱客户端。只发送获准输入的字节，不向 Worker 传递宿主机路径。"""

import select
import socket
import time
from concurrent.futures import CancelledError
from contextlib import ExitStack
from pathlib import Path
from threading import Event

from app.engine.assistant.workspace.paths import resolve, visible

from . import wire
from .wire import Result, SandboxBusy


def _wait(sock, cancel, timeout):
    deadline = time.monotonic() + timeout
    while not select.select([sock], [], [], 0.15)[0]:
        if cancel and cancel.is_set():
            raise CancelledError()
        if time.monotonic() > deadline:
            raise TimeoutError("沙箱响应超时")
    if cancel and cancel.is_set():
        raise CancelledError()


def run_python(
    root: Path,
    code: str,
    *,
    user_id: str,
    inputs: dict[str, str | Path] | None = None,
    outputs: tuple[str, ...] = (),
    timeout: float = 90,
    cancel: Event | None = None,
) -> Result:
    script = code.encode()
    if not all(visible(name) for name in outputs):
        raise ValueError("非法输出名")
    with ExitStack() as stack:
        files = {}
        sizes = {}
        for name, source in (inputs or {}).items():
            path = source if isinstance(source, Path) else resolve(root, source)
            if path.is_symlink() or not path.is_file() or path.stat().st_nlink != 1:
                raise ValueError("仅允许独立普通输入文件")
            files[name] = stack.enter_context(path.open("rb"))
            sizes[name] = files[name].seek(0, 2)
            files[name].seek(0)
        wire.validate(user_id, timeout, len(script), sizes, outputs)
        sock = stack.enter_context(socket.socket(socket.AF_UNIX))
        sock.settimeout(15)
        sock.connect(wire.address())
        stream = stack.enter_context(sock.makefile("rb"))
        wire.send(sock, dict(user_id=user_id, timeout=timeout, code_size=len(script), inputs=sizes, outputs=outputs))
        _wait(sock, cancel, wire.QUEUE_SECONDS + 5)
        if wire.receive(stream).get("status") != "ready":
            raise SandboxBusy()
        sock.sendall(script)
        for name, source in files.items():
            size = sizes[name]
            if size and sock.sendfile(source, count=size) != size:
                raise ValueError("输入文件发生变化")
        _wait(sock, cancel, timeout + 25)
        data = wire.receive(stream)
        if data.get("status") != "done":
            raise RuntimeError("沙箱执行失败")
        lengths = data["sizes"]
        if any(type(n) is not int or n <= 0 for n in lengths) or sum(lengths) > wire.OUTPUT_LIMIT:
            raise ValueError("候选文件大小无效")
        names = () if data["code"] else outputs
        result = {}
        for name, n in zip(names, lengths, strict=True):
            result[name] = stream.read(n)
            if len(result[name]) != n:
                raise ValueError("候选文件不完整")
        return Result(data["code"], result, data["log"], data["truncated"], data["wall_seconds"], data["metrics"])
