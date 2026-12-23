"""Python 执行与发布分属两个图节点，恢复发布时不会再次执行代码。"""

import asyncio
import json
import subprocess
from threading import Event
from typing import Annotated

from langchain.agents.middleware import before_model
from langchain_core.messages import ToolMessage
from langgraph.prebuilt import InjectedState
from langgraph.types import interrupt

from app.engine.assistant.sandbox import candidates, runner, runtime
from app.engine.assistant.tools import files
from app.engine.assistant.tools.receipts import receipt_tool
from app.engine.assistant.turn_artifacts import current_turn_messages
from app.engine.core.safety import wrap_untrusted


def describe_python(tool_call, state, runtime):
    args = tool_call["args"]
    return (
        "在无网络容器中运行 Python（30 秒），文件需另行确认发布。\n"
        f"输入 {json.dumps(args.get('inputs', []), ensure_ascii=False)}\n"
        f"输出 {json.dumps(args.get('outputs', []), ensure_ascii=False)}\n{args.get('code', '')}"
    )


@receipt_tool
async def run_python(
    code: str,
    workspace: Annotated[str, InjectedState("workspace")],
    task_id: Annotated[str, InjectedState("task_id")],
    user_id: Annotated[str, InjectedState("user_id")],
    inputs: list[str] | None = None,
    outputs: list[str] | None = None,
) -> tuple[str, dict]:
    """直接用于计算、模拟、批量处理任务文件，可一次完成数据分析和结果导出，无需加载技能。审批后在离线 Python 3.13 容器中运行，支持标准库和 openpyxl。
    inputs 传任务相对路径列表，从 /input/原文件名 读取。尽量一次完成计算和校验，print 简短结论。
    仅计算时省略 outputs。交付时在当前目录写入 outputs 声明的单层文件名，复读核对，另行确认发布到 artifacts/。用户拒绝后停止。"""
    if not runtime.enabled():
        return "沙箱未启用，未执行。", {}
    cancel = Event()
    try:
        root = files._sandbox_root(workspace, task_id)
        selected = {path.split("/")[-1]: path for path in inputs or []}
        if len(selected) != len(inputs or []):
            return "输入文件名重复，未执行。", {}
        result = await asyncio.to_thread(runner.run_python, root, code, inputs=selected, outputs=tuple(outputs or []), cancel=cancel)
        summary = wrap_untrusted(result.log[:1600], "Python输出")
        if result.truncated or len(result.log) > 1600:
            summary += "（日志已截断）"
        if result.code:
            return f"执行失败，退出码 {result.code}，无交付。\n{summary}", {}
        if not result.outputs:
            return f"计算完成。\n{summary}", {"type": "calculation"}
        pending = candidates.stage(root, user_id, result.outputs)
        return f"计算完成，等待发布确认。\n{summary}", pending
    except asyncio.CancelledError:
        cancel.set()
        raise
    except runner.SandboxBusy:
        return "沙箱繁忙，未执行。", {}
    except (OSError, ValueError, RuntimeError, subprocess.SubprocessError):
        return "沙箱或文件校验失败，请检查输入路径、文件大小与运行环境。未发布。", {}


@before_model
def publish_python(state, runtime):
    messages = []
    pending = [
        msg
        for msg in current_turn_messages(state["messages"])
        if isinstance(msg, ToolMessage)
        and msg.name == "run_python"
        and isinstance(msg.artifact, dict)
        and msg.artifact.get("type") == "python_pending"
    ]
    if not pending:
        return None
    actions = []
    for msg in pending:
        items = msg.artifact["files"]
        description = "发布新文件（不覆盖，15 分钟内有效）\n" + "\n".join(
            f"{item['target']}  {item['size']} 字节  SHA256 {item['sha256']}" for item in items
        )
        actions.append({"name": "publish_python", "args": {"files": items}, "description": description})
    reply = interrupt({"action_requests": actions})
    decisions = reply.get("decisions", []) if isinstance(reply, dict) else []
    root = files._sandbox_root(state["workspace"], state["task_id"])
    for i, msg in enumerate(pending):
        approved = isinstance(decisions, list) and len(decisions) == len(pending) and decisions[i] == {"type": "approve"}
        text, artifact = candidates.finish(root, state["user_id"], msg.artifact, approved)
        content = msg.content.replace("计算完成，等待发布确认。", "计算完成。", 1) + "\n" + text
        published = len(artifact.get("items", []))
        count = len(msg.artifact["files"])
        if 0 < published < count:
            artifact["partial"] = True
            content += f"\n仅发布 {published}/{count} 个文件，请分别说明已发布和未发布项。"
        if published:
            content += "\n已结束本次容器。以后读取已发布文件时 inputs 用完整任务相对路径，代码读 /input/文件名。"
        messages.append(msg.model_copy(update={"content": content, "artifact": artifact, "status": "success" if published else "error"}))
    return {"messages": messages}
