"""附件清单相对附件目录，checkpoint 相对附件存储根目录。"""

from pathlib import Path

from app.engine.core import paths


def local_path(root: Path, value: str) -> Path:
    path = Path(value)
    if path.is_absolute() or ".." in path.parts or not path.parts:
        raise ValueError("附件路径非法")
    target = root / path
    if not target.resolve().is_relative_to(root.resolve()):
        raise ValueError("附件路径越界")
    return target


def checkpoint_refs(refs: list[dict]) -> list[dict]:
    result = []
    for ref in refs:
        item = dict(ref)
        for key in ("source_path", "ir_path"):
            if item.get(key):
                path = Path(item[key])
                if path.is_relative_to(paths.CHAT_UPLOAD_ROOT):
                    item[key] = path.relative_to(paths.CHAT_UPLOAD_ROOT).as_posix()
        result.append(item)
    return result


def runtime_ref(ref: dict) -> dict:
    item = dict(ref)
    for key in ("source_path", "ir_path"):
        if item.get(key) and not Path(item[key]).is_absolute():
            item[key] = str(local_path(paths.CHAT_UPLOAD_ROOT, item[key]))
    return item
