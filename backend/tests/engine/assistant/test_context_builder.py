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
    assert all(x in render(messages) for x in ("新版", "保留自然语言", "另一个文件", path, "b.docx"))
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
    assert "有效版本" in render(history)
    assert view[-len(group) - 1 : -1] == group


def test_parallel_reverse_order_mixed_and_collision():
    ai, a = generated("第一", key="a")
    other, b = generated("第二", "b.docx", key="b")
    ai.tool_calls.extend(other.tool_calls)
    history = [question(), ai, b, a, question()]
    assert "a.docx" in render(history) and "b.docx" in render(history)
    assert len(ContextBuilder().build(history)) == 3
    b.artifact["rel_path"] = "a.docx"
    assert ContextBuilder().build(history) == history
    ai.tool_calls[1]["name"] = b.name = "unknown"
    assert ContextBuilder().build(history) == history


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
    assert "note.md" in render(history) and "正文" not in str(ContextBuilder().build(history))
    reply.content = "无法写入"
    assert ContextBuilder().build(history) == history
