"""带回执的异步工具。业务函数返回 (说明, 回执)，空字典表示可向模型解释的失败。"""

from langchain_core.runnables import RunnableConfig
from langchain_core.tools import StructuredTool, ToolException

from app.engine.assistant.workspace.changes import StaleApproval
from app.engine.core.safety import wrap_untrusted


class ReceiptTool(StructuredTool):
    """在框架派发 on_tool_end 前确定成败。避免返回错误文字却被记录为成功。"""

    async def _arun(self, *args, config: RunnableConfig, run_manager=None, **kwargs):
        try:
            content, receipt = await super()._arun(*args, config=config, run_manager=run_manager, **kwargs)
        except StaleApproval as exc:
            raise ToolException("审批期间目标文件已变化，未写入。请核对当前文件后重新发起审批。") from exc
        if not receipt:
            raise ToolException(content)
        if issues := receipt.get("verification", {}).get("issues"):
            content += "\n文件已写入，核对发现问题，请先确认再修正：" + wrap_untrusted("；".join(issues), "核对结果")
        return content, receipt


def receipt_tool(func):
    return ReceiptTool.from_function(coroutine=func, response_format="content_and_artifact", handle_tool_error=True)
