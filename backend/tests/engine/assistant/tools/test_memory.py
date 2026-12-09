"""记忆工具：save_memory 写 state、recall_memory 过滤快照。"""

import asyncio

from langgraph.types import Command

from app.engine.assistant.tools.memory import recall_memory, save_memory


def test_save_memory_updates_writes_and_snapshot() -> None:
    result = save_memory.func(
        content="我在准备考研，目标院校是本校",
        kind="goal",
        tool_call_id="c1",
        memory_writes=[],
        user_memories=[],
    )

    assert isinstance(result, Command)
    update = result.update
    assert len(update["memory_writes"]) == 1
    assert update["memory_writes"] == update["user_memories"]
    record = update["memory_writes"][0]
    assert record["kind"] == "goal" and record["content"] == "我在准备考研，目标院校是本校"
    assert record["memory_id"].startswith("mem_")
    message = update["messages"][0]
    assert message.artifact["type"] == "memory"


def test_save_memory_rejects_empty_or_too_long() -> None:
    empty = save_memory.func(
        content="  ", kind="fact", tool_call_id="c1", memory_writes=[], user_memories=[]
    )
    too_long = save_memory.func(
        content="x" * 2000, kind="fact", tool_call_id="c2", memory_writes=[], user_memories=[]
    )

    assert "memory_writes" not in empty.update
    assert "记忆内容为空" in empty.update["messages"][0].content
    assert "memory_writes" not in too_long.update
    assert "不能超过" in too_long.update["messages"][0].content


def test_recall_memory_filters_and_wraps() -> None:
    memories = [
        {"memory_id": "m1", "kind": "goal", "content": "准备考研"},
        {"memory_id": "m2", "kind": "preference", "content": "喜欢先看例子"},
    ]

    out = asyncio.run(recall_memory.coroutine(query="考研", user_memories=memories))

    assert out.startswith("〔外部资料·记忆 ") and out.endswith("〕")
    assert "准备考研" in out and "喜欢先看例子" not in out


def test_recall_memory_empty_hint() -> None:
    out = asyncio.run(recall_memory.coroutine(query="不存在", user_memories=[]))
    assert "没有匹配的长期记忆" in out
