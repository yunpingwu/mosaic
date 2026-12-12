"""任务产物文件浏览：目录列表与沙箱内文件读取。"""

from __future__ import annotations

from pathlib import Path

from app.engine.core.paths import MATERIAL_ROOT

# 内部工作目录不作为用户产物展示：scratch 是模型中间稿，tool_results 是大结果外溢缓存
_INTERNAL_DIRS = {"scratch", "tool_results"}


def files(task_id: str, user_id: int) -> list[dict]:
    """列出某任务对用户可见的落盘文件（排除 scratch/tool_results 内部目录）。"""
    root = (MATERIAL_ROOT / f"u{user_id}" / task_id).resolve()
    if not root.is_dir():
        return []
    items: list[dict] = []
    for path in sorted(root.rglob("*")):
        if not path.is_file() or path.name.endswith(".tmp"):
            continue
        relative = path.relative_to(root)
        if relative.parts and relative.parts[0] in _INTERNAL_DIRS:
            continue
        items.append({"filename": path.name, "rel_path": relative.as_posix(), "size": path.stat().st_size})
    return items


def read_file(task_id: str, user_id: int, path: str) -> dict:
    """读取文件内容供前端预览；路径校验与 ``tools/files.py`` 同一策略。"""
    root = (MATERIAL_ROOT / f"u{user_id}" / task_id).resolve()
    # 路径防线：拒绝绝对路径 / `..` 逃逸 / symlink 逃逸（与 tools/files.py 同一策略）
    if not path or "\x00" in path or Path(path).is_absolute():
        raise ValueError(f"文件名非法（须为非空相对路径）: {path!r}")
    target = root
    for part in Path(path).parts:
        if part in ("", ".", ".."):
            raise ValueError(f"非法路径片段: {path!r}")
        target = (target / part).resolve(strict=False)
        if target != root and not target.is_relative_to(root):
            raise ValueError(f"路径越出任务沙箱: {path!r}")
    if not target.is_file():
        raise FileNotFoundError(f"文件不存在: {path}")
    return {"path": path, "content": target.read_text(encoding="utf-8")}
