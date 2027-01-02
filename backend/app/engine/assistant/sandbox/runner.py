"""单机单并发 Docker 执行入口。只有显式输入副本进入容器，输出留在内存等待调用方校验。"""

import fcntl
import json
import os
import selectors
import shutil
import subprocess
import tempfile
import time
from concurrent.futures import CancelledError
from dataclasses import dataclass
from pathlib import Path
from threading import Event

from app.engine.assistant.workspace.paths import resolve, visible

IMAGE = "mosaic-python-sandbox:dev"
MIB = 1024 * 1024
LOG_LIMIT = 16 * 1024
OUTPUT_LIMIT = 20 * MIB
LABEL = "io.mosaic.python-sandbox=dev-v1"


class SandboxBusy(RuntimeError):
    pass


@dataclass(frozen=True)
class Result:
    code: int
    outputs: dict[str, bytes]
    log: str
    truncated: bool
    wall_seconds: float
    metrics: dict


def _validate(name: str):
    if not visible(name) or Path(name).name != name or name.startswith(("-", ".")) or len(name.encode()) > 200 or any(ord(c) < 32 for c in name):
        raise ValueError("沙箱文件名必须是普通单层名称")


def _stage(root: Path, stage: Path, code: str, inputs: dict[str, str | Path]):
    if len(inputs) > 32 or len(code.encode()) > 128 * 1024:
        raise ValueError("输入数量或脚本过大")
    (stage / "main.py").write_text(code, encoding="utf-8")
    remaining = 64 * MIB
    for name, source in inputs.items():
        _validate(name)
        path = source if isinstance(source, Path) else resolve(root, source)
        if path.is_symlink() or not path.is_file() or path.stat().st_nlink != 1 or name == "main.py":
            raise ValueError("仅允许独立普通输入文件")
        with path.open("rb") as stream:
            data = stream.read(remaining + 1)
        remaining -= len(data)
        if remaining < 0:
            raise ValueError("输入超过 64 MiB")
        with (stage / name).open("xb") as target:
            target.write(data)
    for path in stage.iterdir():
        path.chmod(0o444)
    stage.chmod(0o755)


