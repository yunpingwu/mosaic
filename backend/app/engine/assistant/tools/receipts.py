"""带回执的异步工具。业务函数返回 (说明, 回执)，空字典表示可向模型解释的失败。"""

from langchain_core.messages import ToolMessage
from langchain_core.runnables import RunnableConfig
from langchain_core.tools import StructuredTool, ToolException


class ReceiptTool(StructuredTool):
    """在框架派发 on_tool_end 前确定成败。避免返回错误文字却被记录为成功。"""

    async def _arun(self, *args, config: RunnableConfig, run_manager=None, **kwargs):
        content, receipt = await super()._arun(*args, config=config, run_manager=run_manager, **kwargs)
        if not receipt:
            raise ToolException(content)
        return content, receipt


def receipt_tool(func):
    return ReceiptTool.from_function(coroutine=func, response_format="content_and_artifact", handle_tool_error=True)


def rejected(message: ToolMessage) -> bool:
    """兼容官方 HITL 拒绝回执和旧的发布拒绝记录。普通执行错误可以修正后再申请。"""
    return message.artifact == {"type": "python_rejected"} or (
        message.status == "error" and message.text.startswith(f"User rejected the tool call for `{message.name}` with id ")
    )
