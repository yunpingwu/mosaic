"""历史工具原文降级测试：往轮工具原文在模型视图里换成一句回收占位。

钉住：只换 content 不删消息；原文留在 artifact 供回显；仅处理注册为可恢复且有足够大原文的结果。
"""

from langchain_core.messages import AIMessage, HumanMessage, ToolMessage

from app.engine.assistant.context.builder import ContextBuilder
from app.engine.assistant.middleware.compaction import view_messages
from app.engine.assistant.search import rendering as search
from app.engine.core.message_sources import SUMMARY_SOURCE

# fixture 由生产方自己的构造器产出（不手写键名）：build_artifact 改了键，这边的降级会静默失效
# ——`compact_reply` 对取不到干净原文的 artifact 是直接跳过的，只有共用真源才抓得到这种断链。
# 正文体量要盖过 _MIN_DEMOTE_CHARS：回收判据按体积算，小结果本来就不该被回收（另有用例钉）
_HITS = [
    {"id": "c1", "entity": {"id": "c1", "chapter": "第3章", "section": "3.1", "block_type": "text",
                            "text": "指针是核心概念。" * 400}},
    {"id": "c2", "entity": {"id": "c2", "chapter": "第3章", "section": "3.2", "block_type": "text",
                            "text": "数组是相同类型元素的集合。"}},
]
_ART = search.build_artifact("kb_1", "C语言程序设计", "指针的用途", _HITS, search.format_hits(_HITS))


def _changes(messages, bookmark=None):
    history = view_messages(messages, bookmark)
    view = ContextBuilder().build(history)
    return [new for old, new in zip(history, view, strict=True) if old != new]


def _tm(msg_id: str, tool_call_id: str, artifact: dict | None, name: str = "knowledge_search") -> ToolMessage:
    """造一条检索工具消息：content 为原文，artifact 为随消息落库的副本。"""
    return ToolMessage(
        id=msg_id,
        tool_call_id=tool_call_id,
        name=name,
        content=(artifact or {}).get("content", "网页摘要内容"),
        artifact=artifact,
    )


def _turn(prefix: str) -> list:
    """造一整轮：提问 → 工具调用 → 工具结果 → 回答。"""
    return [
        HumanMessage(id=f"{prefix}h", content=f"{prefix} 问题"),
        AIMessage(
            id=f"{prefix}a",
            content="",
            tool_calls=[{"name": "knowledge_search", "args": {"query": "x"}, "id": f"{prefix}tc", "type": "tool_call"}],
        ),
        _tm(f"{prefix}t", f"{prefix}tc", dict(_ART)),
        AIMessage(id=f"{prefix}r", content=f"{prefix} 回答"),
    ]


def test_demote_replaces_used_search_result_with_placeholder() -> None:
    """上一轮那条检索结果只剩一句回收占位：说明失忆与重新取用的出口，不复述原文。"""
    messages = [*_turn("t1"), HumanMessage(id="t2h", content="再讲讲第二个例子")]

    updates = _changes(messages)

    assert len(updates) == 1
    demoted = updates[0]
    assert demoted.content != _ART["content"], "原文没被换掉"
    assert "\n" not in demoted.content, f"占位应只有一行：{demoted.content!r}"
    assert len(demoted.content) < 200
    assert "已回收" in demoted.content and "重新取用" in demoted.content
    assert "指针是核心概念" not in demoted.content, "正文不该混进占位"


def test_demote_keeps_current_turn_results_intact() -> None:
    """本轮的检索结果必须原样全文：模型正要靠它写回答，此刻降级等于让它无据可答。

    本轮 = 最后一条 HumanMessage 之后的消息。每次模型请求都需要防止
    「resume 回中断点时本轮已查出结果、又被当成往轮抹掉」。
    """
    messages = [*_turn("t1"), HumanMessage(id="t2h", content="新问题"), *_turn("t2")[1:]]

    updates = _changes(messages)

    assert [m.id for m in updates] == ["t1t"], f"本轮结果不该动: {[m.id for m in updates]}"


def test_demote_preserves_pairing_and_position() -> None:
    """降级只换 content：同 id、同 tool_call_id、同 name，位置不前移——配对破了接口直接报错。"""
    messages = [*_turn("t1"), *_turn("t2"), HumanMessage(id="t3h", content="新问题")]

    demoted = _changes(messages)[0]

    assert demoted.id == "t1t" and demoted.tool_call_id == "t1tc" and demoted.name == "knowledge_search"
    assert demoted.type == "tool"
    # 原文没丢：回显与审计从 artifact 取
    assert demoted.artifact["content"] == _ART["content"]
    assert [c["id"] for c in demoted.artifact["chunks"]] == ["c1", "c2"]


