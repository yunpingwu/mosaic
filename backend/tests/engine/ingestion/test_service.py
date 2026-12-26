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


def test_parse_attachment_xlsx(tmp_path) -> None:
    from openpyxl import Workbook

    source = tmp_path / "数据.xlsx"
    workbook = Workbook()
    workbook.active.append(["名称", "数量"])
    workbook.active.append(["苹果", 3])
    workbook.save(source)

    document, ir_path = asyncio.run(
        parse_attachment_file(
            source,
            work_dir=tmp_path / "work",
            upload_dir=tmp_path,
        )
    )

    assert ir_path.is_file()
    assert document.source_type == "xlsx"
    assert any(block.block_type == "table" and "苹果" in block.text for block in document.blocks)


def test_parse_attachment_rejects_unknown_suffix(tmp_path) -> None:
    source = tmp_path / "数据.csv"
    source.write_text("a,b\n1,2\n", encoding="utf-8")

    with pytest.raises(IngestionError, match="暂不支持该文件格式"):
        asyncio.run(
            parse_attachment_file(
                source,
                work_dir=tmp_path / "work",
                upload_dir=tmp_path,
            )
        )


def test_suffix_whitelist_matches_parsers() -> None:
    """上传白名单与解析注册表必须同源；新增格式漏一处会在这里失败。"""
    from app.engine.ingestion.nodes.parsers import PARSERS
    from app.engine.ingestion.utils.formats import SUFFIX_TO_TYPE

    assert set(SUFFIX_TO_TYPE.values()) == set(PARSERS) - {"unknown"}
