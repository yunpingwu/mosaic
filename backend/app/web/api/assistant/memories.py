"""长期记忆面板路由：列表、新增、编辑、确认/拒绝、删除。"""

from fastapi import APIRouter, Depends, HTTPException, Query, Response

from app.web.core.dependencies import get_current_user_id, get_memory_service, verify_csrf
from app.web.schemas.requests.assistant import MemoryCreateRequest, MemoryUpdateRequest
from app.web.services.assistant.memory import MemoryService, MemoryValidationError

router = APIRouter(tags=["assistant"])


@router.get("/assistant/memories", summary="列出当前用户的长期记忆")
async def list_memories(
    limit: int = Query(default=50, ge=1, le=200),
    offset: int = Query(default=0, ge=0),
    kind: str | None = Query(default=None, description="fact/preference/goal/project/procedure/progress"),
    status: str | None = Query(default=None, description="active/candidate/superseded/archived/all；缺省 active+candidate"),
    project_id: str | None = Query(default=None),
    user_id: int = Depends(get_current_user_id),
    memory: MemoryService = Depends(get_memory_service),
) -> dict:
    try:
        items = await memory.list_memories(
            user_id,
            limit,
            offset=offset,
            kind=kind,
            status=status,
            project_id=project_id,
        )
    except MemoryValidationError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    return {"items": items, "offset": offset, "limit": limit}


@router.post("/assistant/memories", summary="手动新增一条长期记忆")
async def create_memory(
    req: MemoryCreateRequest,
    user_id: int = Depends(get_current_user_id),
    memory: MemoryService = Depends(get_memory_service),
    _: None = Depends(verify_csrf),
) -> dict:
    try:
        return await memory.create(
            user_id,
            req.content,
            req.kind,
            importance=req.importance,
            project_id=req.project_id,
            tags=req.tags,
        )
    except MemoryValidationError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc


@router.get("/assistant/memories/episodes", summary="列出情节记忆")
async def list_episodes(
    limit: int = Query(default=20, ge=1, le=100),
    user_id: int = Depends(get_current_user_id),
    memory: MemoryService = Depends(get_memory_service),
) -> dict:
    return {"items": await memory.list_episodes(user_id, limit)}


@router.patch("/assistant/memories/{memory_id}", summary="编辑一条长期记忆")
async def update_memory(
    memory_id: str,
    req: MemoryUpdateRequest,
    user_id: int = Depends(get_current_user_id),
    memory: MemoryService = Depends(get_memory_service),
    _: None = Depends(verify_csrf),
) -> dict:
    try:
        item = await memory.update(
            user_id,
            memory_id,
            content=req.content,
            kind=req.kind,
            importance=req.importance,
            status=req.status,
            project_id=req.project_id,
        )
    except MemoryValidationError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    if item is None:
        raise HTTPException(status_code=404, detail="记忆不存在")
    return item


@router.post("/assistant/memories/{memory_id}/confirm", summary="确认候选记忆")
async def confirm_memory(
    memory_id: str,
    user_id: int = Depends(get_current_user_id),
    memory: MemoryService = Depends(get_memory_service),
    _: None = Depends(verify_csrf),
) -> dict:
    item = await memory.confirm(user_id, memory_id)
    if item is None:
        raise HTTPException(status_code=404, detail="记忆不存在")
    return item


@router.post("/assistant/memories/{memory_id}/reject", summary="拒绝候选记忆")
async def reject_memory(
    memory_id: str,
    user_id: int = Depends(get_current_user_id),
    memory: MemoryService = Depends(get_memory_service),
    _: None = Depends(verify_csrf),
) -> dict:
    item = await memory.reject(user_id, memory_id)
    if item is None:
        raise HTTPException(status_code=404, detail="记忆不存在")
    return item


@router.delete("/assistant/memories/{memory_id}", summary="删除一条长期记忆（软删除）")
async def delete_memory(
    memory_id: str,
    user_id: int = Depends(get_current_user_id),
    memory: MemoryService = Depends(get_memory_service),
    _: None = Depends(verify_csrf),
) -> Response:
    await memory.delete(user_id, memory_id)
    return Response(status_code=204)
