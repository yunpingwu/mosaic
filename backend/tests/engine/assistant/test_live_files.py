"""显式启用的公开文件评测。从上传服务开始，真实解析、模型选工具和回答。"""

import asyncio
import io
import os
from pathlib import Path

import pytest
from fastapi import UploadFile
from langchain_core.messages import HumanMessage
from langgraph.checkpoint.memory import InMemorySaver

from app.engine.assistant import graph
from app.engine.assistant.events import stream_assistant
from app.engine.assistant.workspace import paths
from app.engine.config import llm_config
from app.engine.trace import end_request, start_request
from app.web.services.attachments import service

CASES = {
    "ocr": (["cover.png"], "识别封面上的版本号和组织英文全名。", ["16.16", "PostgreSQL Global Development Group"]),
    "pdf": (["report.pdf"], "读取财务表，列出2024年销售收入和净利润，单位人民币百万元，用整数。", ["862072", "62574"]),
    "office": (
        ["data.xlsx", "chart.pptx", "note.docx"],
        "按说明文档的要求，读取工作簿和演示文稿核对数据。给出单元格中的原公式和差额，单位百万元。",
        ["=B2-A2", "157898"],
    ),
}


def _office_files(folder: Path):
    """取华为 2024 年报第 7 页人民币销售收入，生成可重复的跨格式用例。"""
    from docx import Document
    from openpyxl import Workbook
    from pptx import Presentation
    from pptx.chart.data import CategoryChartData
    from pptx.enum.chart import XL_CHART_TYPE
    from pptx.util import Inches

    doc = Document()
    doc.add_paragraph(
        "对比华为2023与2024年人民币销售收入（百万元）。检查演示文稿与工作簿数值是否一致，在工作表「收入」读取 D260 的差额公式，按原公式计算差额。"
    )
    doc.save(folder / "note.docx")
    book = Workbook()
    book.active.title = "收入"
    book.active.append([2023, 2024])
    book.active.append([704174, 862072])
    book.active["D260"] = "=B2-A2"
    book.save(folder / "data.xlsx")
    slides = Presentation()
    slide = slides.slides.add_slide(slides.slide_layouts[6])
    data = CategoryChartData()
    data.categories = ["2023", "2024"]
    data.add_series("销售收入（人民币百万元）", [704174, 862072])
    slide.shapes.add_chart(XL_CHART_TYPE.COLUMN_CLUSTERED, 0, 0, Inches(6), Inches(4), data)
    slides.save(folder / "chart.pptx")


def test_chart_series(tmp_path):
    from app.engine.ingestion.service import parse_attachment_file

    _office_files(tmp_path)
    doc, _ = asyncio.run(parse_attachment_file(tmp_path / "chart.pptx", work_dir=tmp_path / "work", upload_dir=tmp_path))
    assert "2023 | 704174" in doc.blocks[0].text and "2024 | 862072" in doc.blocks[0].text


@pytest.mark.integration
@pytest.mark.parametrize("case", CASES)
def test_live_files(case, tmp_path, monkeypatch):
    if not os.getenv("MOSAIC_PUBLIC_FILES"):
        pytest.skip("需指定公开样本目录，样本会发往已配置的外部解析服务和模型")
    assert llm_config.provider == "deepseek"
    folder = Path(os.environ["MOSAIC_PUBLIC_FILES"])
    if case == "office":
        folder = tmp_path
        _office_files(folder)
    files, query, expected = CASES[case]
    monkeypatch.setattr(paths, "MATERIAL_ROOT", tmp_path / "workspace")
    monkeypatch.setattr(service, "CHAT_UPLOAD_ROOT", tmp_path / "uploads")
    monkeypatch.setattr(graph.runtime, "enabled", lambda: False)

    async def run():
        for name in files:
            upload = UploadFile(filename=name, file=io.BytesIO((folder / name).read_bytes()))
            await service.create_attachment(7, case, upload)
        refs = service.list_attachments(7, case)
        assert all(ref["status"] == "uploaded" for ref in refs)
        agent = graph.build_graph(InMemorySaver())
        data = dict(
            user_id="7",
            workspace="u7",
            task_id=case,
            requirement=query,
            messages=[HumanMessage(query)],
            attachments=refs,
            memory_enabled=False,
            kb_catalog=[],
            web_search_enabled=False,
        )
        config = {"configurable": {"thread_id": case}}
        start_request(case, query)
        answer = ""
        try:
            async with asyncio.timeout(150):
                async for event in stream_assistant(agent, data, config, case):
                    if event["type"] == "done":
                        answer = event["answer_content"]
            messages = (await agent.aget_state(config)).values["messages"]
            reads = [c["args"] for m in messages for c in getattr(m, "tool_calls", []) if c["name"] == "attachment_read"]
            print(case, reads, answer[:500])
            assert {r["attachment_id"] for r in refs} <= {c.get("attachment_id") for c in reads}
            assert all(r["status"] == "ready" for r in service.list_attachments(7, case))
            if case == "office":
                assert len(reads) <= 10, "已经定位目标公式，仍重复扫描表格"
                assert any(
                    m.type == "tool" and m.name == "attachment_read" and "D260: =B2-A2" in m.content
                    for m in messages
                )
            assert all(part in answer.replace(",", "").replace("，", "") for part in expected)
        finally:
            end_request()

    asyncio.run(run())
