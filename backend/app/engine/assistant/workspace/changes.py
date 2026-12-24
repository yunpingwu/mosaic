"""任务内指定路径的变更凭证。候选内容与已落盘结果分开，未写入不产生凭证。"""

import hashlib
import os
import stat
from pathlib import Path, PurePosixPath
from tempfile import NamedTemporaryFile

from app.engine.core.paths import is_word_source

_INTERNAL = {"assets", "scratch", "tool_results"}


def visible(name: str) -> bool:
    path = PurePosixPath(name)
    return bool(
        path.parts
        and not path.is_absolute()
        and ".." not in path.parts
        and not is_word_source(path)
        and path.parts[0].casefold() not in _INTERNAL
        and not name.endswith(".tmp")
        and "\\" not in name
        and "\x00" not in name
    )


def task_root(base: Path, workspace: str | None, task_id: str | None) -> Path:
    if not workspace or not task_id:
        raise ValueError("任务沙箱未初始化（workspace/task_id 缺失），无法读写文件")
    root = base.resolve()
    for label, name in (("workspace", workspace), ("task_id", task_id)):
        if name in (".", "..") or any(ch in name for ch in "/\\\x00") or (root / name).is_symlink():
            raise ValueError(f"{label} 非法（只能是任务目录内的单层名称）: {name!r}")
        root /= name
    return root


def resolve(root: Path, name: str) -> Path:
    path = Path(name)
    if not path.parts or path.is_absolute() or ".." in path.parts or "\x00" in name or "\\" in name or is_word_source(path):
        raise ValueError(f"文件名非法（仅限任务内相对路径）: {name!r}")
    target = root
    for part in path.parts:
        target /= part
        if target.is_symlink():
            raise ValueError("任务沙箱禁止通过符号链接访问文件")
    return target


def digest(path: Path) -> str | None:
    state = file_hash(path)
    return state.hexdigest() if state else None


def file_hash(path: Path):
    if not path.exists():
        return None
    if not stat.S_ISREG(path.lstat().st_mode):
        raise ValueError("仅支持普通文件")
    with path.open("rb") as stream:
        return hashlib.file_digest(stream, "sha256")


def receipt(root: Path, path: Path, before: str | None) -> dict:
    """内部文件也记录实际版本供防重和核对，只有 artifact 可交付。"""
    name = path.relative_to(root).as_posix()
    after = digest(resolve(root, name))
    if after is None:
        raise FileNotFoundError(name)
    change = "created" if before is None else "unchanged" if before == after else "modified"
    return {
        "type": "artifact" if visible(name) else "internal_write",
        "rel_path": name,
        "filename": path.name,
        "format": path.suffix[1:].lower(),
        "size": path.stat().st_size,
        "sha256": after,
        "change": change,
    }


def publish_new(root: Path, name: str, data: bytes) -> dict:
    """只发布已确认的新文件。用同盘硬链接拒绝并发覆盖，不暴露半写入文件。"""
    if not visible(name):
        raise ValueError("交付路径非法")
    dest = resolve(root, name)
    dest.parent.mkdir(parents=True, exist_ok=True)
    with NamedTemporaryFile(dir=dest.parent, suffix=".tmp") as tmp:
        tmp.write(data)
        tmp.flush()
        os.link(tmp.name, dest)
    return receipt(root, dest, None)
