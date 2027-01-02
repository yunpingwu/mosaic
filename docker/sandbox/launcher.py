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
    if int(quota) > int(period) or counter("memory.max") > 512 << 20 or counter("pids.max") > 64:
        raise RuntimeError("资源限制未生效")
    if counter("memory.swap.max") != 0 or os.getuid() == 0:
        raise RuntimeError("用户或交换空间配置不符")


def validate(path):
    """在隔离环境内回读 Office/PDF/图片，不在宿主解析候选文件。"""
    suffix = path.suffix.lower()
    if suffix == ".docx":
        from docx import Document

        doc = Document(path)
        if not (doc.paragraphs or doc.tables):
            raise ValueError("空文档")
    elif suffix == ".xlsx":
        from openpyxl import load_workbook

        book = load_workbook(path, read_only=True)
        try:
            if not book.sheetnames:
                raise ValueError("无工作表")
            for sheet in book.worksheets:
                next(sheet.iter_rows(), None)
        finally:
            book.close()
    elif suffix == ".pptx":
        from pptx import Presentation

        if not len(Presentation(path).slides):
            raise ValueError("无页面")
    elif suffix == ".pdf":
        from pypdf import PdfReader

        if not len(PdfReader(path).pages):
            raise ValueError("无页面")
    elif suffix in {".jpg", ".jpeg", ".png", ".webp", ".gif", ".bmp", ".tif", ".tiff"}:
        from PIL import Image

        with Image.open(path) as image:
            if image.format.lower() != {".jpg": "jpeg", ".tif": "tiff"}.get(suffix, suffix[1:]):
                raise ValueError("图片扩展名不匹配")
            image.verify()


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
        try:
            if not info.st_size:
                raise ValueError("空文件")
            validate(OUT / name)
        except Exception as exc:
            raise ValueError(f"{name} 文件回读失败 ({type(exc).__name__})") from exc
        sizes.append(info.st_size)
    return sizes


def main():
    runsc = os.getenv("MOSAIC_RUNSC") == "1"
    if runsc:
        # 只向可信启动器开放这次握手，脚本的 stdin 仍为 DEVNULL。
        sys.stdout.buffer.write(b"?")
        sys.stdout.buffer.flush()
        if os.getuid() == 0 or sys.stdin.buffer.read(1) != b"1":
            raise RuntimeError("宿主未确认 runsc 资源限额")
    else:
        check_limits()
    names = sys.argv[1:]
    start = time.monotonic()
    child = subprocess.Popen(
        [sys.executable, "-I", "-B", "-u", "/input/main.py"],
        stdin=subprocess.DEVNULL,
        stdout=sys.stderr,
        stderr=sys.stderr,
        env={"PATH": "/usr/local/bin:/usr/bin:/bin", "HOME": "/tmp", "LANG": "C.UTF-8", "OPENBLAS_NUM_THREADS": "1", "MPLBACKEND": "Agg"},
    )
    try:
        code = child.wait(timeout=float(os.environ["JOB_SECONDS"]))
    except subprocess.TimeoutExpired:
        child.kill()
        child.wait()
        code = 124
    elapsed = time.monotonic() - start
    # PID 1 回收 LibreOffice 等程序已经退出的后代，仍在运行的进程一律拒收。
    try:
        while os.waitpid(-1, os.WNOHANG)[0]:
            pass
    except ChildProcessError:
        pass
    if any(p.name.isdigit() and int(p.name) != os.getpid() for p in Path("/proc").iterdir()):
        print("任务存在残留进程", file=sys.stderr)
        code = code or 125
    sizes = []
    if code == 0:
        try:
            sizes = collect(names)
        except (OSError, ValueError) as exc:
            print(exc, file=sys.stderr)
            code = 126
    metrics = {
        "protocol": 2,
        "code": code,
        "seconds": round(elapsed, 4),
        "sizes": sizes,
    }
    if not runsc:
        events = dict(line.split() for line in (CG / "memory.events").read_text().splitlines())
        metrics.update(cpu_us=cpu_us(), peak_bytes=counter("memory.peak"), oom_kills=int(events["oom_kill"]))
    print(json.dumps(metrics), flush=True)
    for name, size in zip(names, sizes, strict=False):
        with (OUT / name).open("rb") as f:
            sys.stdout.buffer.write(f.read(size))


if __name__ == "__main__":
    main()
