"""记忆工具：直接读写 ToolRuntime.store；namespace 由 state.user_id 决定。"""

import asyncio

from langchain.agents import create_agent
from langchain.tools import ToolRuntime
from langchain_core.language_models.fake_chat_models import GenericFakeChatModel
from langchain_core.messages import AIMessage, HumanMessage
from langgraph.store.memory import InMemoryStore

from app.engine.assistant.state import AssistantState
from app.engine.assistant.tools.implementations.memory import recall_memory, save_memory


def _runtime(store, user_id: str | None = "7") -> ToolRuntime:
    state = {"user_id": user_id} if user_id is not None else {}
    return ToolRuntime(
        state=state,
        context=None,
        config={},
        stream_writer=None,
        tool_call_id="c1",
        store=store,
        tools=[],
    )


def test_save_memory_writes_store() -> None:
    store = InMemoryStore()
    runtime = _runtime(store)

    out, _ = asyncio.run(
        save_memory.coroutine(content="我在准备考研，目标院校是本校", kind="goal", runtime=runtime)
    )

    assert "已记住" in out
    items = asyncio.run(store.asearch(("7", "memories"), limit=10))
    assert len(items) == 1
    assert items[0].value["content"] == "我在准备考研，目标院校是本校"
    assert items[0].value["kind"] == "goal"
    assert items[0].value["status"] == "active"


def test_save_memory_dedupes_same_content() -> None:
    store = InMemoryStore()
    runtime = _runtime(store)

    asyncio.run(save_memory.coroutine(content="准备考研", kind="goal", runtime=runtime))
    asyncio.run(save_memory.coroutine(content="准备考研", kind="goal", runtime=runtime))

    items = asyncio.run(store.asearch(("7", "memories"), limit=10))
    assert len(items) == 1
    assert items[0].value["version"] == 2


def test_save_memory_rejects_empty_or_too_long() -> None:
    store = InMemoryStore()
    runtime = _runtime(store)

    empty, _ = asyncio.run(save_memory.coroutine(content="  ", runtime=runtime))
    too_long, _ = asyncio.run(save_memory.coroutine(content="x" * 2000, runtime=runtime))

    assert "记忆内容不能为空" in empty
    assert "不能超过" in too_long
    assert asyncio.run(store.asearch(("7", "memories"), limit=10)) == []


def test_recall_memory_filters_and_wraps() -> None:
    store = InMemoryStore()
    runtime = _runtime(store)
    asyncio.run(save_memory.coroutine(content="准备考研", kind="goal", runtime=runtime))
    asyncio.run(save_memory.coroutine(content="喜欢先看例子", kind="preference", runtime=runtime))

    out, _ = asyncio.run(recall_memory.coroutine(query="考研", runtime=runtime))

    assert out.startswith("〔外部资料·记忆 ") and out.endswith("〕")
    assert "准备考研" in out and "喜欢先看例子" not in out


class _ToolCallingModel(GenericFakeChatModel):
    """脚本化模型：先调 save_memory，再收尾。"""

    def bind_tools(self, tools, **kwargs):  # noqa: ANN001, ANN003
        return self


def test_create_agent_injects_store_into_tool_runtime() -> None:
    """真实 create_agent(store=...) 下，工具从 runtime.store 读写，不需要 state 中继。"""
    store = InMemoryStore()
    model = _ToolCallingModel(
        messages=iter(
            [
                AIMessage(
                    content="",
                    tool_calls=[
                        {
                            "name": "save_memory",
                            "args": {"content": "我在准备考研", "kind": "goal"},
                            "id": "c1",
                            "type": "tool_call",
                        }
                    ],
                ),
                AIMessage(content="记住了"),
            ]
        )
    )
    agent = create_agent(
        model=model,
        tools=[save_memory],
        store=store,
        state_schema=AssistantState,
    )

    asyncio.run(
        agent.ainvoke(
            {"messages": [HumanMessage(content="记住我在准备考研")], "user_id": "7"}
        )
    )

    items = asyncio.run(store.asearch(("7", "memories"), limit=10))
    assert len(items) == 1
    assert items[0].value["content"] == "我在准备考研"


def test_temporary_session_blocks_read_and_write() -> None:
    """临时会话不读也不写：工具返回说明，Store 保持为空。"""
    store = InMemoryStore()
    runtime = ToolRuntime(
        state={"user_id": "7", "memory_enabled": False},
        context=None,
        config={},
        stream_writer=None,
        tool_call_id="c1",
        store=store,
        tools=[],
    )

    written, _ = asyncio.run(save_memory.coroutine(content="准备考研", runtime=runtime))
    recalled, _ = asyncio.run(recall_memory.coroutine(query="考研", runtime=runtime))

    assert "临时会话" in written
    assert "临时会话" in recalled
    assert asyncio.run(store.asearch(("7", "memories"), limit=10)) == []


def test_memory_requires_user_identity() -> None:
    store = InMemoryStore()
    runtime = _runtime(store, user_id=None)

    content, _ = asyncio.run(save_memory.coroutine(content="事实", runtime=runtime))

    assert "缺少用户身份" in content
    assert asyncio.run(store.asearch(("7", "memories"), limit=10)) == []
