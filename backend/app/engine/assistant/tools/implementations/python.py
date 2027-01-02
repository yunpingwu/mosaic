"""Python 执行与发布分属两个图节点，恢复发布时不会再次执行代码。"""

import asyncio
import json
from pathlib import Path
from threading import Event
from typing import Annotated

from langchain.agents.middleware import before_model
from langchain_core.messages import ToolMessage
from langgraph.prebuilt import InjectedState
from langgraph.types import interrupt

from app.engine.assistant.sandbox import candidates, runner, runtime
from app.engine.assistant.tools.implementations.images import stage_image
from app.engine.assistant.tools.receipts import receipt_tool
from app.engine.assistant.turns.messages import current_turn_messages
from app.engine.assistant.workspace.paths import resolve, task_root
from app.engine.attachments.paths import runtime_ref
from app.engine.core import paths
from app.engine.core.safety import wrap_untrusted


def describe_python(tool_call, state, runtime):
    args = tool_call["args"]
    refs = {ref["attachment_id"]: ref.get("filename") for ref in state.get("attachments") or []}
    originals = {key: refs.get(key, "不可用") for key in args.get("attachment_ids") or [] if isinstance(key, str)}
    return (
        "在无网络容器中运行 Python（90 秒），文件需另行确认发布。\n"
        f"输入 {json.dumps(args.get('inputs', []), ensure_ascii=False)}\n"
        f"原始附件 {json.dumps(originals, ensure_ascii=False)}\n"
        f"图片素材 {json.dumps(args.get('images') or {}, ensure_ascii=False)}\n"
        f"输出 {json.dumps(args.get('outputs', []), ensure_ascii=False)}\n{args.get('code', '')}"
    )


@receipt_tool
async def run_python(
    code: str,
    workspace: Annotated[str, InjectedState("workspace")],
    task_id: Annotated[str, InjectedState("task_id")],
    user_id: Annotated[str, InjectedState("user_id")],
    attachments: Annotated[list[dict] | None, InjectedState("attachments")] = None,
    kb_catalog: Annotated[list[dict] | None, InjectedState("kb_catalog")] = None,
    attachment_ids: list[str] | None = None,
    images: dict[str, str] | None = None,
    inputs: list[str] | None = None,
    outputs: list[str] | None = None,
) -> tuple[str, dict]:
    """在离线 Python 3.13 容器内计算、分析、制作或修改 Office/PDF/图片。
    可用 pandas、numpy、openpyxl、xlsxwriter、docx、pptx、PIL、matplotlib、pypdf、reportlab、soffice。
    每次都是空容器。读取附件必须显式传 attachment_ids=[清单中的 ID]，inputs 仅限工作区相对路径。只读路径为 /input/原文件名。
    images 可将图片别名映射到 attachment:附件ID:资产ID 或 /kb-images/...。
    工作目录就是 /output。outputs=["report.xlsx"] 时直接保存为 "report.xlsx"，不要新建 outputs/ 或 artifacts/ 子目录。
    只交付声明的单层文件（最多 5 个，共 20 MiB），临时文件用 /tmp。纯计算可省略 outputs。
    回读核对结果并 print 依据。执行和发布新副本分别审批。
    """
    if not runtime.enabled():
        return "沙箱未启用，未执行。", {}
    cancel = Event()
    try:
        root = task_root(workspace, task_id)
        selected = {Path(path).name: path for path in inputs or []}
        refs = {ref["attachment_id"]: ref for ref in attachments or []}
        for key in attachment_ids or []:
            ref = refs.get(key)
            if not ref or not ref.get("source_path"):
                return "附件 ID 不在当前会话中或原件已删除。", {}
            path = Path(runtime_ref(ref)["source_path"])
            expected = resolve(paths.CHAT_UPLOAD_ROOT, f"{user_id}/{task_id}/{key}/{path.name}")
            if path != expected or path.name != ref.get("filename") or path.parent.name != key:
                return "附件原件与清单不符。", {}
            selected[path.name] = path
        for alias, source in (images or {}).items():
            result, info = await stage_image(source, attachments, kb_catalog, workspace, task_id)
            if not info:
                return result, {}
            selected[alias] = info["rel_path"]
        if len(selected) != sum(map(len, (inputs or [], attachment_ids or [], images or {}))):
            return "输入文件名重复，未执行。", {}
        result = await asyncio.to_thread(runner.run_python, root, code, user_id=user_id, inputs=selected, outputs=tuple(outputs or []), cancel=cancel)
        log = result.log
        excerpt = log if len(log) <= 1600 else log[:800] + "\n…\n" + log[-800:]
        summary = wrap_untrusted(excerpt, "Python输出")
        if result.truncated or len(result.log) > 1600:
            summary += "（日志已截断）"
        if result.code:
            return f"执行失败，退出码 {result.code}，无交付。\n{summary}", {}
        evidence = {"python_output": log[-500:], "truncated": result.truncated or len(log) > 500}
        if not result.outputs:
            return f"计算完成。\n{summary}", {"type": "calculation", "exit_code": result.code, "verification": evidence}
        try:
            pending = await asyncio.to_thread(candidates.stage, root, user_id, result.outputs)
        except ValueError as exc:
            return f"文件校验失败，未发布：{exc}", {}
        pending["verification"] = evidence
        return f"计算完成，等待发布确认。\n{summary}", pending
    except asyncio.CancelledError:
        cancel.set()
        raise
    except runner.SandboxBusy:
        return "沙箱繁忙，未执行。", {}
    except (OSError, ValueError, RuntimeError):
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
    root = task_root(state["workspace"], state["task_id"])
    for i, msg in enumerate(pending):
        approved = isinstance(decisions, list) and len(decisions) == len(pending) and decisions[i] == {"type": "approve"}
        text, artifact = candidates.finish(root, state["user_id"], msg.artifact, approved)
        content = msg.content.replace("计算完成，等待发布确认。", "计算完成。", 1) + "\n" + text
        published = len(artifact.get("items", []))
        count = len(msg.artifact["files"])
        if 0 < published < count:
            artifact["partial"] = True
            content += f"\n仅发布 {published}/{count} 个文件，请分别说明已发布和未发布项。"
        if published and "verification" in msg.artifact:
            artifact["verification"] = msg.artifact["verification"]
        if published:
            content += "\n已结束本次容器。以后读取已发布文件时 inputs 用完整任务相对路径，代码读 /input/文件名。"
        updated = msg.model_copy(update={"content": content, "artifact": artifact, "status": "success" if published else "error"})
        messages.append(updated)
        # messages 流会按 ID 去重，发布更新沿用原消息 ID，需单独通知展示层。
        runtime.stream_writer(updated)
    return {"messages": messages}