def test_demote_is_idempotent() -> None:
    """写回 state 后再跑一次应零更新：每条消息一生只改一次，resume 重入也不二改。"""
    messages = [*_turn("t1"), *_turn("t2"), HumanMessage(id="t3h", content="新问题")]

    updates = _changes(messages)
    by_id = {u.id: u for u in updates}
    merged = [by_id.get(m.id, m) for m in messages]

    assert _changes(merged) == []
    assert by_id["t1t"].artifact["content"] == _ART["content"], "降级后原文仍随 artifact 留在 state"


def test_demote_registered_web_search() -> None:
    big_artifact = {"content": "网页正文" * 600, "results": [{"title": "t", "url": "u"}]}
    messages = [
        HumanMessage(id="t1h", content="问题"),
        AIMessage(id="t1a", content="", tool_calls=[{"name": "web_search", "args": {"query": "x"}, "id": "tc0", "type": "tool_call"}]),
        _tm("t0", "tc0", big_artifact, name="web_search"),
        HumanMessage(id="t2h", content="新问题"),
    ]

    updates = _changes(messages)

    assert [m.id for m in updates] == ["t0"], "带大 artifact 的非检索工具同样该回收"


def test_demote_skips_small_or_unrecoverable_results() -> None:
    """两类不回收：体积没到线（重取一次的工具往返比它占的上下文更贵）、也没有干净原文可回显。

    小型检索回执和无结构化原文的目录可继续保留。
    没有 artifact 的消息一旦被换掉占位，回显就永远拿不回原文（``/history`` 只剩占位）。
    """
    messages = [
        HumanMessage(id="t1h", content="问题"),
        AIMessage(id="t1a", content="", tool_calls=[{"name": "knowledge_search", "args": {}, "id": "tc0", "type": "tool_call"}]),
        _tm("small", "tc0", {"content": "短页面" * 100}, name="knowledge_search"),  # 500 字符，未到线
        AIMessage(id="t1b", content="", tool_calls=[{"name": "list_chapters", "args": {}, "id": "tc1", "type": "tool_call"}]),
        ToolMessage(id="noart", tool_call_id="tc1", name="list_chapters", content="第1章 概述\n" * 400),  # 大但无 artifact
        HumanMessage(id="t2h", content="新问题"),
    ]

    assert _changes(messages) == []


def test_demote_skips_messages_below_compaction_bookmark() -> None:
    """水位线之下的消息不再回收：它们早就不进模型视图（压缩已把它们移出请求），
    模型视图不再包含相应消息。"""
    messages = [*_turn("t1"), *_turn("t2"), *_turn("t3"), HumanMessage(id="t4h", content="新问题")]

    # 水位线落在 t2 的工具结果上 → t1/t2 的工具消息都在线之下，只剩 t3 该回收
    updates = _changes(messages, bookmark="t2t")

    assert [m.id for m in updates] == ["t3t"]


def test_projection_keeps_state_intact() -> None:
    messages = [*_turn("t1"), *_turn("t2"), HumanMessage(id="t3h", content="新问题")]
    view = ContextBuilder().build(messages)
    assert messages[2].content == messages[6].content == _ART["content"]
    assert view[2].content == view[6].content != messages[2].content


def test_first_turn_has_nothing_to_demote() -> None:
    """首轮没有历史轮：一律放行全文，不该产生任何 state 更新。"""
    messages = [*_turn("t1"), HumanMessage(id="t1h2", content="追问")]
    # 首条 Human 之前没有任何消息，本轮检索结果全部在「最后一条 Human 之后」

    assert _changes([*messages[:-1]]) == []


def test_summary_after_current_results_is_not_a_new_user_turn() -> None:
    summary = HumanMessage(content="回顾", additional_kwargs={"lc_source": SUMMARY_SOURCE})
    updates = _changes([*_turn("t1"), *_turn("t2"), summary])
    assert [m.id for m in updates] == ["t1t"]


def test_cited_excerpt_only_from_matching_turn():
    first = _turn("first")
    first[2].artifact["citations"] = [
        {"id":"ch_a","kb_name":"资料","location":"第三节","snippet":"需要保留的证据"},
        {"id":"ch_b","snippet":"无关内容"},
    ]
    first[-1].content = "结论 [ch_a]"
    messages = [*first,HumanMessage("下个问题")]
    text = _changes(messages)[0].text
    assert "需要保留的证据" in text and "第三节" in text and "[ch_a]" in text and "无关内容" not in text
    assert "已回收" not in first[2].text
