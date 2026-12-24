"""在 backend 目录运行 uv run python -m app.agent.cli。"""

import argparse
import asyncio
import sys
import time
from contextlib import asynccontextmanager
from uuid import UUID, uuid4

from langchain_core.messages import HumanMessage
from langgraph.checkpoint.memory import InMemorySaver
from langgraph.store.memory import InMemoryStore
from langgraph.types import Command, Interrupt

from app.engine.assistant.events import stream_assistant
from app.engine.assistant.memory import MemoryRuntime
from app.engine.config import deepseek_config, llm_config, memory_config
from app.engine.core import logger
from app.engine.trace import end_request, start_request
from app.engine.trace.entities import LLMStep
from app.engine.trace.llm_usage import get_handler

# Web 用户 ID 为正整数。归档要求可转换为整数，CLI 使用独立的本地身份。
OWNER = "-1"


@asynccontextmanager
async def storage(postgres: bool):
    if not postgres:
        yield InMemorySaver(), InMemoryStore()
        return

    from langgraph.checkpoint.postgres.aio import AsyncPostgresSaver

    from app.engine.infra import postgres_client, postgres_store

    await postgres_client.open_pools()
    try:
        saver = AsyncPostgresSaver(postgres_client.get_assistant_pool())
        await saver.setup()
        yield saver, await postgres_store.open_store()
    finally:
        try:
            await postgres_store.close_store()
        finally:
            await postgres_client.close_pools()


def review(intr: Interrupt) -> Command:
    """仅对明确同意的操作放行。未识别的中断不自动恢复。"""
    payload = intr.value
    if payload.get("type") == "clarify":
        if payload.get("error"):
            print(payload["error"])
        answers = []
        for question in payload["questions"]:
            print(question["question"])
            options = question.get("options", [])
            for index, option in enumerate(options, 1):
                print(f"  {index}. {option['label']}  {option['method']}")
            answer = input("回答（可输入选项编号）> ").strip()
            for index, option in enumerate(options, 1):
                if answer == str(index):
                    answer = option["method"]
                    break
            answers.append({"id": question["id"], "answer": answer})
        return Command(resume={intr.id: {"answers": answers}})

    actions = payload.get("action_requests")
    if not actions:
        raise ValueError("无法识别的中断，已停止执行")
    decisions = []
    for action in actions:
        print(f"[确认] {action['name']}  {action.get('description') or action.get('args')}")
        approved = input("允许执行？[y/N] ").strip().lower() in {"y", "yes"}
        decisions.append({"type": "approve" if approved else "reject"})
    return Command(resume={intr.id: {"decisions": decisions}})


_PART_NAMES = {
    "system": "系统",
    "skill_index": "技能索引",
    "instruction": "本轮指令",
    "schemas": "工具定义",
    "summary": "摘要",
    "history_user": "历史用户",
    "history_ai": "历史回答",
    "history_calls": "历史调用",
    "history_results": "历史回执",
    "current_user": "本轮用户",
    "current_ai": "本轮回答",
    "current_calls": "本轮调用",
    "current_results": "本轮回执",
    "skill_body": "技能正文",
    "framing": "消息封装",
    "other": "其他",
    "prompt": "提示词",
}


def _print_context(step: LLMStep) -> None:
    info = step.composition or {}
    tokens = step.tokens or {}
    actual = " / ".join(
        f"{label} {tokens.get(key) if tokens.get(key) is not None else '未知'}"
        for label, key in (("输入", "in"), ("缓存", "cached"), ("输出", "out"))
    )
    print(f"[上下文 #{step.seq} {step.role or 'assistant'}] {actual}")
    if "parts" not in info:
        print("  分项估算不可用")
        return
    parts = info["parts"]
    detail = " · ".join(f"{label} {parts[key]}" for key, label in _PART_NAMES.items() if parts.get(key))
    print(f"  估算 {info['estimated_tokens']} tokens（{info['tool_count']} 个工具）  {detail}")


_OUTCOME_LABELS = {
    "error": "工具失败", "pending": "待发布", "partial": "部分完成", "empty": "无结果", "unchanged": "未变化",
    "cancelled": "已取消", "rejected": "已拒绝", "unknown": "结果未确认",
}


