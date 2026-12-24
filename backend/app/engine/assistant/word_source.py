"""任务级 Word 源文件。以 DOCX 与规范化源数据的摘要检测过期修改。"""

import hashlib
import json
import os
from pathlib import Path
from tempfile import TemporaryDirectory

from app.engine.assistant.exporters import Document, render_document
from app.engine.assistant.verification import verify_office
from app.engine.core.paths import WORD_SOURCES


def _source(root: Path, output: Path) -> Path:
    rel = output.relative_to(root)
    if output.suffix.lower() != ".docx":
        raise ValueError("仅支持本任务生成的 DOCX")
    src = root / WORD_SOURCES / (rel.as_posix() + ".json")
    current = root
    for part in src.relative_to(root).parts:
        current = current / part
        if current.is_symlink():
            raise ValueError("源文件路径不能包含符号链接")
    return src


def _revision(output: Path, document: Document) -> str:
    with output.open("rb") as stream:
        digest = hashlib.file_digest(stream, "sha256")
    digest.update(document.model_dump_json().encode())
    return digest.hexdigest()


def load_word(root: Path, output: Path) -> tuple[Document, str]:
    src = _source(root, output)
    if not src.is_file() or not output.is_file():
        raise ValueError("文件不存在或没有可编辑的 Word 源文件")
    raw = json.loads(src.read_text(encoding="utf-8"))
    document = Document.model_validate(raw["document"])
    revision = _revision(output, document)
    if revision != raw["revision"]:
        raise ValueError("文件与源数据不一致，已停止操作，请确认原文件")
    return document, revision


def publish_word(root: Path, output: Path, document: Document, expected: str | None = None) -> dict:
    """调用方持有与普通写文件工具共用的路径锁。先完成渲染，再替换两份文件。"""
    src = _source(root, output)
    src.parent.mkdir(parents=True, exist_ok=True)
    output.parent.mkdir(parents=True, exist_ok=True)
    with TemporaryDirectory(dir=src.parent) as staging:
        docx = Path(staging) / "output.docx"
        source = Path(staging) / "source.json"
        result = render_document(document, docx, asset_root=root)
        revision = _revision(docx, document)
        source.write_text(json.dumps({"document": document.model_dump(mode="json"), "revision": revision}, ensure_ascii=False), encoding="utf-8")
        if expected is not None and load_word(root, output)[1] != expected:
            raise ValueError("版本已变化，请重新读取文档")
        previous = src.read_bytes() if src.exists() else None
        os.replace(source, src)
        try:
            os.replace(docx, output)
        except OSError:
            if previous is None:
                src.unlink()
            else:
                source.write_bytes(previous)
                os.replace(source, src)
            raise
    return {**result, "revision": revision, "editable": True, "verification": verify_office(output, document)}
