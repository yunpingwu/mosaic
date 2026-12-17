"""对话分享路由：登录用户创建快照，任何人凭 share_id 公开只读查看。"""

from fastapi import APIRouter, Depends, Request

from app.web.core.dependencies import get_current_user_id, get_share_service, verify_csrf
from app.web.core.rate_limit import MUTATION_LIMIT, limiter
from app.web.schemas.requests.assistant import ShareCreateRequest
from app.web.services.assistant.shares import ShareService

router = APIRouter(tags=["assistant"])


@router.post(
    "/assistant/shares",
    summary="创建对话分享链接",
    description="按一问一答为单位选择当前会话中的若干轮，生成公开只读分享快照",
)
@limiter.limit(MUTATION_LIMIT)
async def create_share(
    request: Request,
    req: ShareCreateRequest,
    user_id: int = Depends(get_current_user_id),
    service: ShareService = Depends(get_share_service),
    _: None = Depends(verify_csrf),
) -> dict:
    """保存所选问答快照，返回 share_id；前端据此拼出 /share/{share_id}。"""
    return await service.create(user_id, req.session_id, req.turn_indexes)


@router.get(
    "/shares/{share_id}",
    summary="获取公开分享内容",
    description="公开只读接口，不需要登录；返回创建分享时的问答快照",
)
async def get_share(
    share_id: str,
    service: ShareService = Depends(get_share_service),
) -> dict:
    """按 share_id 读取公开分享快照。"""
    return await service.get_public(share_id)
