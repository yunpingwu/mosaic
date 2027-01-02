/* ============================================================
   API 层：助手对话接口封装
   /assistant/chat 为 SSE 流式对话：token 答案增量 / done 收尾(含 session_id) / error 异常
   助手按上下文自主决定是否联网/检索/写文件。
   普通 JSON 请求走共享 axios 实例（http），SSE 流式走 fetch（axios 无法读流式 body）。
   ============================================================ */

import type {
  Citation,
  CreateShareResponse,
  HistoryResponse,
  ModelConfig,
  SessionInfo,
  ShareResponse,
  ToolOutcome,
  TurnArtifact,
} from './types'
import { API_BASE_URL, fetchWithSession, http, rawHttp } from './http'

/** 澄清问题的建议选项：label 展示给用户，method 为选中后回灌模型的解决方法正文 */
export interface ClarifyOption {
  label: string
  method: string
}

/** 后端 ask_clarify 事件里的单个澄清问题 */
export interface ClarifyQuestion {
  id: string
  question: string
  type: 'choice' | 'open'
  options?: ClarifyOption[]
  hint?: string | null
}

/** 前端提交给后端的人工作答（POST /assistant/chat 的 clarify_answers） */
export interface ClarifyAnswer {
  id: string
  answer: string
}

/** 写盘确认里的一条待人工批准的操作（后端已收窄：不含完整正文） */
export interface ConfirmAction {
  name: string
  description: string
  args: Record<string, unknown>
}

/** 流式对话事件回调 */
export interface StreamHandlers {
  onToken?: (content: string) => void
  onAnswerReset?: () => void
  onDone?: (sessionId: string, citations?: Citation[], artifacts?: TurnArtifact[], answer?: string) => void
  onError?: (message: string) => void
  /** 写盘确认请求（助手要写文件生成资料时），actions 为待批准操作明细 */
  onNeedConfirm?: (info: { sessionId: string; interruptId: string; message: string; actions: ConfirmAction[] }) => void
  /** 澄清反问请求（任务描述不明确时 助手追问用户；作答经 clarify_answers 续跑） */
  onClarify?: (info: { sessionId: string; interruptId: string; questions: ClarifyQuestion[]; maxQuestions: number; error?: string }) => void
  /** 工具调用进度（检索结果等；从前端折叠展示，不混入正文） */
  onTool?: (info: { status: 'start' | 'done'; name: string; id?: string; result_id?: string; content?: string; outcome?: ToolOutcome }) => void
  /** 模型思考/推理内容（前端折叠展示，帮助看清思路） */
  onThought?: (content: string) => void
}

/** 解析单条 SSE 帧（data: {json}）并按 type 分发 */
function handleFrame(raw: string, handlers: StreamHandlers): void {
  const line = raw.trim()
  if (!line.startsWith('data:')) return
  try {
    const ev = JSON.parse(line.slice(5).trim()) as { type: string; [k: string]: unknown }
    switch (ev.type) {
      case 'token':
        handlers.onToken?.((ev.content as string) ?? '')
        break
      case 'answer_reset':
        handlers.onAnswerReset?.()
        break
      case 'done':
        handlers.onDone?.(
          (ev.session_id as string) ?? '',
          (ev.citations as Citation[]) ?? [],
          (ev.artifacts as TurnArtifact[]) ?? [],
          ev.answer_content as string | undefined,
        )
        break
      case 'ask_confirm':
        handlers.onNeedConfirm?.({
          sessionId: (ev.session_id as string) ?? '',
          interruptId: (ev.interrupt_id as string) ?? '',
          message: (ev.message as string) ?? '助手准备写入文件，请确认以下操作：',
          actions: (ev.actions as ConfirmAction[]) ?? [],
        })
        break
      case 'ask_clarify':
        handlers.onClarify?.({
          sessionId: (ev.session_id as string) ?? '',
          interruptId: (ev.interrupt_id as string) ?? '',
          questions: ((ev.questions as ClarifyQuestion[]) ?? []).map((q) => ({
            id: (q.id as string) ?? '',
            question: (q.question as string) ?? '',
            type: q.type === 'open' ? 'open' : 'choice',
            options: q.options ?? [],
            hint: q.hint ?? null,
          })),
          maxQuestions: (ev.max_questions as number) ?? 3,
          error: (ev.error as string) ?? '',
        })
        break
      case 'tool':
        handlers.onTool?.({
          status: ev.status === 'done' ? 'done' : 'start',
          name: (ev.name as string) ?? 'tool',
          id: (ev.id as string) ?? undefined,
          result_id: ev.result_id as string | undefined,
          outcome: ev.outcome as ToolOutcome | undefined,
          content: (ev.content as string) ?? '',
        })
        break
      case 'thought':
        handlers.onThought?.((ev.content as string) ?? '')
        break
      case 'error':
        handlers.onError?.((ev.message as string) ?? '生成答案失败')
        break
    }
  } catch {
    /* 忽略无法解析的帧 */
  }
}

