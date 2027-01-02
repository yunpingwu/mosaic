"""新问题取代挂起的轮次，不恢复旧模型或未执行的工具。"""

from langchain_core.messages import AIMessage, ToolMessage

from app.engine.assistant.sandbox import candidates
from app.engine.assistant.state import AssistantState
from app.engine.assistant.turns.messages import current_turn_messages
from app.engine.assistant.workspace.paths import task_root


def cancelled_replies(state: AssistantState) -> list[ToolMessage]:
    """补齐已停止轮次中的悬空调用，保留已完成的并行工具回执。"""
    turn = current_turn_messages(state.get("messages") or [])
    updates = []
    pending = {}
    for msg in turn:
        if isinstance(msg, AIMessage):
            pending = {c["id"]: c for c in msg.tool_calls}
        elif isinstance(msg, ToolMessage):
            pending.pop(msg.tool_call_id, None)
            if msg.name == "run_python" and isinstance(msg.artifact, dict) and msg.artifact.get("type") == "python_pending":
                root = task_root(state["workspace"], state["task_id"])
                candidates.finish(root, state["user_id"], msg.artifact, approved=False)
                # 复用原消息 ID，替换待发布回执，不给同一调用追加第二条结果。
                updates.append(
                    msg.model_copy(
                        update={
                            "content": "代码已执行，上一轮已取消，文件未发布。",
                            "artifact": {"type": "python_cancelled"},
                            "status": "error",
                        }
                    )
                )
    for call in pending.values():
        updates.append(
            ToolMessage(
                name=call["name"],
                tool_call_id=call["id"],
                status="error",
                artifact={"type": "cancelled"},
                content="用户已取消上一轮任务，不再执行该调用。",
            )
        )
    return updates
