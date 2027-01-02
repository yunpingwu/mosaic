"""任务目录、文件路径校验和交付物可见性。"""

from pathlib import Path, PurePosixPath

from app.engine.core.paths import MATERIAL_ROOT, is_word_source

_INTERNAL = {"assets", "scratch", "tool_results"}


def text_target(name: str) -> bool:
    path = PurePosixPath(name)
    if path.parts and path.parts[0].casefold() == "tool_results":
        return False  # 历史回执允许模型分页回读，不允许工作区写工具覆盖
    suffix = path.suffix.lower()
    return suffix not in {
        ".doc",
        ".xls",
        ".ppt",
        ".docx",
        ".pptx",
        ".xlsx",
        ".pdf",
        ".png",
        ".jpg",
        ".jpeg",
        ".webp",
        ".gif",
        ".bmp",
        ".tif",
        ".tiff",
        ".zip",
        ".xlsm",
        ".docm",
        ".pptm",
        ".odt",
        ".ods",
        ".odp",
    }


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


def task_root(workspace: str | None, task_id: str | None, *, base: Path | None = None) -> Path:
    if not workspace or not task_id:
        raise ValueError("任务沙箱未初始化（workspace/task_id 缺失），无法读写文件")
    root = (base if base is not None else MATERIAL_ROOT).resolve()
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