async def run_step(graph, session: str, config: dict, data: dict | Command) -> None:
    """执行到本轮结束或下一次中断。等待用户输入的时间不计入耗时。"""
    start = time.monotonic()
    start_request(session, data.get("requirement", "") if isinstance(data, dict) else "")
    tools = 0
    writing = False
    try:
        async for event in stream_assistant(graph, data, config, session):
            kind = event["type"]
            if kind == "token":
                if not writing:
                    print("Agent > ", end="")
                    writing = True
                print(event["content"], end="", flush=True)
                continue
            if writing:
                print()
                writing = False
            if kind == "answer_reset":
                print("[更正] 上一条回答已撤回，正在重新核对。")
            elif kind == "tool":
                tools += 1
                content = str(event["content"])
                preview = content if event["name"] == "run_python" else content[:180]
                label = _OUTCOME_LABELS.get(event.get("outcome"), "工具")
                print(f"[{label}] {event['name']}  {preview}")
            elif kind == "artifact":
                print(f"[产物] {event['path']}")
            elif kind == "done" and event.get("citations"):
                print(f"[引用] {len(event['citations'])} 条")
    finally:
        usage = get_handler()
        end_request()
        calls = [step for step in usage.steps if isinstance(step, LLMStep)]
        for step in calls:
            _print_context(step)

        def total(key: str) -> str:
            values = [(step.tokens or {}).get(key) for step in calls]
            known = [value for value in values if value is not None]
            if len(known) == len(values):
                return str(sum(known))
            return f"{sum(known)}（部分上报）" if known else "未知"

        print(
            f"[统计] 模型调用 {usage.llm_calls} | 工具回执 {tools} | "
            f"输入 {total('in')} / 输出 {total('out')} tokens | {time.monotonic() - start:.2f}s"
        )


async def chat(graph, store, session: str, query: str | None = None) -> int:
    memory = MemoryRuntime(store)
    print(f"[会话] {session}")
    config = {"configurable": {"thread_id": f"cli:{session}"}}
    pending = (await graph.aget_state(config)).interrupts
    while True:
        if pending:
            if query is not None:
                print("等待人工确认或澄清，请使用交互模式。", file=sys.stderr)
                return 2
            if len(pending) != 1:
                raise ValueError("存在多个并行中断，CLI 无法安全恢复")
            data = review(pending[0])
        else:
            text = query if query is not None else input("You > ").strip()
            if query is None:
                if text in {"/exit", "/quit"}:
                    return 0
                if text == "/new":
                    session = str(uuid4())
                    print(f"[会话] {session}")
                    config = {"configurable": {"thread_id": f"cli:{session}"}}
                    continue
                if not text:
                    continue
            context = await memory.context_or_empty(OWNER, text)
            data = {
                "user_id": OWNER,
                "workspace": "cli",
                "task_id": session,
                "kb_catalog": None,  # CLI 未接入账号目录，区别于 Web 已查询到的空目录
                "attachments": [],
                "default_kb_id": None,
                "memory_enabled": memory_config.enabled,
                "user_profile": context["profile"],
                "requirement": text,
                "messages": [HumanMessage(content=text)],
            }
        await run_step(graph, session, config, data)
        pending = (await graph.aget_state(config)).interrupts
        if query is not None and not pending:
            return 0


async def main(args) -> int:
    provider = llm_config.provider
    model = deepseek_config if provider == "deepseek" else llm_config
    if not model.api_key.strip():
        raise ValueError(f"请在 backend/.env 填写 {provider.upper()}_API_KEY")
    print(f"Mosaic | {provider}/{model.model} | {'PostgreSQL' if args.postgres else '内存'} | /new 新会话  /exit 退出")
    from app.engine.assistant.graph import build_graph

    async with storage(args.postgres) as (saver, store):
        graph = build_graph(checkpointer=saver, store=store)
        return await chat(graph, store, str(args.session or uuid4()), args.query)


def cli() -> int:
    parser = argparse.ArgumentParser(description="Mosaic Agent 本地调试，默认进入交互模式")
    parser.add_argument("--postgres", action="store_true", help="使用 PostgreSQL 持久化会话和记忆")
    mode = parser.add_mutually_exclusive_group()
    mode.add_argument("--session", type=UUID, help="继续指定的 PostgreSQL CLI 会话")
    mode.add_argument("-q", "--query", type=str.strip, help="单次提问，遇到中断退出并返回 2")
    args = parser.parse_args()
    if args.session and not args.postgres:
        parser.error("--session 需要 --postgres")
    if args.query == "":
        parser.error("问题不能为空")
    logger.disable("app.engine")
    try:
        return asyncio.run(main(args))
    except EOFError:
        return 0
    except KeyboardInterrupt:
        return 130
    except Exception as exc:
        print(f"执行失败 ({type(exc).__name__})：{exc}", file=sys.stderr)
        return 1
    finally:
        logger.enable("app.engine")


if __name__ == "__main__":
    sys.exit(cli())
