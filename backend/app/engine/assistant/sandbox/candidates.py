"""短期候选由后端持有。checkpoint 只保存任务绑定、摘要和拟发布路径。"""

import hashlib
import os
import shutil
import tempfile
import threading
import time
from pathlib import Path
from uuid import UUID, uuid4

from app.engine.assistant.workspace.changes import publish_new, verify_content
from app.engine.assistant.workspace.paths import resolve

TTL = 900


def _base() -> Path:
    base = Path(tempfile.gettempdir()) / f"mosaic-candidates-{os.getuid()}"
    base.mkdir(mode=0o700, exist_ok=True)
    if base.is_symlink() or base.stat().st_uid != os.getuid() or base.stat().st_mode & 0o077:
        raise ValueError("候选目录不可用")
    return base


def sweep():
    for path in _base().glob("job-*"):
        if path.lstat().st_mtime < time.time() - TTL:
            shutil.rmtree(path, ignore_errors=True)


def _owner(root: Path, user: str) -> str:
    return hashlib.sha256(f"{user}\0{root}".encode()).hexdigest()


def stage(root: Path, user: str, outputs: dict[str, bytes]) -> dict:
    job = uuid4().hex
    folder = _base() / f"job-{job}"
    folder.mkdir(mode=0o700)
    items = []
    taken = set()
    try:
        for i, (name, data) in enumerate(outputs.items()):
            file = Path(name)
            for index in range(101):
                target = f"artifacts/{name}" if not index else f"artifacts/{file.stem}-{index}{file.suffix}"
                if target.casefold() not in taken and not resolve(root, target).exists():
                    break
            else:
                raise ValueError("同名文件过多，请另取文件名")
            taken.add(target.casefold())
            (folder / str(i)).write_bytes(data)
            items.append({"target": target, "size": len(data), "sha256": hashlib.sha256(data).hexdigest()})
        cleanup = threading.Timer(TTL, shutil.rmtree, args=(folder, True))
        cleanup.daemon = True
        cleanup.start()
        return {"type": "python_pending", "owner": _owner(root, user), "job": job, "expires": time.time() + TTL, "files": items}
    except BaseException:
        shutil.rmtree(folder, ignore_errors=True)
        raise


def finish(root: Path, user: str, pending: dict, approved: bool) -> tuple[str, dict]:
    if pending["owner"] != _owner(root, user):
        return "任务不匹配，未发布。", {}
    folder = _base() / f"job-{UUID(pending['job']).hex}"
    receipts, lines = [], []
    try:
        if not approved:
            return "用户拒绝发布，未写入文件，停止操作。", {"type": "python_rejected"}
        if time.time() >= pending["expires"]:
            return "候选已过期，未发布。", {}
        for i, item in enumerate(pending["files"]):
            name = item["target"]
            try:
                data = (folder / str(i)).read_bytes()
                if len(data) != item["size"] or hashlib.sha256(data).hexdigest() != item["sha256"]:
                    raise ValueError("摘要不符")
                receipt = publish_new(root, name, data)
                verify_content(receipt, item["sha256"])
                receipts.append(receipt)
                issues = receipt["verification"]["issues"]
                lines.append(f"已发布 {name}" + ("，" + "；".join(issues) if issues else ""))
            except FileExistsError:
                lines.append(f"未发布 {name}，目标已存在")
            except (ValueError, OSError):
                lines.append(f"未发布 {name}，候选校验或写入失败")
        return "\n".join(lines), {"type": "artifacts", "items": receipts}
    finally:
        shutil.rmtree(folder, ignore_errors=True)