/** 逐块读取 SSE 响应体并分帧回调 */
async function consumeSSE(resp: Response, handlers: StreamHandlers): Promise<void> {
  const reader = resp.body!.getReader()
  const decoder = new TextDecoder()
  let buf = ''
  for (;;) {
    const { done, value } = await reader.read()
    if (done) break
    buf += decoder.decode(value, { stream: true })
    let idx: number
    while ((idx = buf.indexOf('\n\n')) >= 0) {
      handleFrame(buf.slice(0, idx), handlers)
      buf = buf.slice(idx + 2)
    }
  }
  if (buf.trim()) handleFrame(buf, handlers) // 处理无尾随空行的残余帧
}

/**
 * 发起一轮统一助手对话（POST /assistant/chat，SSE）。
 * @param kbId 会话锁定的知识库 ID；null 表示通用对话，不检索本地资料
 * @param query 用户问题或资料生成要求；回应写盘确认/澄清反问时传空串
 * @param sessionId 已有会话 ID；新会话可传前端生成的 uuid，省略则由后端生成
 * @param handlers 事件回调：token 增量 / done(含 session_id) / error
 * @param resume 回应当前中断的审批或澄清
 * @param model 可选：自定义模型配置；缺省走服务端默认模型
 * @param options 本轮的临时会话与联网搜索设置
 * @param signal 可选：切换会话/卸载时中止当前 SSE 流
 */
export async function streamChat(
  kbId: string | null,
  query: string,
  sessionId: string | undefined,
  handlers: StreamHandlers,
  resume?: { interrupt_id: string } & ({ decisions: ('approve' | 'reject')[] } | { clarify_answers: ClarifyAnswer[] }),
  model?: ModelConfig,
  options: { temporary: boolean; web_search_enabled: boolean } = { temporary: false, web_search_enabled: true },
  signal?: AbortSignal,
): Promise<void> {
  const resp = await fetchWithSession(`${API_BASE_URL}/assistant/chat`, {
    method: 'POST',
    headers: { 'Content-Type': 'application/json' },
    signal,
    body: JSON.stringify({
      kb_id: kbId,
      query,
      session_id: sessionId,
      ...resume,
      ...options,
      ...(model ? { model: model.model, context_window: model.context_window, base_url: model.base_url, api_key: model.api_key } : {}),
    }),
  })
  if (!resp.ok || !resp.body) {
    const payload = (await resp.json().catch(() => null)) as { detail?: string } | null
    throw new Error(payload?.detail || `问答失败：HTTP ${resp.status}`)
  }
  await consumeSSE(resp, handlers)
}

/**
 * 获取当前用户的全部会话摘要（最近更新在前）。
 * @param limit 最多返回多少条
 * @returns 会话摘要列表
 */
export async function listSessions(limit = 50): Promise<SessionInfo[]> {
  const { data } = await http.get<SessionInfo[]>('/assistant/sessions', { params: { limit } })
  return data
}

/**
 * 获取某会话的历史消息与知识库范围。
 * @param sessionId 会话 ID
 * @returns 消息列表 + 会话锁定的 kb 范围
 */
export async function fetchHistory(sessionId: string): Promise<HistoryResponse> {
  const { data } = await http.get<HistoryResponse>('/assistant/history', { params: { session_id: sessionId } })
  return data
}

/**
 * 删除单个历史会话（DELETE /assistant/sessions/{session_id}）。
 * @param sessionId 会话 ID
 * 204 = 删除成功；404 = 会话本就不存在，视为已删除（幂等），均不抛错。
 */
export async function deleteSession(sessionId: string): Promise<void> {
  try {
    await http.delete(`/assistant/sessions/${encodeURIComponent(sessionId)}`)
  } catch (err) {
    const status = (err as { response?: { status?: number } })?.response?.status
    if (status === 404) return
    throw err
  }
}

/**
 * 对话分叉：保留截至指定 AI 回答的上下文、附件与产物，创建新会话。
 * @param sessionId 源会话 ID
 * @param turnIndex 分叉点的问答对下标（从 0 开始）
 */
export async function forkSession(
  sessionId: string,
  turnIndex: number,
): Promise<{ session_id: string }> {
  const { data } = await http.post<{ session_id: string }>(
    `/assistant/sessions/${encodeURIComponent(sessionId)}/fork`,
    { turn_index: turnIndex },
  )
  return data
}

/**
 * 选择若干完整问答轮次，另存为新对话（原会话不变）。
 */
export async function trimSession(
  sessionId: string,
  turnIndexes: number[],
): Promise<{ session_id: string }> {
  const { data } = await http.post<{ session_id: string }>(
    `/assistant/sessions/${encodeURIComponent(sessionId)}/trim`,
    { turn_indexes: turnIndexes },
  )
  return data
}

/**
 * 原地截断尾部：只保留前 keepTurns 轮完整问答，删除后续对话。
 */
