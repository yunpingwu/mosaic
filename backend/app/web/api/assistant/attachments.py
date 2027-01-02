"""会话附件路由：上传、列表、删除；原件在首次使用时解析。"""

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


def _public_meta(meta: dict) -> dict:
    return {k: v for k, v in meta.items() if k not in {"source_path", "ir_path"}}


@router.post("/assistant/attachments", summary="上传会话附件（首次读取时解析）")
@limiter.limit(MUTATION_LIMIT)
async def upload_attachment(
    request: Request,
    file: UploadFile = File(..., description="PDF/DOCX/PPTX/XLSX/MD/TXT/HTML"),
    session_id: str | None = Form(default=None, description="会话 ID；缺省时生成并返回"),
    user_id: int = Depends(get_current_user_id),
    _: None = Depends(verify_csrf),
) -> dict:
    """保存原件并返回附件清单项。"""
    try:
        session_id, meta = await create_attachment(user_id, session_id, file)
    except AttachmentError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    return {"session_id": session_id, "attachment": _public_meta(meta)}


@router.get("/assistant/attachments", summary="列出会话附件与解析状态")
async def list_session_attachments(
    session_id: str,
    user_id: int = Depends(get_current_user_id),
) -> dict:
    try:
        return {"items": [_public_meta(item) for item in list_attachments(user_id, session_id)]}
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
