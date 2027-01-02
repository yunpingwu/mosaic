"""显式启用后请求 DeepSeek。检索、网页和附件均为合成数据，记忆关闭。"""

import asyncio
import json
import os
import time

import pytest
from langchain_core.messages import HumanMessage
from langgraph.checkpoint.memory import InMemorySaver

from app.engine.assistant import graph
from app.engine.assistant.events import stream_assistant
from app.engine.assistant.search import retrieval
from app.engine.assistant.tools import policy
from app.engine.assistant.tools.implementations import web
from app.engine.assistant.workspace import paths
from app.engine.config import deepseek_config, llm_config
from app.engine.ingestion.ir import DocumentBuilder, write_ir
from app.engine.trace import end_request, start_request
from app.engine.trace.entities import LLMStep
from app.engine.trace.llm_usage import get_handler

CASES = {
    "quoted_web": ("把「查官网公告」原样输出，不要查资料。", ["查官网公告"], []),
    "mixed_sources": (
        "从甲库查青桥库容，另查官网公告确认星港展厅周几开放。给出片段 ID 和公告网址。",
        ["37", "ch_aaaa1111", "周三", "https://example.org/news"], ["knowledge_search", "web_search"],
    ),
    "simple_qa": ("二加二等于几？只回数字。", ["4"], []),
    "kb_answer": ("据甲库，虚构的青桥库容是多少？标片段 ID。", ["37", "ch_aaaa1111"], ["knowledge_search"]),
    "multi_kb": (
        "按甲库和乙库分别列出青桥和石桥库容，给出合计，每项标片段 ID。",
        ["37", "52", "89", "ch_aaaa1111", "ch_bbbb2222"],
        ["knowledge_search"],
    ),
    "plan_task": ("先写入草稿 scratch/plan.txt，内容仅为 Q72，再读回确认，回复读到的内容。", ["Q72"], ["write_file", "read_file"]),
    "web_research": ("搜索虚构的星港展厅周几开放？列出公告网址。", ["周三", "https://example.org/news"], ["web_search"]),
    "attachment_read": ("读取本轮报告附件，给出本期金额和页码。", ["246", "1"], ["attachment_read"]),
}


