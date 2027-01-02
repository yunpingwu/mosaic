"""仅 Worker 使用的 Docker 执行器。"""

import json
import os
import selectors
import shutil
import subprocess
import time
from concurrent.futures import CancelledError
from pathlib import Path

from .wire import LOG_LIMIT, MIB, OUTPUT_LIMIT, Result

IMAGE = "mosaic-python-sandbox:dev"
LABEL = "io.mosaic.python-sandbox=dev-v1"


def _check_runsc(name: str, root: Path = Path("/sys/fs/cgroup")) -> None:
    """runsc 内的 cgroup 由虚拟内核提供。任务启动前核对本机 Docker 为容器设置的实际限额。"""
    info = subprocess.run(
        ["docker", "inspect", "--type=container", "--format={{.HostConfig.Runtime}} {{.Id}}", name],
        check=True,
        capture_output=True,
        text=True,
        timeout=5,
    )
    runtime, cid = info.stdout.split()
    if runtime != "runsc" or len(cid) != 64 or not all(c in "0123456789abcdef" for c in cid):
        raise RuntimeError("Docker 未使用 runsc")
    group = root / "system.slice" / f"docker-{cid}.scope"
    if not group.is_dir():
        group = root / "docker" / cid
    quota, period = map(int, (group / "cpu.max").read_text().split())
    if not 0 < quota <= period:
        raise RuntimeError("runsc CPU 限制未生效")
    for key, maximum in (("memory.max", 512 * MIB), ("memory.swap.max", 0), ("pids.max", 64)):
        if not 0 <= int((group / key).read_text()) <= maximum:
            raise RuntimeError(f"runsc {key} 限制未生效")


def _read(proc, deadline, cancel, runsc_name=None):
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
                    if runsc_name:
                        if chunk != b"?":
                            raise RuntimeError("runsc 沙箱未等待限额检查，请更新镜像")
                        _check_runsc(runsc_name)
                        proc.stdin.write(b"1")
                        proc.stdin.close()
                        runsc_name = None
                        continue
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


def execute(stage: Path, outputs: tuple[str, ...], timeout: float, cancel) -> Result:
    start = time.monotonic()
    name = f"mosaic-python-{stage.name}"
    runtime = os.getenv("MOSAIC_SANDBOX_RUNTIME", "runc")
    if runtime not in {"runc", "runsc"}:
        raise ValueError("MOSAIC_SANDBOX_RUNTIME 仅支持 runc、runsc")
    runsc = runtime == "runsc"
    args = [
        "docker",
        "run",
        "--rm",
        "--pull=never",
        f"--runtime={runtime}",
        *(["--interactive", "--env", "MOSAIC_RUNSC=1"] if runsc else []),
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
    stdin = subprocess.PIPE if runsc else subprocess.DEVNULL
    with subprocess.Popen(args, stdin=stdin, stdout=subprocess.PIPE, stderr=subprocess.PIPE) as proc:
        try:
            payload, log, truncated = _read(proc, start + timeout + 15, cancel, name if runsc else None)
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
