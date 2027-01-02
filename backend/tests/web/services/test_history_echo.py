"""test_history_echo.py — /history 回显读 artifact：state 里被回收成占位的检索结果，前端仍展示原文。

工具消息在轮首被回收时只换 ``content``，原文留在 ``artifact``（随 checkpoint 落库、不进模型请求）。
回显若直接读 ``content``，用户刷新后看到的就是那句回收占位——故 ``/history`` 优先取 artifact。
"""

import asyncio
from types import SimpleNamespace

from langchain_core.messages import AIMessage, HumanMessage, ToolMessage

from app.engine.assistant.search import rendering as search
from app.web.services import assistant as svc
from app.web.services.assistant import read_models

# artifact 由生产方的构造器产出：键名改了，回显会静默回退成 state 里那句回收占位
_HITS = [
    {
        "id": "c1",
        "entity": {
            "id": "c1",
            "chapter": "第3章",
            "section": "3.1",
            "block_type": "text",
            "text": "指针变量存放的是地址……",
        },
    }
]
_ORIGINAL = search.format_hits(_HITS)
_STUBBED = "（上一轮检索原文已回收：内容已用于当时的回答，需要依据时请重新检索）"


def test_history_shows_original_text_from_artifact() -> None:
    """降级过的那条：时间线里给前端的仍是原文，不是那行内部记录。"""
    messages = [
        HumanMessage(content="指针的用途"),
        AIMessage(content="", tool_calls=[{"name": "search_textbook", "args": {}, "id": "call_1"}]),
        ToolMessage(
            content=_STUBBED,
            tool_call_id="call_1",
            name="search_textbook",
            artifact=search.build_artifact("kb_1", "C语言程序设计", "指针的用途", _HITS, _ORIGINAL),
        ),
        AIMessage(content="指针用于间接访问……"),
    ]
    items = svc.build_history(messages)

    assert [i["role"] for i in items] == ["user", "assistant"]
    assert items[1]["steps"][-1] == {"type": "tool", "name": "search_textbook", "content": _ORIGINAL, "outcome": "success"}


def test_history_attaches_citations_to_assistant_message() -> None:
    """引用卡片随 artifact 落库：刷新历史后仍能按编号回显来源，而不是只留正文。"""
    messages = [
        HumanMessage(content="指针的用途"),
        AIMessage(content="", tool_calls=[{"name": "knowledge_search", "args": {}, "id": "call_1"}]),
        ToolMessage(
            content=_STUBBED,
            tool_call_id="call_1",
            name="knowledge_search",
            artifact=search.build_artifact("kb_1", "C语言程序设计", "指针的用途", _HITS, _ORIGINAL),
        ),
        AIMessage(content="指针用于间接访问……"),
    ]

    items = svc.build_history(messages)

    citations = items[-1]["citations"]
    assert [citation["id"] for citation in citations] == ["c1"]
    assert citations[0]["kb_name"] == "C语言程序设计"
    assert citations[0]["location"] == "第3章 > 3.1"


def test_history_does_not_leak_previous_turn_citations() -> None:
    """上一轮的工具 artifact 不能挂到本轮回答上：每遇到最终回答就清空待挂引用。"""
    messages = [
        HumanMessage(content="第一问"),
        ToolMessage(
            content="旧检索",
            tool_call_id="old",
            name="knowledge_search",
            artifact={"citations": [{"id": "ch_old", "kind": "kb", "snippet": "旧来源"}]},
        ),
        AIMessage(content="第一答"),
        HumanMessage(content="第二问"),
        AIMessage(content="第二答"),
    ]

    items = svc.build_history(messages)

    assert items[1]["citations"] and items[1]["citations"][0]["id"] == "ch_old"
    assert items[3]["citations"] == [], "上一轮引用串到本轮回答上了"


def test_history_does_not_leak_steps_across_user_boundary() -> None:
    """上一轮停在中断、没有最终回答时，它的工具步骤不能算到下一轮回答上。"""
    messages = [
        HumanMessage(content="第一问"),
        AIMessage(content="", tool_calls=[{"name": "knowledge_search", "args": {}, "id": "call_1"}]),
        ToolMessage(
            content="旧检索",
            tool_call_id="call_1",
            name="knowledge_search",
            artifact={"content": "旧检索原文", "citations": [{"id": "ch_old", "kind": "kb"}]},
        ),
        HumanMessage(content="第二问"),
        AIMessage(content="第二答"),
    ]

    items = svc.build_history(messages)

    assert items[-1] == {
        "role": "assistant",
        "content": "第二答",
        "steps": [],
        "citations": [],
        "artifacts": [],
    }


