"""从 backend 运行 python -m tests.check_sandbox。只使用临时目录与合成数据，不导入 Agent 图。"""

import io
import json
import os
import tempfile
import time
from concurrent.futures import CancelledError, ThreadPoolExecutor
from pathlib import Path
from threading import Event

import openpyxl

from app.engine.assistant.sandbox.runner import run_python
from app.engine.assistant.sandbox.wire import LOG_LIMIT
from app.engine.assistant.workspace.changes import publish_new
from app.engine.assistant.workspace.paths import task_root

PURCHASE = """
import csv
from decimal import Decimal
from collections import defaultdict
import openpyxl
amounts = defaultdict(Decimal)
with open("/input/data.csv") as f:
    for row in csv.DictReader(f):
        amounts[row['category']] += Decimal(row['price']) * int(row['qty'])
book = openpyxl.Workbook()
sheet = book.active
sheet.append(["类别", "金额"])
for key, amount in sorted(amounts.items()):
    sheet.append([key, amount])
sheet.append(["合计", "=SUM(B2:B3)"])
book.save("summary.xlsx")
print(dict(amounts))
"""

PROBE = """
import errno, os, socket
from pathlib import Path
assert os.getuid() == 65534
assert not os.path.exists('/var/run/docker.sock')
assert 'MOSAIC_SENTINEL' not in os.environ
assert set(os.listdir('/input')) == {'data.csv','main.py'}
# Docker Desktop 内核可能预置未启用的隧道设备。检查实际接口标志、路由和连接结果。
interfaces = [name for _, name in socket.if_nameindex()]
runsc = 'gvisor' in os.uname().release
up = interfaces if runsc else [name for name in interfaces if int(Path('/sys/class/net',name,'flags').read_text(),16) & 1]
assert set(up) <= {'lo'}, up
assert not Path('/proc/net/route').read_text().splitlines()[1:]
for target in ['/input/data.csv', '/opt/sandbox/write-test']:
    try:
        Path(target).write_text('test')
    except OSError as e:
        assert e.errno in (errno.EROFS, errno.EACCES), e
        assert os.statvfs(Path(target).parent).f_flag & os.ST_RDONLY, target
    else:
        raise AssertionError(target)
with socket.socket() as s:
    s.settimeout(1)
    assert s.connect_ex(('192.0.2.1', 80)) == errno.ENETUNREACH
print(os.uname().release, 'uid',os.getuid(),'up',up)
if not runsc:
    for name in ['cpu.max','memory.max','memory.swap.max','pids.max']:
        print(name,Path('/sys/fs/cgroup',name).read_text().strip())
"""


def check(root: Path):
    os.environ["MOSAIC_SENTINEL"] = "host-only"
    (root / "private.txt").write_text("not selected")
    csv = "category,price,qty\n" + "paper,4.50,2\npen,2.00,3\n" * 5000
    (root / "purchases.csv").write_text(csv)
    inputs = {"data.csv": "purchases.csv"}

    def run(test, script, expected=0, **kwargs):
        result = run_python(root, script, user_id="test-a", **kwargs)
        print(
            json.dumps(
                {
                    "test": test,
                    "wall": result.wall_seconds,
                    **result.metrics,
                    "exit": result.code,
                    "log_bytes": len(result.log.encode()),
                    "truncated": result.truncated,
                    "sample": result.log[:150],
                    "outputs": {k: len(v) for k, v in result.outputs.items()},
                },
                ensure_ascii=False,
            ),
            flush=True,
        )
        assert result.code in (expected if isinstance(expected, tuple) else (expected,)), result
        if result.code:
            assert not result.outputs
        return result

    isolation = run("isolation", PROBE, inputs=inputs)
    runsc = os.getenv("MOSAIC_SANDBOX_RUNTIME") == "runsc"
    if runsc:
        assert "gvisor" in isolation.log
    assert (root / "purchases.csv").read_text() == csv
    for i in range(3):
        result = run(f"csv-{i + 1}", PURCHASE, inputs=inputs, outputs=("summary.xlsx",))
        data = result.outputs["summary.xlsx"]
        assert not (root / "summary.xlsx").exists()
        assert list(openpyxl.load_workbook(io.BytesIO(data)).active.values) == [
            ("类别", "金额"),
            ("paper", 45000),
            ("pen", 30000),
            ("合计", "=SUM(B2:B3)"),
        ]
    print(json.dumps(publish_new(root, "summary.xlsx", data), ensure_ascii=False), flush=True)
    run("invalid-office", "open('fake.docx','w').write('invalid')", 126, outputs=("fake.docx",))
    run(
        "office",
        """
import subprocess
from docx import Document
from pptx import Presentation
from pypdf import PdfReader
doc = Document()
doc.add_paragraph('采购合计 75000')
doc.save('brief.docx')
slides = Presentation()
slides.slides.add_slide(slides.slide_layouts[0]).shapes.title.text = '采购合计 75000'
slides.save('brief.pptx')
subprocess.run(['soffice','--headless','--convert-to','pdf','--outdir','/output','brief.docx'], check=True)
assert '75000' in PdfReader('brief.pdf').pages[0].extract_text()
""",
        outputs=("brief.docx", "brief.pptx", "brief.pdf"),
    )
    run("two-files", "open('a.txt','w').write('ok'); open('b.txt','w').write('two')", outputs=("a.txt", "b.txt"))
    run("symlink", "import os; os.symlink('/input/main.py','link.txt')", 126, outputs=("link.txt",))
    run("undeclared", "open('extra.txt','w').write('x')", 126)
    full = run("file-limit", "open('large.dat','wb').write(b'x'*(21*1024**2))", 1, outputs=("large.dat",))
    assert "No space left on device" in full.log
    run("sparse-limit", "open('large.dat','wb').truncate(21*1024**2)", 126, outputs=("large.dat",))
    full = run("temporary-limit", "open('/tmp/large','wb').write(b'x'*(65*1024**2))", 1)
    assert "No space left on device" in full.log
    noisy = run("log-limit", "print('x'*2_000_000)")
    assert noisy.truncated and len(noisy.log) == LOG_LIMIT
    with ThreadPoolExecutor(3) as pool:
        task = pool.submit(run, "timeout", "while True: pass", 124, timeout=1.5)
        time.sleep(0.35)
        queued = pool.submit(run_python, root, "print('second')", user_id="test-a")
        other = pool.submit(run_python, root, "print('other')", user_id="test-b")
        assert other.result().log.strip() == "other"
        assert not queued.done(), "同一用户不应抢占第二个槽位"
        task.result()
        assert queued.result().log.strip() == "second"
        print('{"test":"fairness","ok":true}', flush=True)
        cancel = Event()
        task = pool.submit(run_python, root, "import time; time.sleep(15)", user_id="test-a", cancel=cancel)
        time.sleep(1.2)
        cancel.set()
        try:
            task.result(timeout=10)
        except CancelledError:
            print('{"test":"cancel","cancelled":true}', flush=True)
        else:
            raise AssertionError("任务未取消")
    run("child-left", "import subprocess,sys; subprocess.Popen([sys.executable,'-c','import time;time.sleep(8)'])", 125)
    oom = run("memory-limit", "x=bytearray(600*1024**2)", (-9, 137))
    if not runsc:
        assert oom.code == 137 or oom.metrics["oom_kills"] > 0
    run("recovery", "print('ok')")


if __name__ == "__main__":
    with tempfile.TemporaryDirectory() as tmp:
        workspace = task_root("test", "fixed", base=Path(tmp))
        workspace.mkdir(parents=True)
        check(workspace)
