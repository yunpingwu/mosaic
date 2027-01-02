"""停写后将旧文件布局复制到空的应用数据目录，不接触数据库和日志。"""

import argparse
import shutil
from pathlib import Path


def migrate(source: Path, dest: Path, apply: bool = False) -> None:
    source, dest = source.resolve(), dest.resolve()
    if not source.is_dir() or dest.is_relative_to(source):
        raise ValueError("源目录须存在，目标不能位于源目录中")
    for name in ("agent", "knowledge"):
        if (dest / name).exists() or (dest / name).is_symlink():
            raise FileExistsError(dest / name)
    plans = [
        ("assistant", "agent/workspaces", ".previews"),
        ("assistant/.previews", "agent/previews", None),
        ("uploads/chat", "agent/attachments", None),
        ("data/thread_archives", "agent/archives", None),
        ("uploads", "knowledge/uploads", "chat"),
    ]
    for old, new, exclude in plans:
        root = source / old
        if not root.exists():
            continue
        if root.is_symlink() or not root.resolve().is_relative_to(source):
            raise ValueError(f"源路径非法 {root}")
        print(f"{root} -> {dest / new}")
        if apply:
            def ignore(folder, names, root=root, exclude=exclude):
                if Path(folder) == root and exclude:
                    return {exclude}
                return set()

            shutil.copytree(root, dest / new, ignore=ignore, symlinks=True)


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("destination", type=Path)
    parser.add_argument("--source", type=Path, default=Path(__file__).resolve().parents[1] / "backend")
    parser.add_argument("--apply", action="store_true", help="执行复制，默认仅打印计划")
    args = parser.parse_args()
    migrate(args.source, args.destination, args.apply)