export async function truncateSession(
  sessionId: string,
  keepTurns: number,
): Promise<{ session_id: string; kept_turns: number }> {
  const { data } = await http.post<{ session_id: string; kept_turns: number }>(
    `/assistant/sessions/${encodeURIComponent(sessionId)}/truncate`,
    { keep_turns: keepTurns },
  )
  return data
}

/**
 * 选择若干整轮问答生成公开分享链接。
 * @param sessionId 当前会话 ID
 * @param turnIndexes 选中的问答对下标（一问一答为最小单元）
 */
export async function createShare(
  sessionId: string,
  turnIndexes: number[],
): Promise<CreateShareResponse> {
  const { data } = await http.post<CreateShareResponse>('/assistant/shares', {
    session_id: sessionId,
    turn_indexes: turnIndexes,
  })
  return data
}

/**
 * 公开读取分享快照；不出示登录态，失败也不触发 401 跳登录。
 */
export async function fetchShare(shareId: string): Promise<ShareResponse> {
  try {
    const { data } = await rawHttp.get<ShareResponse>(`/shares/${encodeURIComponent(shareId)}`)
    return data
  } catch (err) {
    const detail = (err as { response?: { data?: { detail?: string } } })?.response?.data?.detail
    throw new Error(detail || '分享内容加载失败')
  }
}

/** GET /assistant/files 产物文件条目 */
export interface ProductFile {
  filename: string
  rel_path: string
  size: number
}

/**
 * 列出当前会话已生成的产物文件（GET /assistant/files）。
 * @param taskId 会话/任务 ID（即 session_id）
 */
export async function listFiles(taskId: string): Promise<ProductFile[]> {
  const { data } = await http.get<ProductFile[]>('/assistant/files', {
    params: { task_id: taskId },
  })
  return data
}

/**
 * 读取产物文件内容（GET /assistant/file，路径经沙箱校验）。
 * @param taskId 会话/任务 ID（即 session_id）
 * @param path 相对路径
 */
export async function readProductFile(taskId: string, path: string): Promise<string> {
  const { data } = await http.get<{ content: string }>('/assistant/file', {
    params: { task_id: taskId, path },
  })
  return data.content
}

/** 产物预览描述（GET /assistant/file/preview） */
export interface SheetPreview {
  name: string
  rows: string[][]
  truncated: boolean
}

export interface PreviewDescriptor {
  kind: 'markdown' | 'text' | 'table' | 'image' | 'pdf' | 'sheet' | 'download'
  content?: string
  truncated?: boolean
  rows?: string[][]
  sheets?: SheetPreview[]
  url?: string
  download_url?: string
  reason?: string
}

/**
 * 获取产物预览描述；Office 文件由后端转换/缓存 PDF，xlsx 返回工作表网格。
 * URL 字段是后端相对路径，前端用 API_BASE_URL 拼成同源地址。
 */
export async function previewProductFile(taskId: string, path: string, signal?: AbortSignal): Promise<PreviewDescriptor> {
  const { data } = await http.get<PreviewDescriptor>('/assistant/file/preview', {
    signal,
    params: { task_id: taskId, path },
  })
  return data
}

/** 会话附件状态（GET /assistant/attachments） */
export interface AttachmentInfo {
  attachment_id: string
  session_id: string
  filename: string
  kind: string
  status: 'uploaded' | 'parsing' | 'ready' | 'failed'
  pages: number | null
  error: string | null
  size: number
  created_at: string
}

/**
 * 上传会话附件（POST /assistant/attachments）。
 * 返回最终使用的 session_id 与附件状态。
 */
export async function uploadAttachment(
  sessionId: string,
  file: File,
  onProgress?: (percent: number) => void,
): Promise<{ session_id: string; attachment: AttachmentInfo }> {
  const form = new FormData()
  form.append('session_id', sessionId)
  form.append('file', file)
  const { data } = await http.post<{ session_id: string; attachment: AttachmentInfo }>(
    '/assistant/attachments',
    form,
    {
      onUploadProgress: (event) => {
        if (event.total) onProgress?.(Math.round((event.loaded / event.total) * 100))
      },
    },
  )
  return data
}

/** 列出会话附件与解析状态（GET /assistant/attachments）。 */
export async function listAttachments(sessionId: string): Promise<AttachmentInfo[]> {
  const { data } = await http.get<{ items: AttachmentInfo[] }>('/assistant/attachments', {
    params: { session_id: sessionId },
  })
  return data.items
}

/** 删除会话附件（DELETE /assistant/attachments/{id}）。 */
export async function deleteAttachment(sessionId: string, attachmentId: string): Promise<void> {
  await http.delete(`/assistant/attachments/${encodeURIComponent(attachmentId)}`, {
    params: { session_id: sessionId },
  })
}
export async function fetchToolResult(session: string, key: string, offset: number) {
  const { data } = await http.get<{ content: string; next_offset: number | null }>(
    `/assistant/sessions/${encodeURIComponent(session)}/tool-results/${encodeURIComponent(key)}`,
    { params: { offset } },
  )
  return data
}
