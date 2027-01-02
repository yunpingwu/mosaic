"""附件工具测试：用真实 IR 验证列表、章节骨架与按块读取，不依赖 Web/上传。"""

import asyncio

from app.engine.assistant.tools.implementations import attachments
from app.engine.ingestion.ir import DocumentBuilder, write_ir

_AID = "att_0123456789abcdef"


def _ir(tmp_path):
    builder = DocumentBuilder(
        doc_id="d1",
        source_path="报告.pdf",
        source_type="pdf",
        title="课程报告",
    )
    builder.heading("第一章 绪论", 1, page_idx=0)
    builder.paragraph("这是第一章正文。", page_idx=0)
    builder.heading("1.1 背景", 2, page_idx=1)
    builder.table("| 方法 | 优点 |\n| --- | --- |\n| A | 快 |", page_idx=1)
    builder.image("assets/x.png", caption="示意图", page_idx=1)
    document = builder.build()
    path = write_ir(document, tmp_path / "ir.json")
    return path, document


def _ref(path) -> dict:
    return {
        "attachment_id": _AID,
        "filename": "报告.pdf",
        "kind": "pdf",
        "status": "ready",
        "pages": 2,
        "ir_path": str(path),
        "error": None,
        "size": 123,
    }


def test_attachment_list_shows_status_and_id(tmp_path) -> None:
    path, _ = _ir(tmp_path)

    out, _ = asyncio.run(attachments.attachment_list.coroutine(attachments=[_ref(path)]))

    assert out.startswith("〔外部资料·文件清单 ") and out.endswith("〕")
    assert "报告.pdf" in out and _AID in out and "ready" in out


def test_attachment_list_empty() -> None:
    out, _ = asyncio.run(attachments.attachment_list.coroutine(attachments=[]))
    assert "还没有上传文件" in out


def test_attachment_outline_renders_heading_tree(tmp_path) -> None:
    path, _ = _ir(tmp_path)

    out, _ = asyncio.run(
        attachments.attachment_outline.coroutine(attachment_id=_AID, attachments=[_ref(path)])
    )

    assert out.startswith("〔外部资料·文件 ") and out.endswith("〕")
    assert "第一章 绪论" in out and "1.1 背景" in out
    assert "第2页" in out


def test_attachment_read_renders_blocks_with_pages(tmp_path) -> None:
    path, _ = _ir(tmp_path)

    out, _ = asyncio.run(
        attachments.attachment_read.coroutine(
            attachment_id=_AID, offset=0, limit=20, attachments=[_ref(path)]
        )
    )

    assert out.startswith("〔外部资料·文件 ") and out.endswith("〕")
    assert "共 5 块" in out
    assert "这是第一章正文" in out
    assert "| 方法 | 优点 |" in out
    assert "[图片: 示意图]" in out
    assert "asset=img_" in out, "图片块应带上 asset_id 供 image_import 使用"
    assert "p1" in out and "p2" in out


def test_attachment_read_offset_and_limit(tmp_path) -> None:
    path, _ = _ir(tmp_path)

    out, receipt = asyncio.run(
        attachments.attachment_read.coroutine(
            attachment_id=_AID, offset=2, limit=1, attachments=[_ref(path)]
        )
    )

    assert receipt == {
        "type": "attachment_read", "attachment_id": _AID, "start_block": 2, "end_block": 2, "total_blocks": 5, "truncated": False,
    }
    assert "显示 2-2 块" in out
    assert "这是第一章正文" not in out


def test_attachment_read_offset_out_of_range(tmp_path) -> None:
    path, _ = _ir(tmp_path)

    out, _ = asyncio.run(
        attachments.attachment_read.coroutine(
            attachment_id=_AID, offset=99, attachments=[_ref(path)]
        )
    )
    assert "offset 越界" in out


def test_attachment_resolution_hints() -> None:
    parsing = {
        "attachment_id": _AID,
        "filename": "报告.pdf",
        "kind": "pdf",
        "status": "parsing",
    }
    failed = {**parsing, "status": "failed", "error": "MinerU 超时"}

    parsing_out, _ = asyncio.run(
        attachments.attachment_outline.coroutine(attachment_id=_AID, attachments=[parsing])
    )
    failed_out, _ = asyncio.run(
        attachments.attachment_outline.coroutine(attachment_id=_AID, attachments=[failed])
    )
    missing_out, _ = asyncio.run(
        attachments.attachment_outline.coroutine(attachment_id="att_ffffffffffffffff", attachments=[parsing])
    )

    assert "还在解析" in parsing_out
    assert "解析失败" in failed_out and "MinerU 超时" in failed_out
    assert "没有这个附件" in missing_out


def test_merged_financial_header_keeps_currency_alignment():
    table = '<table><tr><th colspan="2">2024</th></tr><tr><td>USD</td><td>CNY</td></tr></table>'
    rendered = attachments._render_block(
        {"block_type": "table", "text": "2024", "meta": {"raw_html": table, "caption": "百万元"}}, "财务"
    )
    assert table in rendered and "百万元" in rendered
