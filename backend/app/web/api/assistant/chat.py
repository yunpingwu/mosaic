"""助手对话路由：HTTP 参数/依赖与 SSE 封装，业务逻辑见 ``services/assistant/``。"""

from fastapi import APIRouter, Depends
from starlette.responses import StreamingResponse

from app.web.core.dependencies import get_current_user_id, get_knowledge_service, get_memory_service
from app.web.schemas.requests.assistant import ChatRequest
from app.web.services import assistant as assistant_service
from app.web.services.assistant.memory import MemoryService
from app.web.services.attachments import AttachmentError, list_attachments
from app.web.services.ingest import KnowledgeService

router = APIRouter(tags=["assistant"])

_SSE_HEADERS = {"Cache-Control": "no-cache", "X-Accel-Buffering": "no"}


@router.post(
    "/assistant/chat",
    summary="统一助手对话（含写盘确认/澄清反问续跑）",
    description="SSE 事件流：tool / thought / token / ask_confirm / ask_clarify / done / error；多轮经 session_id 续接；"
    "续跑须回传事件中的 interrupt_id，写盘确认传 decision=approve|reject；"
    "对停留在澄清反问的会话传 clarify_answers 续跑",
)
async def chat(
    req: ChatRequest,
    user_id: int = Depends(get_current_user_id),
    knowledge: KnowledgeService = Depends(get_knowledge_service),
    memory: MemoryService = Depends(get_memory_service),
) -> StreamingResponse:
    """统一对话入口：新问题直接跑；上轮停在写盘确认时按 decision 放行/拒绝后续跑同一线程。"""
    # 客户端只传 kb_id；collection 名由服务端从 PG 解析，不能信任前端传物理集合名。
    # 每轮注入用户全部 KB 目录：agent 可发现/切换/跨库检索，默认库只是本轮起点。
    kb = await knowledge.get_scope(user_id, req.kb_id) if req.kb_id else None
    kb_catalog = await knowledge.list_scopes(user_id)
    # 会话附件是独立生命周期：每轮取最新快照注入 state，工具按 attachment_id 读取 IR。
    attachments: list[dict] = []
    if req.session_id:
        try:
            attachments = list_attachments(user_id, req.session_id)
        except AttachmentError:
            attachments = []
    assistant_input, config, session_id = await assistant_service.prepare_chat(
        user_id=user_id,
        session_id=req.session_id,
        kb=kb,
        kb_catalog=kb_catalog,
        attachments=attachments,
        memory_enabled=not req.temporary,
        web_search_enabled=req.web_search_enabled,
        query=req.query,
        interrupt_id=req.interrupt_id,
        decision=req.decision,
        decisions=req.decisions,
        context_window=req.context_window,
        clarify_answers=(
            [a.model_dump() for a in req.clarify_answers] if req.clarify_answers is not None else None
        ),
    )
    # 只有新问题使用记忆。先合并线程的临时会话标志，避免给恢复请求和临时会话做语义检索。
    if isinstance(assistant_input, dict) and assistant_input["memory_enabled"]:
        assistant_input["user_profile"] = (await memory.context_or_empty(user_id, req.query))["profile"]
    return StreamingResponse(
        assistant_service.chat_events(assistant_input, config, session_id, req.query, owner_id=user_id),
        media_type="text/event-stream",
        headers=_SSE_HEADERS,
    )
