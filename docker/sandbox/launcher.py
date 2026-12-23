"""容器入口。任务子进程退出并确认无残留进程后，才读取声明的普通文件。"""

import json
import os
import stat
import subprocess
import sys
import time
from pathlib import Path

CG = Path("/sys/fs/cgroup")
OUT = Path("/output")
LIMIT = 20 * 1024 * 1024


def counter(name):
    return int((CG / name).read_text())


def cpu_us():
    return int((CG / "cpu.stat").read_text().splitlines()[0].split()[1])


def check_limits():
    quota, period = (CG / "cpu.max").read_text().split()
    if (
        int(quota) > int(period)
        or counter("memory.max") > 512 << 20
        or counter("pids.max") > 64
    ):
        raise RuntimeError("资源限制未生效")
    if counter("memory.swap.max") != 0 or os.getuid() == 0:
        raise RuntimeError("用户或交换空间配置不符")


def collect(names):
    if set(os.listdir(OUT)) != set(names):
        raise ValueError("输出与声明不符")
    total = 0
    sizes = []
    for name in names:
        info = (OUT / name).lstat()
        if not stat.S_ISREG(info.st_mode) or info.st_nlink != 1:
            raise ValueError("只允许独立普通文件")
        total += info.st_size
        if total > LIMIT:
            raise ValueError("输出超限")
        sizes.append(info.st_size)
    return sizes


def main():
    check_limits()
    names = sys.argv[1:]
    start = time.monotonic()
    child = subprocess.Popen(
        [sys.executable, "-I", "-B", "-u", "/input/main.py"],
        stdin=subprocess.DEVNULL,
        stdout=sys.stderr,
        stderr=sys.stderr,
        env={"PATH": "/usr/local/bin:/usr/bin:/bin", "HOME": "/tmp", "LANG": "C.UTF-8"},
    )
    try:
        code = child.wait(timeout=float(os.environ["JOB_SECONDS"]))
    except subprocess.TimeoutExpired:
        child.kill()
        child.wait()
        code = 124
    elapsed = time.monotonic() - start
    if any(
        p.name.isdigit() and int(p.name) != os.getpid() for p in Path("/proc").iterdir()
    ):
        print("任务存在残留进程", file=sys.stderr)
        code = code or 125
    sizes = []
    if code == 0:
        try:
            sizes = collect(names)
        except (OSError, ValueError) as exc:
            print(exc, file=sys.stderr)
            code = 126
    events = dict(
        line.split() for line in (CG / "memory.events").read_text().splitlines()
    )
    metrics = {
        "code": code,
        "seconds": round(elapsed, 4),
        "cpu_us": cpu_us(),
        "peak_bytes": counter("memory.peak"),
        "oom_kills": int(events["oom_kill"]),
        "sizes": sizes,
    }
    print(json.dumps(metrics), flush=True)
    for name, size in zip(names, sizes, strict=False):
        with (OUT / name).open("rb") as f:
            sys.stdout.buffer.write(f.read(size))


if __name__ == "__main__":
    main()
