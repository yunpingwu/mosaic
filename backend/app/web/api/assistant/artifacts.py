"""助手产物文件路由：列表、文本读取、预览描述与二进制流（路径由服务层沙箱校验）。"""

from fastapi import APIRouter, Depends
from fastapi.responses import FileResponse

from app.web.core.dependencies import get_current_user_id
from app.web.exceptions.assistant import ArtifactNotFound, InvalidArtifactPath
from app.web.services import assistant as assistant_service

router = APIRouter(tags=["assistant"])


@router.get("/assistant/files", summary="任务产物文件列表", description="列出某任务目录内已生成的文件（相对路径 + 大小）")
async def files(task_id: str, user_id: int = Depends(get_current_user_id)) -> list[dict]:
    """列出某任务的全部落盘文件。"""
    try:
        return assistant_service.files(task_id, user_id)
    except ValueError as exc:
        raise InvalidArtifactPath(str(exc)) from exc


@router.get("/assistant/file", summary="读取产物文件内容", description="读取任务目录内一份文本文件（路径经沙箱校验）")
async def read_file(
    task_id: str,
    path: str,
    user_id: int = Depends(get_current_user_id),
) -> dict:
    """读取一份文本文件内容（兼容旧接口；视觉预览走 /assistant/file/preview）。"""
    try:
        return assistant_service.read_file(task_id, user_id, path)
    except ValueError as exc:
        raise InvalidArtifactPath(str(exc)) from exc
    except FileNotFoundError as exc:
        raise ArtifactNotFound(str(exc)) from exc


@router.get("/assistant/file/preview", summary="产物预览描述", description="按文件类型返回文本/表格/工作表/PDF/下载描述")
async def preview_file(
    task_id: str,
    path: str,
    user_id: int = Depends(get_current_user_id),
) -> dict:
    """返回前端可渲染的预览描述；Office 文件在返回前完成 PDF 转换并缓存。"""
    try:
        return await assistant_service.preview_file(task_id, user_id, path)
    except ValueError as exc:
        raise InvalidArtifactPath(str(exc)) from exc
    except FileNotFoundError as exc:
        raise ArtifactNotFound(str(exc)) from exc


@router.get("/assistant/file/preview.pdf", summary="Office 预览 PDF", description="返回缓存的 Office→PDF 转换结果（inline）")
async def preview_pdf(
    task_id: str,
    path: str,
    v: str = "",
    user_id: int = Depends(get_current_user_id),
) -> FileResponse:
    """返回转换后的 PDF；转换失败由 ArtifactPreviewUnavailable（503）统一映射。"""
    try:
        target = await assistant_service.preview_pdf(task_id, user_id, path, v)
    except ValueError as exc:
        raise InvalidArtifactPath(str(exc)) from exc
    except FileNotFoundError as exc:
        raise ArtifactNotFound(str(exc)) from exc
    return FileResponse(
        target,
        media_type="application/pdf",
        headers={
            "X-Content-Type-Options": "nosniff",
            "Cache-Control": "private, max-age=3600",
        },
    )


@router.get("/assistant/file/raw", summary="产物二进制流", description="PDF/图片 inline；其余默认 attachment；支持 Range")
async def raw_file(
    task_id: str,
    path: str,
    download: bool = False,
    user_id: int = Depends(get_current_user_id),
) -> FileResponse:
    """返回原始文件流；路径、类型与 Content-Disposition 由服务层决定。"""
    try:
        item = assistant_service.raw_file(task_id, user_id, path, download=download)
    except ValueError as exc:
        raise InvalidArtifactPath(str(exc)) from exc
    except FileNotFoundError as exc:
        raise ArtifactNotFound(str(exc)) from exc
    return FileResponse(item["path"], media_type=item["media_type"], headers=item["headers"])