def test_history_attaches_turn_artifacts_to_assistant_message() -> None:
    """本轮产物引用随最终回答回显：写文件工具取 tool_calls 路径，内部目录不算产物。"""
    messages = [
        HumanMessage(content="生成报告"),
        AIMessage(
            content="",
            tool_calls=[
                {"name": "write_file", "args": {"filename": "artifacts/报告.md"}, "id": "w1"},
                {"name": "write_file", "args": {"filename": "scratch/笔记.md"}, "id": "w2"},
                {"name": "document_create", "args": {}, "id": "d1"},
            ],
        ),
        ToolMessage(content="已写入", tool_call_id="w1", name="write_file"),
        ToolMessage(content="已写入", tool_call_id="w2", name="write_file"),
        ToolMessage(
            content="已生成 DOCX",
            tool_call_id="d1",
            name="document_create",
            artifact={"type": "artifact", "rel_path": "报告.docx", "filename": "报告.docx", "format": "docx"},
        ),
        AIMessage(content="做好了"),
    ]

    items = svc.build_history(messages)

    assert items[-1]["artifacts"] == [
        {"filename": "报告.md", "rel_path": "artifacts/报告.md", "format": "md"},
        {"filename": "报告.docx", "rel_path": "报告.docx", "format": "docx"},
    ]


def test_history_artifacts_do_not_leak_across_turns() -> None:
    """上一轮的产物不能挂到本轮回答上：遇到新用户消息就清空待挂列表。"""
    messages = [
        HumanMessage(content="第一问"),
        AIMessage(content="", tool_calls=[{"name": "write_file", "args": {"filename": "旧.md"}, "id": "w1"}]),
        ToolMessage(content="已写入", tool_call_id="w1", name="write_file"),
        AIMessage(content="第一答"),
        HumanMessage(content="第二问"),
        AIMessage(content="第二答"),
    ]

    items = svc.build_history(messages)

    assert items[1]["artifacts"] == [{"filename": "旧.md", "rel_path": "旧.md", "format": "md"}]
    assert items[3]["artifacts"] == []


def test_history_falls_back_to_content_without_artifact() -> None:
    """没有 artifact 的工具（小体积输出、失败路径）照旧显示 content。"""
    messages = [
        HumanMessage(content="有哪些章"),
        AIMessage(content="", tool_calls=[{"name": "list_chapters", "args": {}, "id": "call_2"}]),
        ToolMessage(content="第1章 概述\n第3章 指针", tool_call_id="call_2", name="list_chapters"),
        AIMessage(content="共 2 章"),
    ]
    items = svc.build_history(messages)

    assert items[-1]["steps"][-1]["content"] == "第1章 概述\n第3章 指针"


def _summary_recap() -> HumanMessage:
    """会话压缩注入的整篇回顾（打标成 HumanMessage + lc_source=summarization）。"""
    return HumanMessage(
        content="## 会话目标\n复习 Cache 的三种映射方式",
        additional_kwargs={"lc_source": "summarization"},
    )


def test_history_hides_summarization_recap() -> None:
    """压缩注入的回顾不进回显：它是 HumanMessage，不挡就会冒充成用户说过的话。

    回显侧唯一挡它的地方就是这里的 lc_source 判据；被压掉的历史照旧回显（压缩只裁模型视图）。
    """
    items = svc.build_history([_summary_recap(), HumanMessage(content="再讲讲组相联"), AIMessage(content="组相联…")])

    assert [i["role"] for i in items] == ["user", "assistant"], "摘要那条被当成用户消息展示出来了"
    assert items[0]["content"] == "再讲讲组相联"


