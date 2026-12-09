"""单文件解析服务：聊天附件复用摄入解析器，产出统一 IR。"""

import asyncio

import pytest

from app.engine.ingestion.ir import IngestionError
from app.engine.ingestion.service import parse_attachment_file


def test_parse_attachment_md(tmp_path) -> None:
    source = tmp_path / "笔记.md"
    source.write_text("# 标题\n\n正文第一段。\n", encoding="utf-8")

    document, ir_path = asyncio.run(
        parse_attachment_file(
            source,
            work_dir=tmp_path / "work",
            upload_dir=tmp_path,
        )
    )

    assert ir_path.is_file()
    assert document.title == "标题"
    assert any("正文第一段" in block.text for block in document.blocks)


def test_parse_attachment_rejects_unknown_suffix(tmp_path) -> None:
    source = tmp_path / "数据.xlsx"
    source.write_bytes(b"not supported yet")

    with pytest.raises(IngestionError, match="暂不支持该文件格式"):
        asyncio.run(
            parse_attachment_file(
                source,
                work_dir=tmp_path / "work",
                upload_dir=tmp_path,
            )
        )
