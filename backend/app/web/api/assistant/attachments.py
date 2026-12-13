"""会话附件路由：上传、列表、删除；解析在后台进行，聊天不必等大文件。"""

from fastapi import APIRouter, Depends, File, Form, HTTPException, Request, UploadFile

from app.web.core.dependencies import get_current_user_id, verify_csrf
from app.web.core.rate_limit import MUTATION_LIMIT, limiter
from app.web.services.attachments import (
    AttachmentError,
    create_attachment,
    delete_attachment,
    list_attachments,
)

router = APIRouter(tags=["assistant"])


@router.post("/assistant/attachments", summary="上传会话附件（后台解析为 IR）")
@limiter.limit(MUTATION_LIMIT)
async def upload_attachment(
    request: Request,
    file: UploadFile = File(..., description="PDF/DOCX/PPTX/XLSX/MD/TXT/HTML"),
    session_id: str | None = Form(default=None, description="会话 ID；缺省时生成并返回"),
    user_id: int = Depends(get_current_user_id),
    _: None = Depends(verify_csrf),
) -> dict:
    """保存文件并启动后台解析；返回附件状态（parsing/ready/failed）。"""
    try:
        session_id, meta = await create_attachment(user_id, session_id, file)
    except AttachmentError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    return {"session_id": session_id, "attachment": meta}


@router.get("/assistant/attachments", summary="列出会话附件与解析状态")
async def list_session_attachments(
    session_id: str,
    user_id: int = Depends(get_current_user_id),
) -> dict:
    try:
        return {"items": list_attachments(user_id, session_id)}
    except AttachmentError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc


@router.delete("/assistant/attachments/{attachment_id}", summary="删除会话附件")
@limiter.limit(MUTATION_LIMIT)
async def delete_session_attachment(
    request: Request,
    attachment_id: str,
    session_id: str,
    user_id: int = Depends(get_current_user_id),
    _: None = Depends(verify_csrf),
) -> dict:
    try:
        delete_attachment(user_id, session_id, attachment_id)
    except AttachmentError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    return {"deleted": True}