def test_history_defers_offloaded_full_path(tmp_path) -> None:
    """历史只显示预览，全文按当前会话的相对路径分页读取。"""
    full = tmp_path / "tool_results/tool.md"
    full.parent.mkdir()
    full.write_text("完整检索原文" * 100, encoding="utf-8")
    messages = [
        HumanMessage(content="查资料"),
        AIMessage(content="", tool_calls=[{"name": "knowledge_search", "args": {}, "id": "c1"}]),
        ToolMessage(
            content="预览",
            tool_call_id="c1",
            name="knowledge_search",
            artifact={"content": "预览", "full_path": "/old/session/tool_results/tool.md", "offloaded": True},
        ),
        AIMessage(content="回答"),
    ]

    step = svc.build_history(messages)[-1]["steps"][-1]
    assert step["content"] == "预览" and "full_path" not in step
    page = read_models._result_page(messages, tmp_path, step["result_id"], 0, 50)
    assert page["next_offset"] == 50
    rest = read_models._result_page(messages, tmp_path, step["result_id"], 50, 1000)
    assert rest["next_offset"] is None
    assert page["content"] + rest["content"] == full.read_text(encoding="utf-8")


def test_history_merges_archived_messages(monkeypatch) -> None:
    """state 里被归档移走的历史，回显时从归档补在前面。"""
    archived = [
        HumanMessage(id="h1", content="归档里的旧问题"),
        AIMessage(id="a1", content="归档里的旧回答"),
    ]

    class _Graph:
        async def aget_state(self, _config: dict) -> SimpleNamespace:
            return SimpleNamespace(
                values={
                    "kb_name": "T",
                    "messages": [
                        HumanMessage(id="h2", content="当前问题"),
                        AIMessage(id="a2", content="当前回答"),
                    ],
                }
            )

    monkeypatch.setattr(read_models.thread_archive, "load_messages", lambda _u, _s: archived)
    monkeypatch.setattr(read_models, "get_graph", lambda: _Graph())

    result = asyncio.run(svc.history("s1", user_id=1))

    assert [item["role"] for item in result["messages"]] == ["user", "assistant", "user", "assistant"]
    assert result["messages"][0]["content"] == "归档里的旧问题"
    assert result["messages"][-1]["content"] == "当前回答"


def test_sessions_skip_summarization_recap(monkeypatch) -> None:
    """会话列表的计数与「最后问题」同样排除摘要回顾：否则计数虚高、列表摘要串味。"""

    async def _list_threads(_prefix: str, _limit: int = 50) -> list[dict]:
        return [{"thread_id": "1:s1", "updated_at": "2026-10-16T00:00:00"}]

    class _Graph:
        async def aget_state(self, _config: dict) -> SimpleNamespace:
            messages = [
                _summary_recap(),
                HumanMessage(content="第一问"),
                AIMessage(content="答一"),
                HumanMessage(content="第二问"),
                AIMessage(content="答二"),
            ]
            return SimpleNamespace(
                values={"kb_name": "T", "messages": messages},
                created_at="2026-10-16T00:00:00",
            )

    # 会话列表只读 checkpoint 与 PostgreSQL 的 thread 名单，两处都换成假件（不起服务、不连库）
    monkeypatch.setattr(read_models, "list_threads", _list_threads)
    monkeypatch.setattr(svc.lifecycle, "assistant_graph", _Graph())

    items = asyncio.run(svc.sessions(user_id=1))

    assert items[0]["message_count"] == 4, "摘要那条被算进条目数了"
    assert items[0]["last_question"] == "第二问"
    assert items[0]["title"] == "第一问"
    assert items[0]["kb_name"] == "T"
    assert items[0]["updated_at"] == "2026-10-16T00:00:00"


def test_tool_page_requires_session_membership_and_rejects_symlink(tmp_path):
    import pytest

    from app.engine.assistant.turns.tool_results import result_view
    from app.web.exceptions.assistant import ArtifactNotFound

    inline = ToolMessage(content="文😀" * 3000, name="web_fetch", tool_call_id="c")
    key = result_view(inline)["result_id"]
    assert read_models._result_page([inline], tmp_path, key, 1, 3) == {"content": "😀文😀", "next_offset": 4}
    with pytest.raises(ArtifactNotFound):
        read_models._result_page([], tmp_path, key, 0, 10)
    link = tmp_path / "tool_results/test.md"
    link.parent.mkdir()
    secret = tmp_path / "other.txt"
    secret.write_text("其他文件")
    link.symlink_to(secret)
    external = inline.model_copy(update={"artifact": {"full_path": "tool_results/test.md"}})
    with pytest.raises(ArtifactNotFound):
        read_models._result_page([external], tmp_path, result_view(external)["result_id"], 0, 10)
