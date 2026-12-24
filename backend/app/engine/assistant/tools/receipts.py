"""带回执的异步工具。业务函数返回 (说明, 回执)，空字典表示可向模型解释的失败。"""

from collections.abc import Iterable, Iterator

from langchain_core.messages import AIMessage, ToolMessage
from langchain_core.runnables import RunnableConfig
from langchain_core.tools import StructuredTool, ToolException

from app.engine.assistant.turn_artifacts import current_turn_messages
from app.engine.core.safety import wrap_untrusted
from app.engine.core.tool_outcome import rejected as rejected
from app.engine.core.tool_outcome import tool_outcome as tool_outcome


class ReceiptTool(StructuredTool):
    """在框架派发 on_tool_end 前确定成败。避免返回错误文字却被记录为成功。"""

    async def _arun(self, *args, config: RunnableConfig, run_manager=None, **kwargs):
        content, receipt = await super()._arun(*args, config=config, run_manager=run_manager, **kwargs)
        if not receipt:
            raise ToolException(content)
        if issues := receipt.get("verification", {}).get("issues"):
            content += "\n文件已写入，核对发现问题，请先确认再修正：" + wrap_untrusted("；".join(issues), "核对结果")
        return content, receipt


def receipt_tool(func):
    return ReceiptTool.from_function(coroutine=func, response_format="content_and_artifact", handle_tool_error=True)


def turn_receipts(messages: list) -> Iterator[tuple[dict, ToolMessage]]:
    """本轮逐批配对，避免模型在后续批次复用 tool_call_id 时串用结果。"""
    calls = {}
    for msg in current_turn_messages(messages):
        if isinstance(msg, AIMessage):
            calls = {c["id"]: c for c in msg.tool_calls}
        elif isinstance(msg, ToolMessage):
            call = calls.get(msg.tool_call_id)
            if call and call["name"] == msg.name:
                yield call, msg


def latest_appends(pairs: Iterable[tuple[dict, ToolMessage]]) -> dict[str, tuple[str, str]]:
    """每个文件仅保留本轮最后一次成功追加的内容和落盘版本。"""
    latest = {}
    for call, msg in pairs:
        if msg.name != "append_file" or msg.status != "success" or not isinstance(msg.artifact, dict):
            continue
        path, version = msg.artifact.get("rel_path"), msg.artifact.get("sha256")
        if path and version:
            latest[path] = (call["args"].get("content"), version)
    return latest
