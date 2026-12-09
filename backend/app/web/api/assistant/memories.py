"""长期记忆面板路由：列表、手动新增、删除（M1 显式记忆）。"""

from fastapi import APIRouter, Depends, HTTPException, Query, Response

from app.web.core.dependencies import get_current_user_id, get_memory_service, verify_csrf
from app.web.schemas.requests.assistant import MemoryCreateRequest
from app.web.services.assistant.memory import MemoryService, MemoryValidationError

router = APIRouter(tags=["assistant"])


@router.get("/assistant/memories", summary="列出当前用户的长期记忆")
async def list_memories(
    limit: int = Query(default=50, ge=1, le=200),
    user_id: int = Depends(get_current_user_id),
    memory: MemoryService = Depends(get_memory_service),
) -> dict:
    return {"items": await memory.list_memories(user_id, limit)}


@router.post("/assistant/memories", summary="手动新增一条长期记忆")
async def create_memory(
    req: MemoryCreateRequest,
    user_id: int = Depends(get_current_user_id),
    memory: MemoryService = Depends(get_memory_service),
    _: None = Depends(verify_csrf),
) -> dict:
    try:
        return await memory.create(user_id, req.content, req.kind)
    except MemoryValidationError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc


@router.delete("/assistant/memories/{memory_id}", summary="删除一条长期记忆")
async def delete_memory(
    memory_id: str,
    user_id: int = Depends(get_current_user_id),
    memory: MemoryService = Depends(get_memory_service),
    _: None = Depends(verify_csrf),
) -> Response:
    await memory.delete(user_id, memory_id)
    return Response(status_code=204)