def _read(proc, deadline, cancel):
    # 两个管道同时排空。超额日志不再存储，禁止 communicate 无界积累输出。
    payload, log = bytearray(), bytearray()
    truncated = False
    with selectors.DefaultSelector() as sel:
        sel.register(proc.stdout, selectors.EVENT_READ)
        sel.register(proc.stderr, selectors.EVENT_READ)
        while sel.get_map():
            if cancel is not None and cancel.is_set():
                raise CancelledError()
            events = sel.select(min(0.2, max(0, deadline - time.monotonic())))
            if time.monotonic() > deadline:
                raise TimeoutError("Docker 执行超时")
            for key, _ in events:
                chunk = os.read(key.fd, 65536)
                if not chunk:
                    sel.unregister(key.fileobj)
                elif key.fileobj is proc.stdout:
                    payload.extend(chunk)
                    if len(payload) > OUTPUT_LIMIT + 4096:
                        raise ValueError("候选输出超限")
                else:
                    log.extend(chunk)
                    if len(log) > LOG_LIMIT:
                        # 保留开头和末尾的核对结果或异常信息。
                        truncated = True
                        del log[LOG_LIMIT // 2 : -(LOG_LIMIT // 2)]
    proc.wait(timeout=max(0, deadline - time.monotonic()))
    return payload, log.decode(errors="replace"), truncated


def _unpack(payload, names):
    header, sep, body = payload.partition(b"\n")
    if not sep or len(header) > 4096 or len(body) > OUTPUT_LIMIT:
        raise ValueError("沙箱回执损坏")
    metrics = json.loads(header)
    if metrics.get("protocol") != 2:
        raise ValueError("沙箱镜像不匹配，请重新构建")
    code = metrics["code"]
    sizes = metrics.pop("sizes")
    if type(code) is not int or not isinstance(sizes, list) or len(sizes) != (0 if code else len(names)):
        raise ValueError("沙箱文件数量错误")
    if any(type(n) is not int or n <= 0 for n in sizes) or sum(sizes) != len(body):
        raise ValueError("沙箱文件长度错误")
    results = {}
    offset = 0
    for name, n in zip(names, sizes, strict=False):
        results[name] = bytes(body[offset : offset + n])
        offset += n
    return code, results, metrics


def _recover(base: Path):
    """持有独占锁才能回收旧输入目录。只清理本实例有暂存记录、标签和容器名均匹配的任务。"""
    stale = [entry for entry in base.glob("input-*") if entry.is_dir() and not entry.is_symlink()]
    if not stale:
        return
    jobs = subprocess.run(
        ["docker", "ps", "-a", "--filter", f"label={LABEL}", "--format", "{{.Names}} {{.ID}}"],
        check=True,
        capture_output=True,
        text=True,
        timeout=10,
    )
    containers = dict(line.split() for line in jobs.stdout.splitlines())
    for entry in stale:
        container = containers.get(f"mosaic-python-{entry.name}")
        if container:
            subprocess.run(["docker", "rm", "-f", container], check=True, capture_output=True, timeout=10)
        shutil.rmtree(entry)


def run_python(
    root: Path,
    code: str,
    *,
    inputs: dict[str, str | Path] | None = None,
    outputs: tuple[str, ...] = (),
    timeout: float = 90,
    cancel: Event | None = None,
) -> Result:
    """root 由受信调用方按任务解析。inputs 为容器文件名到工作区相对路径或服务端选定附件 Path 的映射。"""
    if not 0 < timeout <= 90 or len(outputs) > 5 or len(set(outputs)) != len(outputs):
        raise ValueError("超时或输出数量不合法")
    for name in outputs:
        _validate(name)
    # 与 docker context 同机部署。文件锁同时覆盖不同进程和多线程。
    base = Path(tempfile.gettempdir()) / f"mosaic-python-{os.getuid()}"
    base.mkdir(mode=0o700, exist_ok=True)
    if base.is_symlink() or base.stat().st_uid != os.getuid() or base.stat().st_mode & 0o077:
        raise RuntimeError("临时目录不安全")
    with (base / "lock").open("a") as lock:
        try:
            fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError as exc:
            raise SandboxBusy("在线沙箱繁忙") from exc
        _recover(base)
        if cancel is not None and cancel.is_set():
            raise CancelledError()
        with tempfile.TemporaryDirectory(dir=base, prefix="input-") as folder:
            stage = Path(folder).resolve()
            _stage(root, stage, code, inputs or {})
            return _execute(stage, outputs, timeout, cancel)


def _execute(stage: Path, outputs: tuple[str, ...], timeout: float, cancel: Event | None) -> Result:
    start = time.monotonic()
    name = f"mosaic-python-{stage.name}"
    args = [
        "docker",
        "run",
        "--rm",
        "--pull=never",
        "--name",
        name,
        "--label",
        LABEL,
        "--network=none",
        "--ipc=none",
        "--read-only",
        "--cap-drop=ALL",
        "--security-opt=no-new-privileges",
        "--user=65534:65534",
        "--cpus=1",
        "--memory=512m",
        "--memory-swap=512m",
        "--pids-limit=64",
        "--ulimit=nofile=128:128",
        "--ulimit=core=0:0",
        "--log-driver=none",
        "--mount",
        f"type=bind,src={stage},dst=/input,readonly",
        "--tmpfs",
        "/tmp:rw,noexec,nosuid,nodev,size=64m,nr_inodes=512,mode=1777",
        "--tmpfs",
        "/output:rw,noexec,nosuid,nodev,size=20m,nr_inodes=64,uid=65534,gid=65534,mode=0700",
        "--env",
        f"JOB_SECONDS={timeout}",
        IMAGE,
        *outputs,
    ]
    with subprocess.Popen(args, stdin=subprocess.DEVNULL, stdout=subprocess.PIPE, stderr=subprocess.PIPE) as proc:
        try:
            payload, log, truncated = _read(proc, start + timeout + 15, cancel)
        except BaseException:
            proc.kill()
            proc.wait()
            subprocess.run(["docker", "rm", "-f", name], capture_output=True, timeout=10, check=False)
            raise
    elapsed = round(time.monotonic() - start, 4)
    if proc.returncode == 137:
        return Result(137, {}, log, truncated, elapsed, {})
    if proc.returncode:
        raise RuntimeError(f"Docker 沙箱启动或执行失败：{log[:500]}")
    status, result, metrics = _unpack(payload, outputs)
    return Result(status, result, log, truncated, elapsed, metrics)