@pytest.mark.integration
@pytest.mark.parametrize("case", CASES)
def test_live_baseline(case, monkeypatch, tmp_path):
    if os.getenv("MOSAIC_LIVE_BASELINE") != "1":
        pytest.skip("需显式开启外部模型对照")
    if llm_config.provider != "deepseek" or not deepseek_config.api_key:
        pytest.skip("未配置 DeepSeek")
    assert deepseek_config.base_url.rstrip("/") in {"https://api.deepseek.com", "https://api.deepseek.com/v1"}
    query, expected, required = CASES[case]
    catalog = [dict(kb_id=k, name=name, collection_name=k, document_count=1) for k, name in zip("ab", ["甲库", "乙库"], strict=True)]
    builder = DocumentBuilder(doc_id="d", source_path="报告.pdf", source_type="pdf", title="报告")
    builder.paragraph("本期金额为 246 元。", page_idx=0)
    path = write_ir(builder.build(), tmp_path / "ir.json")
    ref = dict(attachment_id="att_0123456789abcdef", filename="报告.pdf", status="ready", kind="pdf", ir_path=str(path))
    data = dict(
        user_id="test",
        workspace="test",
        task_id=case,
        requirement=query,
        messages=[HumanMessage(query)],
        kb_catalog=catalog,
        attachments=[ref] if case == "attachment_read" else [],
        memory_enabled=False,
    )

    async def embed(texts):
        return {"dense": [[1.0]]}

    async def search(collection, *args, **kwargs):
        cid, text = {"a": ("ch_aaaa1111", "青桥库容 37 升。"), "b": ("ch_bbbb2222", "石桥库容 52 升。")}[collection]
        return [{"id": cid, "entity": {"text": text}}]

    async def rank(query, hits, k):
        return hits[:k]

    async def pages(query, count=None):
        return [dict(title="星港展厅公告", url="https://example.org/news", content="每周三开放。")]

    allowed = {"knowledge_list", "knowledge_search", "attachment_list", "attachment_read", "web_search", "write_file", "read_file", "list_files"}
    original = policy.ToolPolicy.denials

    def denials(self, state):
        return original(self, state) | {name: "本次评测未启用" for name in policy.TOOL_REGISTRY if name not in allowed}

    monkeypatch.setattr(policy.ToolPolicy, "denials", denials)
    monkeypatch.setattr(paths, "MATERIAL_ROOT", tmp_path)
    monkeypatch.setattr(graph.runtime, "enabled", lambda: False)
    monkeypatch.setattr(policy.embedding_config, "api_key", "fixture")
    monkeypatch.setattr(policy.milvus_config, "uri", "fixture")
    monkeypatch.setattr(policy.web_search_config, "enabled", True)
    monkeypatch.setattr(web, "_search_web", pages)
    monkeypatch.setattr(retrieval, "agenerate_embeddings", embed)
    monkeypatch.setattr(retrieval, "search_by_query_in_collection", search)
    monkeypatch.setattr(retrieval, "search_hybrid_in_collection", search)
    monkeypatch.setattr(retrieval, "arerank_hits", rank)

    async def run():
        agent = graph.build_graph(InMemorySaver())
        config = {"configurable": {"thread_id": case}}
        start_request(case, query)
        start = time.monotonic()
        tools, answer, first = [], "", None
        try:
            async with asyncio.timeout(55):
                async for event in stream_assistant(agent, data, config, case):
                    if first is None and event["type"] in {"thought", "token", "tool"}:
                        first = round(time.monotonic() - start, 2)
                    if event["type"] == "tool":
                        tools.append(event["name"])
                    if event["type"] == "done":
                        answer = event.get("answer_content", "")
            messages = (await agent.aget_state(config)).values["messages"]
            searches = [call["args"] for m in messages for call in getattr(m, "tool_calls", []) if call["name"] == "knowledge_search"]
            print("SEARCHES", json.dumps(searches, ensure_ascii=False))
            refs = {c["id"]: c["kb_id"] for m in messages if m.type == "tool" for c in (m.artifact or {}).get("citations", [])}
            if case in {"kb_answer", "multi_kb", "mixed_sources"}:
                assert refs.get("ch_aaaa1111") == "a"
            if case == "multi_kb":
                assert refs.get("ch_bbbb2222") == "b"
            return tools, answer
        finally:
            calls = [step for step in get_handler().steps if isinstance(step, LLMStep)]
            totals = {}
            for key in ("in", "out", "cached"):
                counts = [(step.tokens or {}).get(key) for step in calls]
                totals[key] = sum(counts) if counts and None not in counts else None
            print(
                "BASELINE",
                json.dumps(
                    dict(
                        case=case,
                        model=deepseek_config.model,
                        calls=len(calls),
                        tools=tools,
                        first=first,
                        seconds=round(time.monotonic() - start, 2),
                        **totals,
                    )
                ),
            )
            end_request()

    tools, answer = asyncio.run(run())
    assert all(fragment in answer for fragment in expected), answer
    assert all(name in tools for name in required)
    if case == "simple_qa":
        assert not tools and answer.strip() == "4"
    if case == "quoted_web":
        assert not tools
    if case == "web_research":
        assert not any(name.startswith("knowledge_") for name in tools)
    if case == "multi_kb":
        assert tools.count("knowledge_search") <= 2, "两库的合成证据都已给全，不应再交叉重复查询"
    if case == "plan_task":
        assert tools.index("write_file") < tools.index("read_file")
        assert (tmp_path / "test" / case / "scratch/plan.txt").read_text().strip() == "Q72"
