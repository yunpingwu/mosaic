"""Web 与 Agent 的运行目录。未配置时兼容原有开发目录。"""

from pathlib import Path, PurePath

from app.engine.config.settings import DATA_ROOT

_BACKEND = Path(__file__).resolve().parents[3]
if DATA_ROOT:
    root = Path(DATA_ROOT).expanduser()
    if not root.is_absolute():
        raise ValueError("MOSAIC_DATA_ROOT 必须为绝对路径")
    MATERIAL_ROOT = root / "agent/workspaces"
    CHAT_UPLOAD_ROOT = root / "agent/attachments"
    THREAD_ARCHIVE_ROOT = root / "agent/archives"
    PREVIEW_ROOT = root / "agent/previews"
    UPLOAD_ROOT = root / "knowledge/uploads"
else:
    MATERIAL_ROOT = _BACKEND / "assistant"
    UPLOAD_ROOT = _BACKEND / "uploads"
    CHAT_UPLOAD_ROOT = UPLOAD_ROOT / "chat"
    THREAD_ARCHIVE_ROOT = _BACKEND / "data/thread_archives"
    PREVIEW_ROOT = MATERIAL_ROOT / ".previews"


WORD_SOURCES = ".artifacts"


def is_word_source(path: PurePath) -> bool:
    """保留旧版内部源文件的访问限制，兼容大小写不敏感文件系统。"""
    return any(part.casefold() == WORD_SOURCES for part in path.parts)
