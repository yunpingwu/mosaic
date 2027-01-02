"""历史投影必须同时保护协议、原始消息和各文件的有效版本。"""

import pytest
from langchain_core.messages import AIMessage, HumanMessage, SystemMessage, ToolMessage

from app.engine.assistant.context.builder import ContextBuilder
from app.engine.core.message_sources import SUMMARY_SOURCE, TURN_INSTRUCTION_SOURCE


def question(text="继续"):
    return HumanMessage(content=text)


def generated(title, path="a.docx", key="same", tool="document_create", source="document"):
    call = {"name": tool, "id": key, "args": {source: {"title": title}, "output_name": "ignored"}}
    return [
        AIMessage(content="", tool_calls=[call], additional_kwargs={"tool_calls": [{"raw": title}]}),
        ToolMessage(name=tool, tool_call_id=key, content="完成", artifact={"type": "artifact", "rel_path": path}),
    ]


def render(messages):
    return "\n".join(m.text for m in ContextBuilder().build(messages))


@pytest.mark.parametrize(
    ("tool", "source", "path"),
    [
        ("document_create", "document", "a.docx"),
        ("workbook_create", "workbook", "a.xlsx"),
        ("deck_create", "deck", "a.pptx"),
    ],
)
def test_latest_success_per_actual_path_and_no_mirrored_calls(tool, source, path):
    first = generated("最初", path, tool=tool, source=source)
    first[0].content = "保留自然语言"
    messages = [
        question(),
        *first,
        question(),
        *generated("另一个文件", "b.docx"),
        question(),
        *generated("新版", path, tool=tool, source=source),
        question(),
    ]
    raw = [m.model_dump() for m in messages]
    view = ContextBuilder().build(messages)
    assert "最初" not in str(view) and "ignored" not in str(view)
    assert "保留自然语言" in render(messages)
    assert not any(x in str(view) for x in ("新版", "另一个文件", path, "b.docx"))
    assert [m.model_dump() for m in messages] == raw
    assert ContextBuilder().build(view) == view


@pytest.mark.parametrize("failure", ["rejected", "empty", "missing", "mismatch", "duplicate"])
def test_invalid_or_failed_group_never_supersedes_success(failure):
    ai, reply = generated("尝试")
    group = [ai, reply]
    if failure == "rejected":
        reply.status = "error"
    if failure == "empty":
        reply.artifact = {}
    if failure == "missing":
        group.pop()
    if failure == "mismatch":
        reply.tool_call_id = "other"
    if failure == "duplicate":
        group.append(reply)
    history = [question(), *generated("有效版本"), question(), *group, question()]
    view = ContextBuilder().build(history)
    assert "有效版本" not in str(view) and "尝试" not in str(view)
    assert [m.type for m in view[-len(group) - 1 : -1]] == [m.type for m in group]
    assert view[-len(group) - 1].tool_calls[0]["id"] == "same"
    assert view[-len(group):-1] == group[1:]


def test_parallel_reverse_order_mixed_and_collision():
    ai, a = generated("第一", key="a")
    other, b = generated("第二", "b.docx", key="b")
    ai.tool_calls.extend(other.tool_calls)
    history = [question(), ai, b, a, question()]
    assert ContextBuilder().build(history) == [history[0], history[-1]]
    b.artifact["rel_path"] = "a.docx"
    view = ContextBuilder().build(history)
    assert [m.type for m in view] == [m.type for m in history]
    assert view[2:] == history[2:]
    assert "document" not in view[1].tool_calls[0]["args"]
    ai.tool_calls[1]["name"] = b.name = "unknown"
    view = ContextBuilder().build(history)
    assert [m.type for m in view] == [m.type for m in history]
    assert view[2:] == history[2:]
    assert "document" not in view[1].tool_calls[0]["args"]


def test_only_past_instruction_removed_and_current_resume_intact():
    instruction = SystemMessage(content="动态目标", additional_kwargs={"lc_source": TURN_INSTRUCTION_SOURCE})
    summary = HumanMessage(content="摘要", additional_kwargs={"lc_source": SUMMARY_SOURCE})
    current = [question(), instruction, *generated("本轮"), summary, generated("审批中")[0]]
    history = [question("问题"), instruction, AIMessage(content="回答"), *current]
    view = ContextBuilder().build(history)
    assert view == [history[0], history[2], *current]


def test_file_write_only_shortened_on_success():
    call = {"name": "write_file", "args": {"filename": "note.md", "content": "正文" * 3000}, "id": "w"}
    ai = AIMessage(content="", tool_calls=[call])
    reply = ToolMessage(content="已写入 note.md", name="write_file", tool_call_id="w")
    history = [question(), ai, reply, question()]
    assert ContextBuilder().build(history) == [history[0], history[-1]]
    reply.content = "无法写入"
    view = ContextBuilder().build(history)
    assert [m.type for m in view] == [m.type for m in history]
    assert view[2:] == history[2:]
    assert "content" not in view[1].tool_calls[0]["args"]


def test_written_with_issues_keeps_actual_reply_and_hides_older_source():
    old = generated("旧版本", "a.xlsx", tool="workbook_create", source="workbook")
    ai, reply = generated("预期值", "a.xlsx", tool="workbook_create", source="workbook")
    reply.artifact["verification"] = {"checks": {"workbook_match": False}, "issues": ["B3 内容不符"]}
    reply.content = "文件已写入，B3 内容不符"
    messages = [question(), *old, question(), ai, reply, question()]
    original = [m.model_dump() for m in messages]
    view = ContextBuilder().build(messages)
    assert view[-2] == reply and "预期值" not in str(view)
    assert "旧版本" not in str(view) and "已生成 a.xlsx" not in render(messages)
    assert "B3 内容不符" in render(messages)
    assert [m.model_dump() for m in messages] == original


@pytest.mark.parametrize("kind", ["unknown", "cancelled", "python_pending"])
def test_nonfinal_outcome_cannot_be_folded_as_an_error_or_success(kind):
    ai, reply = generated("未确认")
    reply.status = "success" if kind == "python_pending" else "error"
    reply.artifact = {"type": kind}
    reply.content = "Error executing tool 'document_create' with error:\n保留原始记录"
    ai.tool_calls[0]["args"]["output_name"] = "a.docx"
    history = [question(), ai, reply, *generated("后续成功"), question()]
    view = ContextBuilder().build(history)
    assert view[2] == reply and view[1].tool_calls[0]["args"] == {"output_name": "a.docx"}


@pytest.mark.parametrize("extra", [{"partial": True}, {"empty": True}, {"verification": {"issues": ["未核对"]}}])
def test_incomplete_results_are_not_replaced_by_success_summaries(extra):
    ai, reply = generated("计划")
    reply.artifact.update(extra)
    history = [question(), ai, reply, question()]
    view = ContextBuilder().build(history)
    assert [m.type for m in view] == [m.type for m in history]
    assert view[2:] == history[2:]
    assert "document" not in view[1].tool_calls[0]["args"]
    ai.tool_calls[0]["name"] = reply.name = "web_search"
    reply.content = "长回执" * 1000
    reply.artifact["content"] = reply.content
    assert ContextBuilder().build(history) == history


def test_legacy_failure_fallback_only_applies_without_structured_receipt():
    ai, reply = generated("旧请求")
    ai.tool_calls[0]["args"]["output_name"] = "a.docx"
    reply.content = "（DOCX 生成失败：历史错误）"
    reply.artifact = None
    history = [question(), ai, reply, *generated("已修复"), question()]
    assert "历史错误" not in render(history)
    reply.artifact = {"partial": True}
    assert "历史错误" in render(history)
