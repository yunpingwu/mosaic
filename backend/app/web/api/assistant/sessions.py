"""助手会话路由：会话列表、历史回显、删除与对话分叉。"""

from fastapi import APIRouter, Depends, Query, Request
from starlette.responses import Response

from app.web.core.dependencies import get_current_user_id, verify_csrf
from app.web.core.rate_limit import MUTATION_LIMIT, limiter
from app.web.schemas.requests.assistant import ForkRequest, TrimRequest, TruncateRequest
from app.web.services import assistant as assistant_service

router = APIRouter(tags=["assistant"])


@router.get(
    "/assistant/sessions",
    summary="会话列表",
    description="列出当前用户的全部对话会话摘要（从会话摘要表读取），最近更新在前",
)
async def sessions(
    limit: int = Query(default=50, ge=1, le=100),
    user_id: int = Depends(get_current_user_id),
) -> list[dict]:
    """列出当前用户的全部对话会话摘要。"""
    return await assistant_service.sessions(user_id, limit)


@router.get(
    "/assistant/history",
    summary="会话历史",
    description="获取当前用户某会话的全部消息（从 assistant checkpoint 读取），供历史回显",
)
async def history(session_id: str, user_id: int = Depends(get_current_user_id)) -> dict:
    """获取某会话的结构化消息列表。"""
    return await assistant_service.history(session_id, user_id)


@router.post(
    "/assistant/sessions/{session_id}/fork",
    summary="对话分叉",
    description="从指定 AI 回答处创建新会话：保留截至该回答的上下文、附件与任务产物",
)
@limiter.limit(MUTATION_LIMIT)
async def fork_session(
    request: Request,
    session_id: str,
    req: ForkRequest,
    user_id: int = Depends(get_current_user_id),
    _: None = Depends(verify_csrf),
) -> dict:
    """分叉当前会话，返回新会话 ID（前端随后按新 session_id 打开）。"""
    return await assistant_service.fork_session(session_id, user_id, req.turn_index)


@router.post(
    "/assistant/sessions/{session_id}/trim",
    summary="裁剪另存为新对话",
    description="选择若干完整问答轮次保留到新会话；原会话保持不变",
)
@limiter.limit(MUTATION_LIMIT)
async def trim_session(
    request: Request,
    session_id: str,
    req: TrimRequest,
    user_id: int = Depends(get_current_user_id),
    _: None = Depends(verify_csrf),
) -> dict:
    """按所选轮次创建新会话，返回新 session_id。"""
    return await assistant_service.trim_session(session_id, user_id, req.turn_indexes)


@router.post(
    "/assistant/sessions/{session_id}/truncate",
    summary="原地截断对话尾部",
    description="只保留前 keep_turns 轮完整问答，删除后续对话并原地保存",
)
@limiter.limit(MUTATION_LIMIT)
async def truncate_session(
    request: Request,
    session_id: str,
    req: TruncateRequest,
    user_id: int = Depends(get_current_user_id),
    _: None = Depends(verify_csrf),
) -> dict:
    """重写当前会话状态，只保留前 keep_turns 轮。"""
    return await assistant_service.truncate_session(session_id, user_id, req.keep_turns)


@router.delete(
    "/assistant/sessions/{session_id}",
    summary="删除会话",
    description="删除当前用户的单个对话会话（删除其全部 checkpoint）",
)
async def delete_session(
    session_id: str,
    user_id: int = Depends(get_current_user_id),
    _: None = Depends(verify_csrf),
) -> Response:
    """删除单个会话（幂等：会话不存在也返回 204）；附件随会话一起清理。"""
    await assistant_service.delete_session(session_id, user_id)
    return Response(status_code=204)


@router.get("/assistant/sessions/{session_id}/tool-results/{key}", summary="按字符分页读取本会话的工具结果")
async def tool_result(
    session_id: str,
    key: str,
    offset: int = Query(default=0, ge=0),
    limit: int = Query(default=8000, ge=1, le=16000),
    user_id: int = Depends(get_current_user_id),
) -> dict:
    return await assistant_service.tool_result(session_id, user_id, key, offset, limit)
