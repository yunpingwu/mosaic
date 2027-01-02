"""仅在显式开启时，用合成附件验证真实模型、Docker 和两次审批。"""

import asyncio
import io
import os

import pytest
from fastapi import UploadFile
from langchain_core.messages import HumanMessage
from langgraph.checkpoint.memory import InMemorySaver
from langgraph.types import Command
from openpyxl import load_workbook

from app.engine.assistant import graph
from app.engine.assistant.workspace import paths
from app.engine.config import llm_config
from app.engine.core import paths as core_paths
from app.engine.trace import end_request, start_request
from app.web.services.attachments import service


@pytest.mark.integration
def test_live_outputs(tmp_path, monkeypatch):
    if os.getenv("MOSAIC_LIVE_OUTPUTS") != "1":
        pytest.skip("需显式授权真实模型及临时工作区内的脚本和发布审批")
    assert llm_config.provider == "deepseek" and graph.runtime.enabled()
    monkeypatch.setattr(paths, "MATERIAL_ROOT", tmp_path / "workspace")
    for module in (service, core_paths):
        monkeypatch.setattr(module, "CHAT_UPLOAD_ROOT", tmp_path / "uploads")
    case = "outputs"
    query = "用 Python 直接读取附件原件，制作 total.xlsx。首张表 A1 为金额，A2 和 A3 按原顺序写入金额数值，A4 写 SUM 求和公式。核对并告诉我合计。"

    async def run():
        upload = UploadFile(filename="source.csv", file=io.BytesIO(b"amount\n19\n23\n"))
        await service.create_attachment(7, case, upload)
        refs = service.list_attachments(7, case)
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
        approvals = []
        start_request(case, query)
        try:
            async with asyncio.timeout(240):
                result = await agent.ainvoke(data, config)
                while result.get("__interrupt__"):
                    actions = result["__interrupt__"][0].value["action_requests"]
                    assert len(actions) == 1 and len(approvals) < 5
                    name, args = actions[0]["name"], actions[0]["args"]
                    if name == "run_python":
                        assert args.get("attachment_ids") == [refs[0]["attachment_id"]]
                        assert not args.get("inputs") and not args.get("images")
                        assert not args.get("outputs") or args["outputs"] == ["total.xlsx"]
                    else:
                        assert name == "publish_python"
                        assert [item["target"] for item in args["files"]] == ["artifacts/total.xlsx"]
                    approvals.append(name)
                    result = await agent.ainvoke(Command(resume={"decisions": [{"type": "approve"}]}), config)
            answer = result["messages"][-1].text
            for message in result["messages"]:
                if message.type == "tool" and message.name == "run_python":
                    print(message.status, message.text[-400:])
            print(approvals, answer[:300])
            assert approvals[-2:] == ["run_python", "publish_python"]
            assert "42" in answer
            book = load_workbook(paths.task_root("u7", case) / "artifacts/total.xlsx")
            assert [cell.value for cell in book.active["A"][:4]] == ["金额", 19, 23, "=SUM(A2:A3)"]
        finally:
            end_request()

    asyncio.run(run())
