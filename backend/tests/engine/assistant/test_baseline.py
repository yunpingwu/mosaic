"""离线回放。固定模型输出与外部数据，验证工具、状态和回执，不评价真实模型选路。"""

import asyncio

import pytest
from langchain_core.messages import AIMessage, HumanMessage, ToolMessage
from langgraph.checkpoint.memory import InMemorySaver
from langgraph.types import Command

from app.engine.assistant import graph
from app.engine.assistant.middleware import compaction, completion
from app.engine.assistant.search import retrieval
from app.engine.assistant.tools import policy
from app.engine.assistant.tools.implementations import web
from app.engine.ingestion.ir import DocumentBuilder, write_ir


def call(name, **args):
    return AIMessage(content="", tool_calls=[dict(name=name, args=args, id=name)])


def state(query, **kwargs):
    return dict(user_id="u", workspace="test", task_id="demo", requirement=query, messages=[HumanMessage(query)], **kwargs)


@pytest.fixture(autouse=True)
def offline(monkeypatch):
    async def allow(*args):
        return completion.StopDecision(allow=True, reason="")

    monkeypatch.setattr(completion, "check_completion", allow)


def replay(scripted, data, *calls):
    model = scripted(*calls, AIMessage("结束"))
    result = asyncio.run(graph.build_graph().ainvoke(data))
    tools = [m for m in result["messages"] if isinstance(m, ToolMessage)]
    assert [m.name for m in tools] == [m.tool_calls[0]["name"] for m in calls]
    assert len(model.history) == len(calls) + 1
    assert all(t.name in model.seen[i] and t.status == "success" for i, t in enumerate(tools))
    return tools


def test_simple_qa(scripted):
    assert replay(scripted, state("二加二等于几？")) == []


@pytest.mark.parametrize("scope", ["a", "all"], ids=["kb_answer", "multi_kb"])
def test_knowledge(scripted, monkeypatch, scope):
    catalog = [dict(name=k, kb_id=k, collection_name=k, document_count=1) for k in "ab"]
    monkeypatch.setattr(policy.embedding_config, "api_key", "offline")
    monkeypatch.setattr(policy.milvus_config, "uri", "offline")

    async def embed(texts):
        return {"dense": [[1.0]]}

    async def search(collection, *args, **kwargs):
        return [{"id": "doc_" + collection, "entity": {"text": collection + "号资料"}}]

    async def rank(query, hits, k):
        return hits[:k]

    monkeypatch.setattr(retrieval, "agenerate_embeddings", embed)
    monkeypatch.setattr(retrieval, "search_by_query_in_collection", search)
    monkeypatch.setattr(retrieval, "search_hybrid_in_collection", search)
    monkeypatch.setattr(retrieval, "arerank_hits", rank)
    data = state("查阅资料", kb_catalog=catalog)
    (tool,) = replay(scripted, data, call("knowledge_search", kb_id=scope, query="资料"))
    refs = tool.artifact["citations"]
    assert [(r["kb_id"], r["chunk_id"]) for r in refs] == [(k, "doc_" + k) for k in ("a" if scope == "a" else "ab")]


def test_plan_task(scripted, tmp_path):
    path = "scratch/plan.txt"
    tools = replay(scripted, state("把计划记入草稿并读回"), call("write_file", filename=path, content="第一步"), call("read_file", filename=path))
    assert "第一步" in tools[-1].content
    assert (tmp_path / "test/demo" / path).read_text() == "第一步"


def test_web_research(scripted, monkeypatch):
    async def pages(query):
        return [dict(title="公告", url="https://example.org/news", content="周一开放")]

    monkeypatch.setattr(web, "_search_web", pages)
    monkeypatch.setattr(policy.deepseek_config, "api_key", "offline")
    monkeypatch.setattr(policy.web_search_config, "enabled", True)
    (tool,) = replay(scripted, state("查开放时间"), call("web_search", query="开放时间"))
    assert "周一开放" in tool.content and "https://example.org/news" in tool.content


def test_attachment_read(scripted, tmp_path):
    builder = DocumentBuilder(doc_id="d", source_path="a.pdf", source_type="pdf", title="报告")
    builder.paragraph("本期金额 42", page_idx=0)
    path = write_ir(builder.build(), tmp_path / "ir.json")
    ref = dict(attachment_id="att_0123456789abcdef", filename="a.pdf", kind="pdf", status="ready", ir_path=str(path))
    (tool,) = replay(scripted, state("查本期金额", attachments=[ref]), call("attachment_read", attachment_id=ref["attachment_id"]))
    assert "本期金额 42" in tool.content and "p1" in tool.content


@pytest.mark.parametrize("decision", ["approve", "reject"])
def test_review(scripted, tmp_path, decision):
    target = tmp_path / "test/demo/artifacts/result.txt"
    target.parent.mkdir(parents=True)
    target.write_text("A")
    scripted(call("append_file", filename="artifacts/result.txt", content="B"), AIMessage("结束"))

    async def run():
        agent = graph.build_graph(InMemorySaver())
        config = {"configurable": {"thread_id": "review"}}
        paused = await agent.ainvoke(state("追加 B"), config)
        assert target.read_text() == "A"
        (intr,) = paused["__interrupt__"]
        result = await agent.ainvoke(Command(resume={intr.id: {"decisions": [{"type": decision}]}}), config)
        assert not result.get("__interrupt__")

    asyncio.run(run())
    assert target.read_text() == ("AB" if decision == "approve" else "A")


def test_long_context(scripted):
    model = scripted(*(AIMessage("旧轮摘要") for _ in range(4)))
    mw = compaction.HistoryCompactionMiddleware(llm=model, context_window=20000, keep_turns=2)
    pair = [call("list_files"), ToolMessage("清单", name="list_files", tool_call_id="list_files")]
    messages = [HumanMessage("旧问题"), AIMessage("旧" * 30000), HumanMessage("文件"), *pair, AIMessage("答"), HumanMessage("最新要求")]
    for i, message in enumerate(messages):
        message.id = str(i)
    update = asyncio.run(mw.abefore_agent({"messages": messages}, None))
    view = compaction.view_messages(messages + update["messages"], update["compacted_upto"])
    assert view[-1].content == "最新要求" and view[2:4] == pair
    assert "旧轮摘要" in view[0].content
