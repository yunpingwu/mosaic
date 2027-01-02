<script setup lang="ts">
/**
 * 对话页 · 单知识库问答 / 无知识库通用对话
 * - 全局历史在 App 左侧栏；本页从 ?session= 打开历史，?new= 开新对话，?kb= 预选知识库
 * - 会话首轮发送后锁定知识库；换库请新开对话
 * - 答案支持 markdown 图片引用（![]() → <img>）与换行；后端只返回最近 50 轮
 */
import { computed, nextTick, onBeforeUnmount, onMounted, reactive, ref, shallowRef, watch } from 'vue'
import { useRoute, useRouter } from 'vue-router'
import { useMessage } from 'naive-ui'
import {
  createShare,
  deleteAttachment,
  fetchHistory,
  forkSession,
  listAttachments,
  listFiles,
  previewProductFile,
  streamChat,
  trimSession,
  truncateSession,
  uploadAttachment,
} from '../api/chat'
import type { AttachmentInfo, ClarifyQuestion, ConfirmAction, PreviewDescriptor, ProductFile } from '../api/chat'
import { API_BASE_URL } from '../api/http'
import type { Citation, HistoryMessage, StepItem, ToolOutcome, TurnArtifact } from '../api/types'
import { renderMarkdown } from '../utils/markdown'
import { useAssistantStore } from '../stores/assistant'
import { useAuthStore } from '../stores/auth'
import { useKnowledgeStore } from '../stores/knowledge'
import type { KnowledgeBase } from '../stores/knowledge'
import { useModelsStore } from '../stores/models'

const outcomeLabels: Record<ToolOutcome, string> = {
  success: '成功', empty: '无结果', unchanged: '未变化', partial: '部分完成', pending: '待发布',
  rejected: '已拒绝', cancelled: '已取消', error: '执行失败', unknown: '结果未确认',
}

const route = useRoute()
const router = useRouter()
const modelsStore = useModelsStore()
const assistantStore = useAssistantStore()
const knowledgeStore = useKnowledgeStore()
const authStore = useAuthStore()
const message = useMessage()

/** 从全局侧栏进入时带上的会话 id；新对话为空 */
const sessionFromQuery = computed(() => {
  const v = route.query.session
  return Array.isArray(v) ? v[0] ?? '' : v ?? ''
})

/** 会话锁定的知识库；null = 不使用知识库的通用对话 */
const selectedKb = ref<KnowledgeBase | null>(null)
/** 知识库选择弹层 */
const scopeMenuOpen = ref(false)
const scopeQuery = ref('')
/** 是否已经发过消息：首轮后锁定知识库 */
const sessionStarted = ref(false)

/** 消息流 */
interface ChatMsg {
  role: 'user' | 'assistant'
  content: string
  error?: boolean
  /** 预渲染的 markdown HTML（assistant 消息；流式中由节流定时器更新） */
  html?: string
  /** 处理过程时间线：思考 + 工具结果，按到达顺序穿插（折叠展示在回答上方） */
  steps?: StepItem[]
  /** 本轮知识库引用来源：回答里的 [短 id] 标记映射到卡片编号 */
  citations?: Citation[]
  /** 本轮产物（点击在右侧抽屉预览） */
  artifacts?: TurnArtifact[]
  /** 空会话欢迎语：不是真实回答，不参与分叉/分享/操作行 */
  welcome?: boolean
}
const messages = ref<ChatMsg[]>([])
/** 历史很长时前端只渲染最近 100 条消息；记录被裁掉的完整问答轮数，分享/分叉下标要加回偏移 */
const turnOffset = ref(0)
const isPending = ref(false)
const draft = ref('')
/** 临时会话：不读/不写长期记忆；首轮后与知识库一样锁定 */
const temporarySession = ref(false)
const webSearchEnabled = ref(true)
/** 写盘确认（助手要写文件生成资料时弹出） */
interface ConfirmInfo {
  interruptId: string
  sessionId: string
  message: string
  actions: ConfirmAction[]
}
const selectedActions = ref<boolean[]>([])
const confirmRequest = ref<ConfirmInfo | null>(null)
const isConfirming = ref(false)
/** 澄清反问（任务描述不明确时 助手追问用户；作答后经 clarify_answers 续跑） */
interface ClarifyPanel {
  interruptId: string
  sessionId: string
  questions: ClarifyQuestion[]
  error?: string
}
const clarifyPanel = ref<ClarifyPanel | null>(null)
/** 澄清面板中各问题的作答（key = 问题 id） */
const clarifyAnswers = reactive<Record<string, string>>({})
const isClarifying = ref(false)
/** 当前进行中的一轮对话（供续跑阶段复用其 pending 消息与事件回调） */
interface ActiveTurn {
  options: { temporary: boolean; web_search_enabled: boolean }
  pending: ChatMsg
  handlers: import('../api/chat').StreamHandlers
  controller: AbortController
}
const activeTurn = shallowRef<ActiveTurn | null>(null)
/** 流式渲染节流定时器：每 ~60ms 重渲染一次 markdown，避免逐 token 全量解析 */
let renderTimer: number | undefined

/** 把回答里的 [ch_xxxxxxxx] 短 id 标记渲染成上标来源编号；未命中的标记保持原样。 */
function renderAnswer(content: string, citations?: Citation[]): string {
  if (!citations?.length) return renderMarkdown(content)
  const indexById = new Map(citations.map((citation, index) => [citation.id, index + 1]))
  const decorated = content.replace(/\[(ch_[A-Za-z0-9]{4,20})\]/g, (raw, id: string) => {
    const number = indexById.get(id)
    return number ? `<sup class="cite-ref" title="来源 ${number}">[${number}]</sup>` : raw
  })
  return renderMarkdown(decorated)
}

/** 节流渲染：单轮内多次调用被合并为每 ~60ms 一次 */
function scheduleRender(pending: ChatMsg): void {
  if (renderTimer === undefined) {
    renderTimer = window.setTimeout(() => {
      renderTimer = undefined
      pending.html = renderAnswer(pending.content, pending.citations)
    }, 60)
  }
}

/** 立即终止并执行最后一次完整渲染（收尾用） */
function flushRender(pending: ChatMsg): void {
  if (renderTimer !== undefined) {
    window.clearTimeout(renderTimer)
    renderTimer = undefined
  }
  pending.html = renderAnswer(pending.content, pending.citations)
}

/** 产物预览目标：列表项与会话末尾产物卡片都只需文件名 + 相对路径 */
type PreviewTarget = Pick<ProductFile, 'filename' | 'rel_path'>
/** 右侧产物抽屉：null 关闭；list 产物列表；preview 文件预览。默认不展示，点击按钮才查询 */
const drawerMode = ref<'list' | 'preview' | null>(null)
const drawerOpen = computed(() => drawerMode.value !== null)
/** 当前对话生成的资料文件（GET /assistant/files，仅打开列表/刷新时请求） */
const products = ref<ProductFile[]>([])
const isProductsLoading = ref(false)
const productsError = ref('')
/** 产物预览：文件、后端描述与加载状态（右侧抽屉内展示） */
const previewFile = ref<PreviewTarget | null>(null)
const previewData = ref<PreviewDescriptor | null>(null)
const previewLoading = ref(false)
const previewError = ref('')
const previewSheet = ref(0)
/** 当前会话 ID（新会话在进入页面时即生成） */
const currentSessionId = ref('')
/** 加载历史中（切换会话时的短暂状态） */
const isHistoryLoading = ref(false)

/** 后端返回的是 /assistant/... 相对路径；统一拼上 /api 基址 */
function apiUrl(path: string): string {
  return path.startsWith('http') ? path : `${API_BASE_URL}${path}`
}

const previewPath = computed(() => previewFile.value?.rel_path ?? '')
const previewSrc = computed(() => (previewData.value?.url ? apiUrl(previewData.value.url) : ''))
const downloadSrc = computed(() =>
  previewData.value?.download_url ? apiUrl(previewData.value.download_url) : '',
)
/** 预览请求失败时仍给一个下载入口（raw 接口不依赖预览描述） */
const fallbackDownload = computed(() => {
  if (!previewFile.value || !currentSessionId.value) return ''
  const params = new URLSearchParams({
    task_id: currentSessionId.value,
    path: previewFile.value.rel_path,
    download: '1',
  })
  return apiUrl(`/assistant/file/raw?${params.toString()}`)
})
const downloadHref = computed(() => downloadSrc.value || fallbackDownload.value)
const activeSheet = computed(() => previewData.value?.sheets?.[previewSheet.value] ?? null)

/** 会话附件：首次读取时解析 */
const attachments = ref<AttachmentInfo[]>([])
const attachmentError = ref('')
const isUploading = ref(false)
const uploadProgress = ref(0)
const attachmentInput = ref<HTMLInputElement | null>(null)

const ATTACHMENT_ACCEPT = '.pdf,.docx,.pptx,.xlsx,.md,.markdown,.txt,.text,.html,.htm,.csv,.png,.jpg,.jpeg,.webp'
const ATTACHMENT_SUFFIXES = new Set(ATTACHMENT_ACCEPT.split(','))
const ATTACHMENT_MAX_MB = 50
const ATTACHMENT_MAX_FILES = 10

/** 原件上传完成即可发送 */
const canSend = computed(
  () =>
    !!draft.value.trim() &&
    !isUploading.value &&
    !(isPending.value && !clarifyPanel.value) &&
    !isHistoryLoading.value,
)
const sendLabel = computed(() => {
  if (isPending.value && !clarifyPanel.value) return '思考中'
  if (isUploading.value) return '上传中'
  return '发送'
})

/** 模型选择（本地偏好，来自 Pinia models store）：切换/新增模型；activeModelId 为 null 表示服务端默认 */
const modelMenuOpen = ref(false)
/** 新增模型表单 */
const newLabel = ref('')
const newModelName = ref('')
const newBaseUrl = ref('')
const newApiKey = ref('')
const newContextWindow = ref<number | ''>('')
const modelError = ref('')

/** 当前模型展示名（无自定义模型显示「默认模型」） */
const activeModelLabel = computed(() => modelsStore.activeLabel)

/** 当前选中的模型实体（null = 服务端默认，请求时不带模型字段） */
function currentModel(): import('../api/types').ModelConfig | undefined {
  return modelsStore.activeModel ?? undefined
}

/** 消息区 / 输入框引用 */
const messageStage = ref<HTMLElement | null>(null)
const messageBody = ref<HTMLElement | null>(null)
const inputEl = ref<HTMLTextAreaElement | null>(null)

/** 左侧提问定位条：鼠标悬停预览（内容过长时由 CSS 截断） */
const railHover = ref<{ index: number; content: string; top: number } | null>(null)
const activeQuestionIndex = ref<number | null>(null)

/** 消息区左侧每个用户提问的位置标记 */
const questionMarkers = computed(() =>
  messages.value
    .map((msg, index) => ({ msg, index }))
    .filter(({ msg }) => msg.role === 'user'),
)

interface TurnPair {
  userIndex: number
  assistantIndex: number
  question: string
  answer: string
}

/** 统计一组消息里的完整问答对数（与后端配对口径一致） */
function countMessageTurns(list: ChatMsg[]): number {
  let count = 0
  let pendingUser = false
  for (const msg of list) {
    if (msg.role === 'user') {
      pendingUser = true
    } else if (msg.role === 'assistant' && !msg.welcome && !msg.error && pendingUser) {
      count += 1
      pendingUser = false
    }
  }
  return count
}

/**
 * 已完成问答对（一问一答为一轮）：与后端分享/分叉的 turn_index 同口径。
 * 欢迎语与错误气泡不算回答；末尾未完成的提问不参与配对。
 */
const messageTurns = computed<TurnPair[]>(() => {
  const pairs: TurnPair[] = []
  let pendingUser: number | null = null
  messages.value.forEach((msg, index) => {
    if (msg.role === 'user') {
      pendingUser = index
      return
    }
    if (msg.role === 'assistant' && !msg.welcome && !msg.error && pendingUser !== null) {
      const userIndex = pendingUser
      pairs.push({
        userIndex,
        assistantIndex: index,
        question: messages.value[userIndex].content,
        answer: msg.content,
      })
      pendingUser = null
    }
  })
  return pairs
})

/** 分叉/分享操作状态 */
const isForking = ref(false)
const shareDialogOpen = ref(false)
const shareSelected = ref<boolean[]>([])
const shareCreating = ref(false)
const shareError = ref('')
const shareLink = ref('')
const allTurnsSelected = computed(
  () =>
    messageTurns.value.length > 0 &&
    shareSelected.value.length === messageTurns.value.length &&
    shareSelected.value.every(Boolean),
)
const selectedTurnCount = computed(() => shareSelected.value.filter(Boolean).length)

function turnIndexOfMessage(messageIndex: number): number {
  return messageTurns.value.findIndex((turn) => turn.assistantIndex === messageIndex)
}

/** 欢迎语/错误气泡不展示操作行；AI 还在流式输出且没有正文时也先不出现 */
function hasMessageActions(msg: ChatMsg): boolean {
  if (msg.error || msg.welcome) return false
  if (msg.role === 'user') return true
  return !!msg.content
}

/** 点击左侧横杠：滚到对应提问并高亮（只滚消息容器，不动整页） */
function scrollToQuestion(index: number): void {
  const container = messageBody.value
  const target = container?.querySelector<HTMLElement>(`[data-msg-index="${index}"]`)
  if (!container || !target) return
  const delta = target.getBoundingClientRect().top - container.getBoundingClientRect().top
  container.scrollTo({ top: container.scrollTop + delta - 12, behavior: 'smooth' })
  activeQuestionIndex.value = index
}

function showRailPreview(event: Event, marker: { index: number; msg: ChatMsg }): void {
  const stage = messageStage.value?.getBoundingClientRect()
  const rect = (event.currentTarget as HTMLElement).getBoundingClientRect()
  railHover.value = {
    index: marker.index,
    content: marker.msg.content.trim() || '（空提问）',
    top: stage ? rect.top - stage.top + rect.height / 2 : 0,
  }
}

function hideRailPreview(): void {
  railHover.value = null
}

/** 复制文本（clipboard 不可用时退回流式 textarea） */
async function copyText(text: string): Promise<void> {
  if (!text) return
  try {
    await navigator.clipboard.writeText(text)
  } catch {
    const textarea = document.createElement('textarea')
    textarea.value = text
    textarea.style.position = 'fixed'
    textarea.style.opacity = '0'
    document.body.appendChild(textarea)
    textarea.select()
    document.execCommand('copy')
    textarea.remove()
  }
}

async function copyMessage(msg: ChatMsg): Promise<void> {
  if (!msg.content) return
  // 复制时把内部引用短 id 换成页面上的来源编号，避免把 [ch_xxx] 复制出去
  let text = msg.content
  if (msg.role === 'assistant' && msg.citations?.length) {
    const indexById = new Map(msg.citations.map((citation, index) => [citation.id, index + 1]))
    text = text.replace(/\[(ch_[A-Za-z0-9]{4,20})\]/g, (raw, id: string) => {
      const number = indexById.get(id)
      return number ? `[${number}]` : raw
    })
  }
  await copyText(text)
  message.success('已复制')
}

/** 对话分叉：保留截至该 AI 回答的上下文到新会话并打开 */
async function forkFromAssistant(messageIndex: number): Promise<void> {
  const turnIndex = turnIndexOfMessage(messageIndex)
  if (turnIndex < 0 || !currentSessionId.value || isPending.value || isForking.value) return
  isForking.value = true
  try {
    const result = await forkSession(currentSessionId.value, turnOffset.value + turnIndex)
    closeShareDialog()
    void assistantStore.refresh()
    await router.push({ name: 'chat', query: { session: result.session_id } })
    message.success('已分叉到新对话')
  } catch (err) {
    message.error((err as Error).message)
  } finally {
    isForking.value = false
  }
}

function openShareDialog(): void {
  if (!currentSessionId.value || isPending.value) return
  shareError.value = ''
  shareLink.value = ''
  shareSelected.value = messageTurns.value.map(() => true)
  shareDialogOpen.value = true
}

function closeShareDialog(): void {
  shareDialogOpen.value = false
  shareCreating.value = false
  shareError.value = ''
  shareLink.value = ''
  shareSelected.value = []
}

function toggleAllShare(event: Event): void {
  const checked = (event.target as HTMLInputElement).checked
  shareSelected.value = messageTurns.value.map(() => checked)
}

async function submitShare(): Promise<void> {
  if (!currentSessionId.value || shareCreating.value) return
  const indexes = shareSelected.value
    .map((checked, index) => (checked ? turnOffset.value + index : -1))
    .filter((index) => index >= 0)
  if (!indexes.length) {
    shareError.value = '请至少选择一组对话'
    return
  }
  shareCreating.value = true
  shareError.value = ''
  try {
    const result = await createShare(currentSessionId.value, indexes)
    shareLink.value = `${window.location.origin}/share/${result.share_id}`
  } catch (err) {
    shareError.value = (err as Error).message
  } finally {
    shareCreating.value = false
  }
}

async function copyShareLink(): Promise<void> {
  if (!shareLink.value) return
  await copyText(shareLink.value)
  message.success('分享链接已复制')
}

/** 对话裁剪：选择轮次另存为新对话 / 原地截断尾部 */
const trimDialogOpen = ref(false)
const trimMode = ref<'extract' | 'truncate'>('extract')
const trimSelected = ref<boolean[]>([])
const trimCutoff = ref(-1)
const trimBusy = ref(false)
const trimError = ref('')
const trimConfirming = ref(false)
const allTrimSelected = computed(
  () =>
    messageTurns.value.length > 0 &&
    trimSelected.value.length === messageTurns.value.length &&
    trimSelected.value.every(Boolean),
)
const trimSelectedCount = computed(() => trimSelected.value.filter(Boolean).length)

function openTrimDialog(): void {
  if (!currentSessionId.value || isPending.value || isHistoryLoading.value || !messageTurns.value.length) return
  trimMode.value = 'extract'
  trimSelected.value = messageTurns.value.map(() => true)
  trimCutoff.value = messageTurns.value.length >= 2 ? messageTurns.value.length - 2 : -1
  trimError.value = ''
  trimConfirming.value = false
  trimDialogOpen.value = true
}

function closeTrimDialog(): void {
  trimDialogOpen.value = false
  trimBusy.value = false
  trimError.value = ''
  trimConfirming.value = false
}

function setTrimMode(mode: 'extract' | 'truncate'): void {
  trimMode.value = mode
  trimError.value = ''
  trimConfirming.value = false
}

function toggleAllTrim(event: Event): void {
  const checked = (event.target as HTMLInputElement).checked
  trimSelected.value = messageTurns.value.map(() => checked)
}

function selectTrimCutoff(index: number): void {
  trimCutoff.value = index
  trimConfirming.value = false
  trimError.value = ''
}

async function submitTrimExtract(): Promise<void> {
  if (!currentSessionId.value || trimBusy.value) return
  const indexes = trimSelected.value
    .map((checked, index) => (checked ? turnOffset.value + index : -1))
    .filter((index) => index >= 0)
  if (!indexes.length) {
    trimError.value = '请至少选择一轮要保留的对话'
    return
  }
  trimBusy.value = true
  trimError.value = ''
  try {
    const result = await trimSession(currentSessionId.value, indexes)
    closeTrimDialog()
    void assistantStore.refresh()
    await router.push({ name: 'chat', query: { session: result.session_id } })
    message.success('已另存为新对话')
  } catch (err) {
    trimError.value = (err as Error).message
  } finally {
    trimBusy.value = false
  }
}

function requestTruncate(): void {
  if (trimCutoff.value < 0) return
  trimConfirming.value = true
}

async function submitTruncate(): Promise<void> {
  if (!currentSessionId.value || trimBusy.value || trimCutoff.value < 0) return
  const sessionId = currentSessionId.value
  const keepTurns = turnOffset.value + trimCutoff.value + 1
  trimBusy.value = true
  trimError.value = ''
  try {
    await truncateSession(sessionId, keepTurns)
    closeTrimDialog()
    void assistantStore.refresh()
    await openSession(sessionId, true)
    message.success('已截断后续对话')
  } catch (err) {
    trimError.value = (err as Error).message
  } finally {
    trimBusy.value = false
  }
}

/** 欢迎语（空会话时展示） */
const WELCOME = '你好，我是你的通用助手。你可以直接提问、让我查资料、写文档或做计划；也可以点左下角「+」选择知识库，让我基于你的资料来回答。'

/** 滚动到底部 */
async function scrollToBottom(): Promise<void> {
  await nextTick()
  if (messageBody.value) messageBody.value.scrollTop = messageBody.value.scrollHeight
}

/** 生成新会话 ID */
function newSessionId(): string {
  return crypto.randomUUID()
}

/** 附件状态文案：解析中 / 失败 / 就绪（就绪时带页数）。 */
function attachmentStatusText(item: AttachmentInfo): string {
  if (item.status === 'uploaded') return '已上传'
  if (item.status === 'parsing') return '解析中'
  if (item.status === 'failed') return '解析失败'
  return item.pages ? `已就绪 · ${item.pages} 页` : '已就绪'
}

/** 切会话/新建会话时清空附件状态，不取消已在途的上传（响应会按 session 丢弃）。 */
function resetAttachments(): void {
  attachments.value = []
  attachmentError.value = ''
  isUploading.value = false
  uploadProgress.value = 0
}

/** 打开历史会话时加载已上传附件（会话级，不随轮次清空）。 */
async function loadSessionAttachments(sessionId: string): Promise<void> {
  if (!sessionId) {
    resetAttachments()
    return
  }
  try {
    const items = await listAttachments(sessionId)
    if (sessionId !== currentSessionId.value) return
    attachments.value = items
    attachmentError.value = ''
  } catch (err) {
    attachmentError.value = (err as Error).message
  }
}

function pickAttachments(): void {
  attachmentInput.value?.click()
}

function attachmentSuffix(name: string): string {
  const index = name.lastIndexOf('.')
  return index >= 0 ? name.slice(index).toLowerCase() : ''
}

async function onAttachmentPicked(event: Event): Promise<void> {
  const input = event.target as HTMLInputElement
  const files = Array.from(input.files ?? [])
  input.value = '' // 允许再次选择同一文件
  if (!files.length) return

  const remaining = ATTACHMENT_MAX_FILES - attachments.value.length
  if (remaining <= 0) {
    message.warning(`单会话最多 ${ATTACHMENT_MAX_FILES} 个附件`)
    return
  }

  const accepted: File[] = []
  for (const file of files) {
    if (!ATTACHMENT_SUFFIXES.has(attachmentSuffix(file.name))) {
      message.warning(`暂不支持该格式：${file.name}`)
      continue
    }
    if (file.size > ATTACHMENT_MAX_MB * 1024 * 1024) {
      message.warning(`${file.name} 超过 ${ATTACHMENT_MAX_MB}MB`)
      continue
    }
    if (accepted.length >= remaining) {
      message.warning(`单会话最多 ${ATTACHMENT_MAX_FILES} 个附件`)
      break
    }
    accepted.push(file)
  }
  for (const file of accepted) await uploadOne(file)
}

async function uploadOne(file: File): Promise<void> {
  const sessionId = currentSessionId.value || newSessionId()
  currentSessionId.value = sessionId
  isUploading.value = true
  uploadProgress.value = 0
  attachmentError.value = ''
  try {
    const result = await uploadAttachment(sessionId, file, (percent) => {
      if (sessionId === currentSessionId.value) uploadProgress.value = percent
    })
    if (sessionId !== currentSessionId.value) return
    if (result.session_id !== currentSessionId.value) currentSessionId.value = result.session_id
    const existing = attachments.value.findIndex(
      (item) => item.attachment_id === result.attachment.attachment_id,
    )
    if (existing >= 0) attachments.value[existing] = result.attachment
    else attachments.value.push(result.attachment)
  } catch (err) {
    if (sessionId === currentSessionId.value) {
      attachmentError.value = (err as Error).message
      message.error((err as Error).message)
    }
  } finally {
    if (sessionId === currentSessionId.value) {
      isUploading.value = false
      uploadProgress.value = 0
    }
  }
}

async function removeAttachment(item: AttachmentInfo): Promise<void> {
  const sessionId = currentSessionId.value
  if (!sessionId) return
  try {
    await deleteAttachment(sessionId, item.attachment_id)
    if (sessionId !== currentSessionId.value) return
    attachments.value = attachments.value.filter((entry) => entry.attachment_id !== item.attachment_id)
    attachmentError.value = ''
  } catch (err) {
    attachmentError.value = (err as Error).message
    message.error((err as Error).message)
  }
}

/** 拉取当前会话产物列表（只在用户打开产物抽屉或点刷新时请求，不做轮询） */
async function loadProducts(): Promise<void> {
  const sessionId = currentSessionId.value
  if (!sessionId) {
    products.value = []
    return
  }
  isProductsLoading.value = true
  productsError.value = ''
  try {
    const items = await listFiles(sessionId)
    if (sessionId !== currentSessionId.value) return
    products.value = items
  } catch (err) {
    if (sessionId === currentSessionId.value) productsError.value = (err as Error).message
  } finally {
    if (sessionId === currentSessionId.value) isProductsLoading.value = false
  }
}

/** 清空预览状态（不影响抽屉里的产物列表） */
function resetPreview(): void {
  previewFile.value = null
  previewData.value = null
  previewError.value = ''
  previewLoading.value = false
  previewSheet.value = 0
}

/** 关闭右侧产物抽屉：顺带复位预览，避免下次打开残留旧文件 */
function closeDrawer(): void {
  drawerMode.value = null
  resetPreview()
}

/** 打开产物列表抽屉：默认不展示，点击按钮时才查询 */
function openProductList(): void {
  resetPreview()
  drawerMode.value = 'list'
  void loadProducts()
}

/** 顶栏「产物」按钮：列表已开则收起，否则弹出并查询 */
function toggleProducts(): void {
  if (drawerMode.value === 'list') closeDrawer()
  else openProductList()
}

/** 打开产物预览抽屉：文本/表格/工作表直接渲染，PDF 用 iframe，Office 由后端转 PDF */
async function openPreview(p: PreviewTarget): Promise<void> {
  const sessionId = currentSessionId.value
  if (!sessionId) return
  previewFile.value = p
  previewData.value = null
  previewError.value = ''
  previewSheet.value = 0
  previewLoading.value = true
  drawerMode.value = 'preview'
  try {
    const data = await previewProductFile(sessionId, p.rel_path)
    if (sessionId !== currentSessionId.value || previewFile.value?.rel_path !== p.rel_path) return
    previewData.value = data
  } catch (err) {
    if (sessionId !== currentSessionId.value || previewFile.value?.rel_path !== p.rel_path) return
    previewError.value = (err as Error).message
  } finally {
    if (sessionId === currentSessionId.value && previewFile.value?.rel_path === p.rel_path) {
      previewLoading.value = false
    }
  }
}

/** 产物格式角标（后端给了 format 就用它，否则从文件名后缀推） */
function artifactFormat(a: TurnArtifact): string {
  const ext = (a.format || a.filename.split('.').pop() || '').trim()
  return ext ? ext.toUpperCase() : '文件'
}

/** 中止当前轮：切会话/新对话时避免旧 SSE 继续往新页面写 token。 */
function abortActiveTurn(): void {
  activeTurn.value?.controller.abort()
  activeTurn.value = null
  isPending.value = false
  confirmRequest.value = null
  isConfirming.value = false
  clarifyPanel.value = null
  isClarifying.value = false
}

/** 把 kb_id/name 转成侧栏与选择器共用的 KB 对象；详情页直链时知识库可能还没加载。 */
function fallbackKb(id: string | null, name: string | null): KnowledgeBase | null {
  if (!id) return null
  return (
    knowledgeStore.byId(id) ?? {
      id,
      name: name || '知识库',
      description: '',
      status: 'active',
      documentCount: 0,
      createdAt: '',
      updatedAt: '',
    }
  )
}

/** 从 ?kb= 读取预选知识库（知识库详情页「用它对话」入口）。 */
function kbFromQuery(): KnowledgeBase | null {
  const raw = route.query.kb
  const id = Array.isArray(raw) ? raw[0] : raw
  return id ? fallbackKb(id, null) : null
}

/** 开始一个全新会话（空历史）；preselect 为空时读 ?kb=。 */
function startNewSession(preselect: KnowledgeBase | null = null): void {
  abortActiveTurn()
  currentSessionId.value = newSessionId()
  resetAttachments()
  messages.value = [{ role: 'assistant', content: WELCOME, html: renderMarkdown(WELCOME), welcome: true }]
  turnOffset.value = 0
  activeQuestionIndex.value = null
  hideRailPreview()
  closeShareDialog()
  closeTrimDialog()
  products.value = []
  productsError.value = ''
  closeDrawer()
  isPending.value = false
  sessionStarted.value = false
  selectedKb.value = preselect ?? kbFromQuery()
  scopeMenuOpen.value = false
  scopeQuery.value = ''
  temporarySession.value = false
  webSearchEnabled.value = true
  isHistoryLoading.value = false
  void scrollToBottom()
  inputEl.value?.focus()
}

/** 顶栏「新建会话」：保留当前知识库，清掉 URL 上的 session。 */
function startFreshSession(): void {
  const kb = selectedKb.value
  startNewSession(kb)
  if (!route.query.session) return
  const query = { ...route.query }
  delete query.session
  void router.replace({ name: 'chat', query })
}

/** 打开一个历史会话：加载最近消息与锁定的知识库范围。 */
async function openSession(sessionId: string, force = false): Promise<void> {
  if (sessionId === currentSessionId.value && !force) return
  abortActiveTurn()
  currentSessionId.value = sessionId
  activeQuestionIndex.value = null
  hideRailPreview()
  closeShareDialog()
  closeTrimDialog()
  closeDrawer()
  products.value = []
  productsError.value = ''
  resetAttachments()
  void loadSessionAttachments(sessionId)
  sessionStarted.value = true
  selectedKb.value = null
  isHistoryLoading.value = true
  try {
    const history = await fetchHistory(sessionId)
    if (currentSessionId.value !== sessionId) return
    webSearchEnabled.value = history.web_search_enabled !== false
    selectedKb.value = fallbackKb(history.kb_id, history.kb_name)
    temporarySession.value = history.memory_enabled === false
    // 后端已限制 50 轮，前端再切片兜底；历史无欢迎语；assistant 消息预渲染 markdown
    const allMessages = history.messages.map(
      (m: HistoryMessage): ChatMsg => ({
        role: m.role,
        content: m.content,
        error: false,
        html: m.role === 'assistant' ? renderAnswer(m.content, m.citations) : undefined,
        steps: m.role === 'assistant' ? (m.steps ?? []) : [],
        citations: m.role === 'assistant' ? (m.citations ?? []) : undefined,
        artifacts: m.role === 'assistant' ? (m.artifacts ?? []) : undefined,
      }),
    )
    const visibleMessages = allMessages.slice(-100)
    turnOffset.value = Math.max(countMessageTurns(allMessages) - countMessageTurns(visibleMessages), 0)
    messages.value = visibleMessages
    if (!messages.value.length) {
      messages.value.push({ role: 'assistant', content: WELCOME, html: renderMarkdown(WELCOME), welcome: true })
    }
  } catch (err) {
    if (currentSessionId.value !== sessionId) return
    webSearchEnabled.value = false
    messages.value = [{ role: 'assistant', content: (err as Error).message, error: true }]
  } finally {
    if (currentSessionId.value === sessionId) {
      isHistoryLoading.value = false
      await scrollToBottom()
      inputEl.value?.focus()
    }
  }
}

/** 会话首轮后锁定知识库；流式/中断期间也不允许改。 */
const canChangeScope = computed(
  () =>
    !sessionStarted.value &&
    !isPending.value &&
    !isHistoryLoading.value &&
    !confirmRequest.value &&
    !clarifyPanel.value,
)

/** 输入框左下角的知识库选择弹层：按名称过滤。 */
const filteredKbs = computed(() => {
  const keyword = scopeQuery.value.trim().toLowerCase()
  if (!keyword) return knowledgeStore.sortedBases
  return knowledgeStore.sortedBases.filter((kb) =>
    `${kb.name} ${kb.description}`.toLowerCase().includes(keyword),
  )
})

const inputPlaceholder = computed(() => {
  if (clarifyPanel.value) return '也可直接输入新问题，自动取消本轮澄清'
  return selectedKb.value
    ? `关于《${selectedKb.value.name}》，想问点什么？`
    : '直接输入问题；也可点左下角 + 选择知识库'
})

const scopeButtonLabel = computed(
  () => selectedKb.value?.name || (sessionStarted.value ? '通用对话' : '添加知识库'),
)

function toggleScopeMenu(): void {
  if (!canChangeScope.value) return
  scopeMenuOpen.value = !scopeMenuOpen.value
  modelMenuOpen.value = false
  if (scopeMenuOpen.value) {
    scopeQuery.value = ''
    // 打开弹层时拉一次最新 KB 列表，避免别的页面刚创建/删除后看到旧数据
    void knowledgeStore.refresh().catch(() => {})
  }
}

function selectKb(kb: KnowledgeBase): void {
  selectedKb.value = kb
  scopeMenuOpen.value = false
  scopeQuery.value = ''
}

function clearKb(): void {
  selectedKb.value = null
  scopeMenuOpen.value = false
  scopeQuery.value = ''
  // 清掉入口带来的 ?kb=，否则下一次新建会话又会把它预选回来
  if (route.query.kb) {
    const query = { ...route.query }
    delete query.kb
    void router.replace({ name: 'chat', query })
  }
}

/** 图片加载失败时隐藏（不再显示裂图图标），并补一个占位提示。
 *  绑定在消息容器上（@error.capture）：error 事件不冒泡但可被捕获阶段捕获，
 *  因此能覆盖 v-html 渲染出的 <img>，且无需内联 onerror（防 XSS 面）。 */
function handleImgError(e: Event): void {
  const el = e.target as HTMLImageElement
  el.style.display = 'none'
  const tip = document.createElement('span')
  tip.className = 'msg-img-fallback'
  tip.textContent = '(图片加载失败)'
  el.after(tip)
}

/** 结束当前轮：收尾渲染、复位状态、允许聚焦输入 */
async function finishTurn(): Promise<void> {
  if (currentSessionId.value && attachments.value.length) void loadSessionAttachments(currentSessionId.value)
  const turn = activeTurn.value
  if (turn) flushRender(turn.pending) // 取消节流定时器并做最后一次完整渲染
  isPending.value = false
  confirmRequest.value = null
  isConfirming.value = false
  clarifyPanel.value = null
  isClarifying.value = false
  activeTurn.value = null
  await scrollToBottom()
  inputEl.value?.focus()
}

/** 处理一轮 chat（含后续续跑）共用的推理逻辑 */
function buildHandlers(pending: ChatMsg) {
  return {
    onToken: (content: string) => {
      pending.content += content
      scheduleRender(pending)
      void scrollToBottom()
    },
    onAnswerReset: () => {
      pending.content = ''
      flushRender(pending)
    },
    onDone: (sessionId: string, citations?: Citation[], artifacts?: TurnArtifact[], answer?: string) => {
      if (answer !== undefined) pending.content = answer
      currentSessionId.value = sessionId
      sessionStarted.value = true
      // done 才带回完整引用表：补进消息并立即重渲染，回答里的 [短 id] 才能变成来源编号
      pending.citations = citations ?? pending.citations ?? []
      // 本轮产物由后端回溯 checkpoint 汇总，确认续跑前的写文件也不会漏
      pending.artifacts = artifacts ?? []
      flushRender(pending)
      // 新会话首轮后入列 / 已有会话标题与时间更新
      void assistantStore.refresh()
      // URL 写回 session（去掉 new），刷新后能恢复同一会话
      const query = { ...route.query }
      delete query.new
      query.session = sessionId
      void router.replace({ name: 'chat', query })
    },
    onError: (message: string) => {
      pending.content = message
      pending.error = true
    },
    onNeedConfirm: (info: ConfirmInfo) => {
      // 停在写盘确认：保持 isPending，弹出确认卡片（含每条操作的路径与预览），等待用户允许/拒绝后
      selectedActions.value = info.actions.map(() => true)
      confirmRequest.value = info
      isConfirming.value = false
    },
    onClarify: (info: ClarifyPanel) => {
      // 停在澄清反问：弹出作答面板，等待用户作答（或直接输入新问题取消本轮澄清）
      clarifyPanel.value = info
      // 校验失败重问时清空旧作答，按错误提示重填
      Object.keys(clarifyAnswers).forEach((k) => delete clarifyAnswers[k])
      isClarifying.value = false
      void scrollToBottom()
    },
    // 思考与工具结果按到达顺序推入同一时间线：流式思考分片合并进上一条 thought，
    // 工具结果单独成步，前端按顺序渲染即可实现"思考→检索→思考→回答"穿插
    onThought: (content: string) => {
      if (!content) return
      const steps = (pending.steps ??= [])
      const last = steps[steps.length - 1]
      if (last && last.type === 'thought') last.content += content
      else steps.push({ type: 'thought', content })
    },
    onTool: (info: { status: 'start' | 'done'; name: string; id?: string; content?: string; outcome?: ToolOutcome }) => {
      if (info.status !== 'done') return
      const steps = (pending.steps ??= [])
      const step: StepItem = { type: 'tool', name: info.name, content: info.content, id: info.id, outcome: info.outcome }
      // Python 发布确认沿用原消息 ID，更新待发布记录。
      const index = info.id ? steps.findIndex(s => s.type === 'tool' && s.id === info.id) : -1
      if (index < 0) steps.push(step)
      else steps[index] = step
    },
  }
}

/** 发送一轮对话（SSE 流式：答案打字机 + 里程碑可确认写文件/回答澄清） */
async function send(): Promise<void> {
  const query = draft.value.trim()
  if (!query) return
  if (isUploading.value) {
    message.warning('附件正在上传，请稍候')
    return
  }
  // 正常执行中禁止打断；停在澄清反问时允许直接输入新问题（后端自动取消本轮澄清再跑新问题）
  if (isPending.value && !clarifyPanel.value) return

  // 停在澄清反问却发新问题：清掉旧轮空占位，作为全新一轮发送
  if (clarifyPanel.value) {
    const turn = activeTurn.value
    if (turn && !turn.pending.content) {
      const idx = messages.value.indexOf(turn.pending)
      if (idx >= 0) messages.value.splice(idx, 1)
    }
    activeTurn.value = null
    clarifyPanel.value = null
    isClarifying.value = false
  }

  draft.value = ''
  sessionStarted.value = true
  scopeMenuOpen.value = false
  messages.value.push({ role: 'user', content: query })
  // 占位消息：reactive 包装，token 逐字追加到 content（打字机效果）
  const pending = reactive<ChatMsg>({ role: 'assistant', content: '', html: '' })
  messages.value.push(pending)
  const handlers = buildHandlers(pending)
  const turn: ActiveTurn = {
    pending, handlers, controller: new AbortController(),
    options: { temporary: temporarySession.value, web_search_enabled: webSearchEnabled.value },
  }
  activeTurn.value = turn
  isPending.value = true
  confirmRequest.value = null
  isConfirming.value = false
  await scrollToBottom()

  try {
    await streamChat(
      selectedKb.value?.id ?? null,
      query,
      currentSessionId.value || undefined,
      handlers,
      undefined,
      currentModel(),
      turn.options,
      turn.controller.signal,
    )
    if (activeTurn.value !== turn) return
    // 若因写盘确认/澄清反问被中断，后端发对应事件后即结束本流；此处不结束，等待用户回应
    if (!confirmRequest.value && !clarifyPanel.value) await finishTurn()
  } catch (err) {
    if (activeTurn.value !== turn || (err as Error).name === 'AbortError') return
    pending.content = (err as Error).message
    pending.error = true
    await finishTurn()
  }
}

/** 提交澄清作答：收集各问题答案（选项 method 或自定义文本）经 clarify_answers 续跑 */
async function submitClarify(): Promise<void> {
  const panel = clarifyPanel.value
  const turn = activeTurn.value
  if (!panel || !turn || isClarifying.value) return

  const answers = panel.questions.map((q) => ({ id: q.id, answer: clarifyAnswers[q.id]?.trim() ?? '' }))
  if (answers.some((a) => !a.answer)) {
    message.warning('请完成所有澄清问题后再提交')
    return
  }
  isClarifying.value = true
  clarifyPanel.value = null // 立即隐藏面板：一次提交即进入处理中，不再残留
  try {
    await streamChat(
      selectedKb.value?.id ?? null,
      '',
      panel.sessionId,
      turn.handlers,
      { interrupt_id: panel.interruptId, clarify_answers: answers },
      currentModel(),
      turn.options,
      turn.controller.signal,
    )
    if (activeTurn.value !== turn) return
    // 续跑途中可能再弹新澄清/写盘确认；均无则正常收尾
    if (!confirmRequest.value && !clarifyPanel.value) await finishTurn()
  } catch (err) {
    if (activeTurn.value !== turn || (err as Error).name === 'AbortError') return
    turn.pending.content = (err as Error).message
    turn.pending.error = true
    await finishTurn()
  }
}

/** 写盘确认的续跑：以 decision 走 /assistant/chat 续跑同一线程（已无独立 resume 端点） */
async function resumeTurn(approved: boolean): Promise<void> {
  const turn = activeTurn.value
  const request = confirmRequest.value
  if (!turn || !request?.sessionId || isConfirming.value) return

  isConfirming.value = true
  confirmRequest.value = null // 立即隐藏确认条：一次点击即进入处理中，不再残留
  try {
    await streamChat(
      selectedKb.value?.id ?? null,
      '',
      request.sessionId,
      turn.handlers,
      { interrupt_id: request.interruptId, decisions: selectedActions.value.map(selected => approved && selected ? 'approve' : 'reject') },
      currentModel(),
      turn.options,
      turn.controller.signal,
    )
    if (activeTurn.value !== turn) return
    if (!confirmRequest.value && !clarifyPanel.value) await finishTurn()
  } catch (err) {
    if (activeTurn.value !== turn || (err as Error).name === 'AbortError') return
    turn.pending.content = (err as Error).message
    turn.pending.error = true
    await finishTurn()
  }
}

/** Enter 发送，Shift+Enter 换行 */
function onKeydown(e: KeyboardEvent): void {
  if (e.key === 'Enter' && !e.shiftKey) {
    e.preventDefault()
    void send()
  }
}

/** 文件大小人类可读（B / KB / MB） */
function fmtSize(n: number): string {
  if (n < 1024) return `${n} B`
  if (n < 1024 * 1024) return `${(n / 1024).toFixed(1)} KB`
  return `${(n / 1024 / 1024).toFixed(1)} MB`
}

/** 切换模型：写入本地偏好并更新状态；传 null 回到服务端默认 */
function selectModel(id: string | null): void {
  modelsStore.select(id)
  modelMenuOpen.value = false
}

/** 删除一个自定义模型（删当前选中则自动回到服务端默认） */
function removeModelLocal(id: string): void {
  modelsStore.remove(id)
}

/** 点击菜单外部关闭（按钮/菜单自身 @click.stop 阻断冒泡） */
function onDocClick(): void {
  modelMenuOpen.value = false
  scopeMenuOpen.value = false
}

/** 新增模型：校验后落库并立即选中，关闭菜单 */
function submitNewModel(): void {
  const label = newLabel.value.trim()
  const model = newModelName.value.trim()
  if (!label || !model) {
    modelError.value = '请至少填写名称与模型名'
    return
  }
  const windowSize = newContextWindow.value
  if (windowSize !== '' && (!Number.isSafeInteger(windowSize) || windowSize < 1024)) {
    modelError.value = '上下文长度须为至少 1024 的整数'
    return
  }
  modelsStore.add({
    context_window: windowSize || undefined,
    label,
    model,
    base_url: newBaseUrl.value.trim(),
    api_key: newApiKey.value.trim(),
  })
  newLabel.value = ''
  newModelName.value = ''
  newBaseUrl.value = ''
  newApiKey.value = ''
  newContextWindow.value = ''
  modelError.value = ''
  modelMenuOpen.value = false
}

// 全局侧栏切换会话：URL 的 session 变了就加载对应历史。
watch(sessionFromQuery, async (sessionId) => {
  if (sessionId && sessionId !== currentSessionId.value) await openSession(sessionId)
})

// 全局侧栏「新对话」在当前 ChatView 实例内只改 query.new；监听时间戳开空白会话。
watch(
  () => route.query.new,
  (value) => {
    if (value) startFreshSession()
  },
)

onMounted(async () => {
  // 锁定视口：整页不随对话增长，仅消息区滚动（离开页面时解锁，见 onBeforeUnmount）
  document.body.classList.add('chat-locked')
  modelsStore.init() // 加载模型偏好（若尚未在应用挂载时初始化）
  if (authStore.user?.id) {
    try {
      await knowledgeStore.load(authStore.user.id)
    } catch {
      // 知识库列表失败不阻断通用对话；打开选择器时会再试一次
    }
  }
  if (sessionFromQuery.value) {
    await openSession(sessionFromQuery.value)
  } else {
    startNewSession() // 新入口默认空会话；?kb= 时预选知识库
  }
  document.addEventListener('click', onDocClick) // 点菜单外部时收起
})

onBeforeUnmount(() => {
  abortActiveTurn()
  document.body.classList.remove('chat-locked')
  if (renderTimer !== undefined) {
    window.clearTimeout(renderTimer)
    renderTimer = undefined
  }
  document.removeEventListener('click', onDocClick)
})
</script>

<template>
  <main class="chat-page">
    <!-- 顶栏 -->
    <header class="topbar">
      <button class="back" @click="router.push('/knowledge')">← 知识库</button>
      <h1 class="book-title" :title="selectedKb?.name || '通用对话'">{{ selectedKb?.name || '通用对话' }}</h1>
      <div class="topbar-actions">
        <button
          class="products-btn"
          type="button"
          :class="{ active: drawerMode === 'list' }"
          title="查看当前对话的产物文件"
          @click="toggleProducts"
        >
          产物
        </button>
        <button class="new-session" @click="startFreshSession">＋ 新建会话</button>
      </div>
    </header>

    <!-- 两栏主体：对话区 → 最右产物文件列（当前对话生成资料） -->
    <div class="layout">
      <!-- 对话区 -->
      <section class="chat-main">
        <div ref="messageStage" class="message-stage">
          <nav v-if="questionMarkers.length" class="question-rail" aria-label="提问定位">
            <button
              v-for="marker in questionMarkers"
              :key="marker.index"
              type="button"
              class="rail-btn"
              :class="{ active: activeQuestionIndex === marker.index }"
              :aria-label="`跳转到提问：${marker.msg.content.slice(0, 30)}`"
              @click="scrollToQuestion(marker.index)"
              @mouseenter="showRailPreview($event, marker)"
              @mouseleave="hideRailPreview"
              @focus="showRailPreview($event, marker)"
              @blur="hideRailPreview"
            >
              <span class="rail-bar" />
            </button>
          </nav>
          <div ref="messageBody" class="message-body" aria-live="polite" @error.capture="handleImgError">
            <p v-if="isHistoryLoading" class="history-loading">正在加载历史会话…</p>
            <div v-for="(msg, i) in messages" :key="i" class="message" :class="msg.role" :data-msg-index="i">
              <span class="msg-label">{{ msg.role === 'user' ? '我' : '助手' }}</span>
              <div class="msg-column">
                <div class="msg-bubble" :class="{ error: msg.error }">
                  <template v-if="msg.role === 'assistant' && !msg.error">
                    <!-- 处理过程时间线：思考与工具结果穿插，折叠展示在回答上方 -->
                    <details v-if="msg.steps && msg.steps.length" class="tool-log">
                      <summary>处理过程（{{ msg.steps.length }}）</summary>
                      <div v-for="(s, si) in msg.steps" :key="si" class="step-item">
                        <template v-if="s.type === 'tool'">
                          <code class="tool-name">{{ s.name }}</code>
                          <span v-if="s.outcome" class="step-tag">{{ outcomeLabels[s.outcome] }}</span>
                        </template>
                        <span v-else class="step-tag">思考</span>
                        <pre class="tool-result">{{ s.content }}</pre>
                      </div>
                    </details>
                    <div class="markdown-body" v-html="msg.html ?? renderMarkdown(msg.content)"></div>
                    <!-- 知识库来源卡片：回答正文里的上标编号与此处序号一一对应 -->
                    <section v-if="msg.citations?.length" class="citations" aria-label="参考来源">
                      <p class="citations-title">参考来源</p>
                      <div class="citation-list">
                        <div v-for="(citation, ci) in msg.citations" :key="citation.id || ci" class="citation-card">
                          <span class="citation-index">{{ ci + 1 }}</span>
                          <div class="citation-body">
                            <p class="citation-head">
                              <span class="citation-kb">{{ citation.kb_name || '知识库' }}</span>
                              <span v-if="citation.filename" class="citation-loc">· {{ citation.filename }}</span>
                              <span v-if="citation.location" class="citation-loc">· {{ citation.location }}</span>
                            </p>
                            <p v-if="citation.snippet" class="citation-snippet">{{ citation.snippet }}</p>
                            <p v-if="citation.page_start" class="citation-meta">
                              第 {{ citation.page_start }}
                              <template v-if="citation.page_end && citation.page_end !== citation.page_start">
                                –{{ citation.page_end }}
                              </template>
                              页
                            </p>
                          </div>
                        </div>
                      </div>
                    </section>
                    <!-- 本轮产物：放在回答最后，点击在右侧抽屉预览 -->
                    <section v-if="msg.artifacts?.length" class="msg-artifacts" aria-label="本轮产物">
                      <p class="msg-artifacts-title">本轮产物</p>
                      <div class="msg-artifact-list">
                        <button
                          v-for="artifact in msg.artifacts"
                          :key="artifact.rel_path"
                          type="button"
                          class="msg-artifact-card"
                          :title="`预览 ${artifact.rel_path}`"
                          @click="openPreview(artifact)"
                        >
                          <span class="msg-artifact-format">{{ artifactFormat(artifact) }}</span>
                          <span class="msg-artifact-name">{{ artifact.filename }}</span>
                          <span class="msg-artifact-hint">预览</span>
                        </button>
                      </div>
                    </section>
                    <span v-if="msg.content === ''" class="thinking">
                      <i class="tdot" /><i class="tdot" /><i class="tdot" />
                    </span>
                  </template>
                  <span v-else class="msg-text">{{ msg.content }}</span>
                </div>
                <!-- 每条消息下方操作行：用户可复制；AI 可复制、分叉、分享 -->
                <div v-if="hasMessageActions(msg)" class="msg-actions">
                  <button type="button" class="msg-action-btn" title="复制内容" @click="copyMessage(msg)">
                    <svg viewBox="0 0 24 24" width="14" height="14" fill="none" stroke="currentColor" stroke-width="1.8" aria-hidden="true">
                      <rect x="9" y="9" width="10" height="10" rx="2" />
                      <path d="M5 15V6a1 1 0 0 1 1-1h9" />
                    </svg>
                    <span>复制</span>
                  </button>
                  <template v-if="msg.role === 'assistant'">
                    <button
                      type="button"
                      class="msg-action-btn"
                      :disabled="isPending || isForking || turnIndexOfMessage(i) < 0"
                      title="保留此回答及之前的内容，分叉到新对话"
                      @click="forkFromAssistant(i)"
                    >
                      <svg viewBox="0 0 24 24" width="14" height="14" fill="none" stroke="currentColor" stroke-width="1.8" aria-hidden="true">
                        <path d="M7 4v9a5 5 0 0 0 5 5h5" />
                        <path d="M14 15l3 3-3 3" />
                        <circle cx="7" cy="4" r="1.5" />
                      </svg>
                      <span>{{ isForking ? '分叉中…' : '分叉' }}</span>
                    </button>
                    <button
                      type="button"
                      class="msg-action-btn"
                      :disabled="isPending"
                      title="选择对话内容生成分享链接"
                      @click="openShareDialog"
                    >
                      <svg viewBox="0 0 24 24" width="14" height="14" fill="none" stroke="currentColor" stroke-width="1.8" aria-hidden="true">
                        <circle cx="18" cy="5" r="2.2" />
                        <circle cx="6" cy="12" r="2.2" />
                        <circle cx="18" cy="19" r="2.2" />
                        <path d="M8 10.8l7.8-4.5M8 13.2l7.8 4.5" />
                      </svg>
                      <span>分享</span>
                    </button>
                    <button
                      type="button"
                      class="msg-action-btn"
                      :disabled="isPending || isForking || isHistoryLoading || !messageTurns.length"
                      title="裁剪对话：选择轮次另存为新对话，或原地截断尾部"
                      @click="openTrimDialog"
                    >
                      <svg viewBox="0 0 24 24" width="14" height="14" fill="none" stroke="currentColor" stroke-width="1.8" aria-hidden="true">
                        <circle cx="6" cy="6" r="2.4" />
                        <circle cx="6" cy="18" r="2.4" />
                        <path d="M8 7.6l12 8.8M8 16.4l12-8.8" />
                      </svg>
                      <span>裁剪</span>
                    </button>
                  </template>
                </div>
              </div>
            </div>
          </div>
          <div v-if="railHover" class="rail-preview" :style="{ top: `${railHover.top}px` }">
            {{ railHover.content }}
          </div>
        </div>

        <!-- 澄清反问面板（助手认为任务信息不足、需人工补充时） -->
        <div v-if="clarifyPanel" class="clarify-panel" role="dialog" aria-live="polite">
          <p class="clarify-title"><span class="clarify-title-dot" />助手需要先确认一下</p>
          <p v-if="clarifyPanel.error" class="clarify-error">{{ clarifyPanel.error }}</p>
          <div v-for="q in clarifyPanel.questions" :key="q.id" class="clarify-question">
            <p class="clarify-q-text">{{ q.question }}</p>
            <div v-if="q.type === 'choice' && q.options && q.options.length" class="clarify-options">
              <label
                v-for="opt in q.options"
                :key="`${q.id}-${opt.label}`"
                class="clarify-option"
                :class="{ active: clarifyAnswers[q.id] === opt.method }"
              >
                <input v-model="clarifyAnswers[q.id]" type="radio" :name="'clarify-' + q.id" :value="opt.method" />
                <span class="clarify-option-text">{{ opt.label }}</span>
              </label>
            </div>
            <div v-else class="clarify-open">
              <textarea
                v-model="clarifyAnswers[q.id]"
                class="clarify-input"
                rows="2"
                :placeholder="q.hint || '输入你的回答…'"
              />
            </div>
          </div>
          <div class="clarify-actions">
            <span class="clarify-tip">也可以直接在下方输入框发送新问题，自动取消本轮澄清</span>
            <button class="confirm-btn approve" :disabled="isClarifying" @click="submitClarify">
              {{ isClarifying ? '处理中…' : '提交回答' }}
            </button>
          </div>
        </div>
        <!-- 写盘确认卡片（助手生成资料要写文件/填充模板/导出时） -->
        <div v-if="confirmRequest" class="confirm-bar" role="dialog" aria-live="polite">
          <div class="confirm-head">
            <span class="confirm-msg">{{ confirmRequest.message }}</span>
            <div class="confirm-actions">
              <button class="confirm-btn reject" :disabled="isConfirming" @click="resumeTurn(false)">{{ confirmRequest.actions.length > 1 ? '全部拒绝' : '拒绝' }}</button>
              <button class="confirm-btn approve" :disabled="isConfirming || !selectedActions.some(Boolean)" @click="resumeTurn(true)">
                {{ confirmRequest.actions.length > 1 ? '允许所选 ' + selectedActions.filter(Boolean).length + ' 项' : '允许' }}
              </button>
            </div>
          </div>
          <div v-if="confirmRequest.actions.length" class="confirm-list">
            <small v-if="confirmRequest.actions.length > 1">取消勾选的操作将被拒绝。</small>
            <div v-for="(action, ai) in confirmRequest.actions" :key="ai" class="confirm-action">
              <label>
                <input v-if="confirmRequest.actions.length > 1" v-model="selectedActions[ai]" type="checkbox" :disabled="isConfirming" />
                <code class="tool-name">{{ action.name }}</code>
              </label>
              <pre v-if="action.description" class="confirm-desc">{{ action.description }}</pre>
            </div>
          </div>
        </div>
        <footer class="composer">
          <div v-if="attachments.length || isUploading || attachmentError" class="attachment-tray">
            <span
              v-for="a in attachments"
              :key="a.attachment_id"
              class="attachment-chip"
              :class="`is-${a.status}`"
              :title="a.status === 'failed' ? a.error || '解析失败' : a.filename"
            >
              <span class="attachment-name">{{ a.filename }}</span>
              <span class="attachment-state">{{ fmtSize(a.size) }} · {{ attachmentStatusText(a) }}</span>
              <span v-if="a.status === 'parsing'" class="attachment-spinner" aria-hidden="true">◌</span>
              <button class="attachment-remove" type="button" title="移除附件" @click="removeAttachment(a)">✕</button>
            </span>
            <span v-if="isUploading" class="attachment-chip is-uploading">
              <span class="attachment-name">上传中…</span>
              <span class="attachment-state">{{ uploadProgress }}%</span>
            </span>
            <span v-if="attachmentError" class="attachment-error" :title="attachmentError">{{ attachmentError }}</span>
          </div>
          <textarea
            ref="inputEl"
            v-model="draft"
            class="input"
            rows="2"
            :placeholder="inputPlaceholder"
            :disabled="(isPending && !clarifyPanel) || isHistoryLoading"
            @keydown="onKeydown"
          />
          <!-- 输入容器底部工具行：左侧附件 + 知识库范围 + 模型选择，右侧发送 -->
          <div class="composer-toolbar">
            <input
              ref="attachmentInput"
              class="hidden-file"
              type="file"
              multiple
              :accept="ATTACHMENT_ACCEPT"
              @change="onAttachmentPicked"
            />
            <button
              class="attach-btn"
              type="button"
              :disabled="isPending || isHistoryLoading || isUploading"
              title="上传附件（PDF/DOCX/PPTX/XLSX/CSV/MD/TXT/HTML/PNG/JPEG/WebP，图片识别会发送至硅基流动）"
              aria-label="上传附件"
              @click="pickAttachments"
            >
              <span aria-hidden="true">📎</span>
            </button>
            <div class="scope-picker">
              <button
                class="scope-btn"
                type="button"
                :class="{ 'has-kb': !!selectedKb, 'is-open': scopeMenuOpen }"
                :disabled="!canChangeScope"
                :title="selectedKb ? `当前知识库：${selectedKb.name}` : '选择本轮检索的知识库（不选即通用对话）'"
                @click.stop="toggleScopeMenu"
              >
                <span class="scope-plus" aria-hidden="true">+</span>
                <span class="scope-label">{{ scopeButtonLabel }}</span>
                <span v-if="selectedKb && sessionStarted" class="scope-lock" aria-hidden="true">🔒</span>
              </button>

              <!-- 知识库选择：单库；首轮后锁定，换库请新开对话 -->
              <div v-if="scopeMenuOpen" class="scope-menu" @click.stop>
                <div class="scope-menu-head">
                  <span class="scope-menu-title">选择知识库</span>
                  <button class="scope-menu-close" type="button" aria-label="关闭" @click="scopeMenuOpen = false">✕</button>
                </div>
                <input v-model="scopeQuery" class="scope-search" type="text" placeholder="搜索知识库…" />
                <button
                  class="scope-option"
                  type="button"
                  :class="{ active: !selectedKb }"
                  @click="clearKb"
                >
                  <span class="scope-option-name">不选知识库</span>
                  <small>通用对话</small>
                </button>
                <button
                  v-for="kb in filteredKbs"
                  :key="kb.id"
                  class="scope-option"
                  type="button"
                  :class="{ active: selectedKb?.id === kb.id }"
                  @click="selectKb(kb)"
                >
                  <span class="scope-option-name">{{ kb.name }}</span>
                  <small>{{ kb.documentCount }} 篇</small>
                </button>
                <p v-if="!filteredKbs.length" class="scope-empty">还没有知识库，先去「知识库」创建并上传资料。</p>
              </div>
            </div>

            <div class="model-picker">
              <button
                class="model-btn"
                type="button"
                :disabled="isPending"
              :class="{ 'is-open': modelMenuOpen }"
                :title="`当前模型：${activeModelLabel}`"
                @click.stop="modelMenuOpen = !modelMenuOpen; scopeMenuOpen = false"
              >
                <span class="model-dot" aria-hidden="true" />
                <span class="model-label">{{ activeModelLabel }}</span>
                <span class="model-caret" aria-hidden="true">▾</span>
              </button>

              <!-- 模型选择 / 新增弹层 -->
              <div v-if="modelMenuOpen" class="model-menu" @click.stop>
                <div class="model-menu-head">
                  <span class="model-menu-title">选择模型</span>
                  <button class="model-menu-close" type="button" aria-label="关闭" @click="modelMenuOpen = false">✕</button>
                </div>

                <button class="model-option" type="button" :class="{ active: modelsStore.activeModelId === null }" @click="selectModel(null)">
                  <span class="model-option-label">默认模型</span>
                  <span class="model-option-sub">使用服务端配置</span>
                </button>

                <button
                  v-for="m in modelsStore.models"
                  :key="m.id"
                  class="model-option"
                  type="button"
                  :class="{ active: modelsStore.activeModelId === m.id }"
                  @click="selectModel(m.id)"
                >
                  <span class="model-option-main">
                    <span class="model-option-label">{{ m.label }}</span>
                    <span class="model-option-sub">{{ m.model }}{{ m.context_window ? ' · ' + m.context_window + ' tokens' : '' }}</span>
                  </span>
                  <span class="model-option-del" title="删除此模型" @click.stop="removeModelLocal(m.id)">✕</span>
                </button>

                <div class="model-menu-divider" />

                <div class="model-form">
                  <label class="model-field">
                    <span>名称</span>
                    <input v-model="newLabel" type="text" placeholder="如：DeepSeek 主力" />
                  </label>
                  <label class="model-field">
                    <span>模型名</span>
                    <input v-model="newModelName" type="text" placeholder="如：deepseek-v4-flash" />
                  </label>
                  <label class="model-field">
                    <span>上下文长度（Token）</span>
                    <input v-model.number="newContextWindow" type="number" min="1024" step="1" placeholder="留空使用服务端窗口，最大为服务端上限" />
                  </label>
                  <label class="model-field">
                    <span>兼容地址</span>
                    <input v-model="newBaseUrl" type="text" placeholder="https://…/v1（可选）" />
                  </label>
                  <label class="model-field">
                    <span>密钥</span>
                    <input v-model="newApiKey" type="password" placeholder="API Key（可选）" />
                  </label>
                  <p v-if="modelError" class="model-error">{{ modelError }}</p>
                  <button class="model-submit" type="button" @click="submitNewModel">新增并切换</button>
                </div>
              </div>
            </div>

            <button
              class="deep-toggle"
              type="button"
              :class="{ 'is-on': webSearchEnabled }"
              :aria-pressed="webSearchEnabled"
              :disabled="isPending || isHistoryLoading"
              :title="webSearchEnabled ? '已开启，按需搜索和读取网页' : '已关闭，禁止搜索和读取网页'"
              @click="webSearchEnabled = !webSearchEnabled"
            >
              <span class="deep-dot" aria-hidden="true" />
              <span>联网搜索</span>
            </button>

            <!-- 临时会话：不读也不写长期记忆；首轮后锁定 -->
            <button
              class="deep-toggle temp-toggle"
              type="button"
              :class="{ 'is-on': temporarySession }"
              :disabled="isPending || sessionStarted"
              :title="temporarySession ? '临时会话：不读也不写长期记忆；首轮后不可更改' : '开启临时会话：不读也不写长期记忆；首轮后不可更改'"
              @click="temporarySession = !temporarySession"
            >
              <span class="deep-dot" aria-hidden="true" />
              <span>临时会话</span>
            </button>

            <button class="send" :disabled="!canSend" @click="send">
              {{ sendLabel }}
              <span class="send-arrow" aria-hidden="true">→</span>
            </button>
          </div>
        </footer>
      </section>
    </div>

    <!-- 裁剪弹窗：选择轮次另存为新对话 / 原地截断尾部 -->
    <Teleport to="body">
      <div v-if="trimDialogOpen" class="share-overlay" @click.self="closeTrimDialog">
        <section class="share-dialog trim-dialog" role="dialog" aria-modal="true" aria-label="裁剪对话">
          <header class="share-dialog-head">
            <div>
              <h2>裁剪对话</h2>
              <p class="share-dialog-sub">
                {{
                  trimMode === 'extract'
                    ? '勾选要保留的轮次另存为新对话，原对话保持不变'
                    : '选择保留到哪一轮，其后的对话全部删除并原地保存'
                }}
              </p>
            </div>
            <button type="button" class="share-close" aria-label="关闭裁剪" @click="closeTrimDialog">✕</button>
          </header>

          <div class="trim-tabs" role="tablist">
            <button
              type="button"
              class="trim-tab"
              :class="{ active: trimMode === 'extract' }"
              @click="setTrimMode('extract')"
            >
              另存为新对话
            </button>
            <button
              type="button"
              class="trim-tab"
              :class="{ active: trimMode === 'truncate' }"
              :disabled="messageTurns.length < 2"
              title="至少需要两轮完整问答"
              @click="setTrimMode('truncate')"
            >
              原地截断尾部
            </button>
          </div>

          <template v-if="trimMode === 'extract'">
            <div class="share-select-bar">
              <label class="share-check-all">
                <input type="checkbox" :checked="allTrimSelected" @change="toggleAllTrim" />
                <span>全选</span>
              </label>
              <span class="share-selected-count">保留 {{ trimSelectedCount }} / {{ messageTurns.length }} 组</span>
            </div>
            <div class="share-turn-list">
              <label
                v-for="(turn, idx) in messageTurns"
                :key="idx"
                class="share-turn-option"
                :class="{ checked: trimSelected[idx] }"
              >
                <input v-model="trimSelected[idx]" type="checkbox" />
                <span class="share-turn-main">
                  <span class="share-turn-number">第 {{ idx + 1 }} 轮</span>
                  <span class="share-turn-question">{{ turn.question || '（空提问）' }}</span>
                </span>
              </label>
            </div>
            <p v-if="trimError" class="share-error">{{ trimError }}</p>
            <footer class="share-dialog-foot">
              <button type="button" class="share-btn ghost" @click="closeTrimDialog">取消</button>
              <button
                type="button"
                class="share-btn primary"
                :disabled="trimBusy || !trimSelectedCount"
                @click="submitTrimExtract"
              >
                {{ trimBusy ? '处理中…' : '另存为新对话' }}
              </button>
            </footer>
          </template>

          <template v-else>
            <p class="trim-tip">选择要保留到的轮次，该轮之后的对话将被删除。</p>
            <div class="share-turn-list">
              <label
                v-for="(turn, idx) in messageTurns"
                :key="idx"
                class="share-turn-option trim-radio-option"
                :class="{ checked: trimCutoff === idx, disabled: idx >= messageTurns.length - 1 }"
              >
                <input
                  type="radio"
                  name="trim-cutoff"
                  :checked="trimCutoff === idx"
                  :disabled="idx >= messageTurns.length - 1"
                  @change="selectTrimCutoff(idx)"
                />
                <span class="share-turn-main">
                  <span class="share-turn-number">第 {{ idx + 1 }} 轮</span>
                  <span class="share-turn-question">{{ turn.question || '（空提问）' }}</span>
                </span>
                <span v-if="trimCutoff === idx" class="trim-keep-badge">保留到此处</span>
              </label>
            </div>
            <p v-if="trimCutoff >= 0" class="trim-summary">
              将保留前 {{ trimCutoff + 1 }} 轮，删除后面
              <strong>{{ messageTurns.length - trimCutoff - 1 }}</strong> 轮对话
            </p>
            <p v-if="trimError" class="share-error">{{ trimError }}</p>
            <p v-if="trimConfirming" class="trim-confirm-warn">
              原地截断会永久删除后面的对话且无法恢复，确认继续吗？
            </p>
            <footer class="share-dialog-foot">
              <button
                type="button"
                class="share-btn ghost"
                @click="trimConfirming ? (trimConfirming = false) : closeTrimDialog()"
              >
                {{ trimConfirming ? '返回' : '取消' }}
              </button>
              <button
                v-if="!trimConfirming"
                type="button"
                class="share-btn danger"
                :disabled="trimBusy || trimCutoff < 0"
                @click="requestTruncate"
              >
                原地截断尾部
              </button>
              <button
                v-else
                type="button"
                class="share-btn danger"
                :disabled="trimBusy"
                @click="submitTruncate"
              >
                {{ trimBusy ? '处理中…' : '确认截断并删除' }}
              </button>
            </footer>
          </template>
        </section>
      </div>
    </Teleport>

    <!-- 分享弹窗：以一问一答为单位勾选，生成公开只读链接 -->
    <Teleport to="body">
      <div v-if="shareDialogOpen" class="share-overlay" @click.self="closeShareDialog">
        <section class="share-dialog" role="dialog" aria-modal="true" aria-label="分享对话">
          <header class="share-dialog-head">
            <div>
              <h2>分享对话</h2>
              <p class="share-dialog-sub">选择要分享的对话内容，一问一答为一组</p>
            </div>
            <button type="button" class="share-close" aria-label="关闭分享" @click="closeShareDialog">✕</button>
          </header>

          <template v-if="!shareLink">
            <div class="share-select-bar">
              <label class="share-check-all">
                <input type="checkbox" :checked="allTurnsSelected" @change="toggleAllShare" />
                <span>全选</span>
              </label>
              <span class="share-selected-count">已选 {{ selectedTurnCount }} / {{ messageTurns.length }} 组</span>
            </div>
            <div class="share-turn-list">
              <p v-if="!messageTurns.length" class="share-empty">当前对话还没有可分享的完整问答。</p>
              <label
                v-for="(turn, idx) in messageTurns"
                :key="idx"
                class="share-turn-option"
                :class="{ checked: shareSelected[idx] }"
              >
                <input v-model="shareSelected[idx]" type="checkbox" />
                <span class="share-turn-main">
                  <span class="share-turn-number">第 {{ idx + 1 }} 轮</span>
                  <span class="share-turn-question">{{ turn.question || '（空提问）' }}</span>
                </span>
              </label>
            </div>
            <p v-if="shareError" class="share-error">{{ shareError }}</p>
            <footer class="share-dialog-foot">
              <button type="button" class="share-btn ghost" @click="closeShareDialog">取消</button>
              <button
                type="button"
                class="share-btn primary"
                :disabled="shareCreating || !selectedTurnCount"
                @click="submitShare"
              >
                {{ shareCreating ? '生成中…' : '生成分享链接' }}
              </button>
            </footer>
          </template>

          <template v-else>
            <div class="share-result">
              <p class="share-result-title">分享链接已生成</p>
              <p class="share-result-tip">任何拿到链接的人都可以只读查看所选对话；原会话后续变化不影响分享内容。</p>
              <div class="share-link-row">
                <input class="share-link-input" type="text" readonly :value="shareLink" />
                <button type="button" class="share-btn primary" @click="copyShareLink">复制链接</button>
              </div>
              <div class="share-result-actions">
                <a class="share-open-link" :href="shareLink" target="_blank" rel="noopener">在新窗口打开</a>
                <button type="button" class="share-btn ghost" @click="closeShareDialog">完成</button>
              </div>
            </div>
          </template>
        </section>
      </div>
    </Teleport>

    <!-- 右侧产物抽屉：默认不展示；点顶栏「产物」查列表，点本轮产物卡片直接预览 -->
    <Teleport to="body">
      <div v-if="drawerOpen" class="drawer-overlay" @click.self="closeDrawer">
        <aside
          class="artifact-drawer"
          :class="drawerMode === 'list' ? 'is-list' : 'is-preview'"
          role="dialog"
          aria-modal="true"
          :aria-label="drawerMode === 'list' ? '产物文件' : previewFile ? `预览 ${previewFile.filename}` : '产物预览'"
        >
          <template v-if="drawerMode === 'list'">
            <header class="drawer-head">
              <div class="list-head">
                <span class="head-title">产物文件</span>
                <span v-if="products.length" class="list-count">{{ products.length }}</span>
              </div>
              <div class="drawer-head-actions">
                <button class="icon-btn" :disabled="isProductsLoading" title="刷新" aria-label="刷新产物列表" @click="loadProducts">↻</button>
                <button class="icon-btn" title="关闭" aria-label="关闭产物列表" @click="closeDrawer">✕</button>
              </div>
            </header>
            <div class="product-body">
              <p v-if="productsError" class="list-error">{{ productsError }}</p>
              <p v-else-if="isProductsLoading && !products.length" class="list-empty">加载中…</p>
              <p v-else-if="!products.length" class="list-empty">当前对话还没生成资料文件。对助手说「帮我生成一份考点总结」，落盘后这里会列出。</p>
              <ul v-else class="session-items">
                <li v-for="p in products" :key="p.rel_path">
                  <button
                    class="session-item product-item"
                    :class="{ active: previewPath === p.rel_path }"
                    :title="p.rel_path"
                    @click="openPreview(p)"
                  >
                    <span class="product-item-name">{{ p.filename }}</span>
                    <span class="session-meta">
                      <span class="product-item-path">{{ p.rel_path }}</span>
                      <span>{{ fmtSize(p.size) }}</span>
                    </span>
                  </button>
                </li>
              </ul>
            </div>
          </template>

          <template v-else-if="previewFile">
            <header class="drawer-head">
              <div class="preview-title">
                <strong>{{ previewFile.filename }}</strong>
                <span>{{ previewFile.rel_path }}</span>
              </div>
              <div class="preview-actions">
                <button type="button" class="text-btn" @click="openProductList">全部产物</button>
                <a
                  v-if="previewSrc && (previewData?.kind === 'pdf' || previewData?.kind === 'image')"
                  :href="previewSrc"
                  target="_blank"
                  rel="noopener"
                >新窗口</a>
                <a v-if="downloadHref" :href="downloadHref">下载</a>
                <button type="button" class="icon-btn" aria-label="关闭预览" @click="closeDrawer">✕</button>
              </div>
            </header>
            <div class="preview-body">
              <p v-if="previewLoading" class="preview-state">正在生成预览…</p>
              <div v-else-if="previewError" class="preview-state preview-error">
                <p>{{ previewError }}</p>
                <a v-if="downloadHref" :href="downloadHref" class="preview-download-btn">下载原文件</a>
              </div>
              <template v-else-if="previewData">
                <div
                  v-if="previewData.kind === 'markdown'"
                  class="markdown-body preview-markdown"
                  v-html="renderMarkdown(previewData.content ?? '')"
                ></div>
                <pre v-else-if="previewData.kind === 'text'" class="preview-text">{{ previewData.content }}</pre>
                <div v-else-if="previewData.kind === 'table'" class="preview-table-wrap">
                  <table class="preview-table">
                    <thead v-if="(previewData.rows ?? []).length">
                      <tr>
                        <th v-for="(cell, index) in (previewData.rows ?? [])[0]" :key="index">{{ cell }}</th>
                      </tr>
                    </thead>
                    <tbody>
                      <tr v-for="(row, rowIndex) in (previewData.rows ?? []).slice(1)" :key="rowIndex">
                        <td v-for="(cell, cellIndex) in row" :key="cellIndex">{{ cell }}</td>
                      </tr>
                    </tbody>
                  </table>
                </div>
                <img
                  v-else-if="previewData.kind === 'image'"
                  class="preview-image"
                  :src="previewSrc"
                  :alt="previewFile.filename"
                />
                <iframe
                  v-else-if="previewData.kind === 'pdf'"
                  class="preview-frame"
                  :src="previewSrc"
                  :title="previewFile.filename"
                ></iframe>
                <div v-else-if="previewData.kind === 'sheet'" class="preview-sheet">
                  <div v-if="(previewData.sheets ?? []).length > 1" class="preview-sheet-tabs">
                    <button
                      v-for="(sheet, index) in (previewData.sheets ?? [])"
                      :key="sheet.name"
                      type="button"
                      :class="{ active: index === previewSheet }"
                      @click="previewSheet = index"
                    >
                      {{ sheet.name }}
                    </button>
                  </div>
                  <div v-if="activeSheet" class="preview-table-wrap">
                    <table class="preview-table">
                      <thead v-if="(activeSheet?.rows ?? []).length">
                        <tr>
                          <th v-for="(cell, index) in (activeSheet?.rows ?? [])[0]" :key="index">{{ cell }}</th>
                        </tr>
                      </thead>
                      <tbody>
                        <tr v-for="(row, rowIndex) in (activeSheet?.rows ?? []).slice(1)" :key="rowIndex">
                          <td v-for="(cell, cellIndex) in row" :key="cellIndex">{{ cell }}</td>
                        </tr>
                      </tbody>
                    </table>
                  </div>
                </div>
                <div v-else class="preview-state preview-download">
                  <p>{{ previewData.reason || '该格式暂不支持预览，请下载原文件查看。' }}</p>
                  <a v-if="downloadHref" :href="downloadHref" class="preview-download-btn">下载原文件</a>
                </div>
                <p v-if="previewData.truncated || activeSheet?.truncated" class="preview-truncated">
                  内容较大，已截断显示；完整内容请下载原文件。
                </p>
              </template>
            </div>
          </template>
        </aside>
      </div>
    </Teleport>
  </main>
</template>

<style scoped>
.chat-page {
  flex: 1;
  width: 100%;
  max-width: none;
  margin: 0 auto;
  padding: 22px 26px 24px;
  display: flex;
  flex-direction: column;
  min-height: 0;
  animation: rise 0.4s var(--ease-out) both;
}

/* ---------- 顶栏 ---------- */
.topbar {
  display: flex;
  align-items: center;
  gap: 12px;
  flex-wrap: wrap;
  padding: 0 2px 15px;
  border-bottom: 1px solid var(--line);
  margin-bottom: 16px;
}

.back {
  border: 1px solid transparent;
  background: var(--paper);
  color: var(--ink-2);
  font-size: 13px;
  padding: 7px 11px;
  border-radius: 7px;
  transition: color 0.2s var(--ease-out), background 0.2s var(--ease-out);
}

.back:hover {
  color: var(--ink);
  background: var(--paper-deep);
}

.book-title {
  font-family: var(--font-display);
  font-weight: 700;
  font-size: 19px;
  letter-spacing: -0.02em;
  min-width: 0;
  overflow: hidden;
  text-overflow: ellipsis;
  white-space: nowrap;
}

.topbar-actions {
  margin-left: auto;
  display: flex;
  align-items: center;
  gap: 8px;
}

.products-btn {
  border: 1px solid var(--line);
  background: var(--surface);
  color: var(--ink-2);
  font-size: 13px;
  font-weight: 600;
  padding: 7px 13px;
  border-radius: 7px;
  transition: color 0.2s var(--ease-out), border-color 0.2s var(--ease-out), background 0.2s var(--ease-out);
}

.products-btn:hover:not(:disabled),
.products-btn.active {
  color: var(--accent);
  border-color: var(--accent);
  background: var(--accent-soft);
}

.products-btn:disabled {
  opacity: 0.45;
  cursor: not-allowed;
}

.new-session {
  border: 1px solid var(--accent);
  background: var(--accent);
  color: #fff;
  font-size: 13px;
  font-weight: 600;
  padding: 7px 13px;
  border-radius: 7px;
  transition: background 0.2s var(--ease-out), border-color 0.2s var(--ease-out);
}

.new-session:hover {
  background: var(--accent-deep);
  border-color: var(--accent-deep);
}

/* ---------- 两栏布局 ---------- */
.layout {
  flex: 1;
  min-height: 0;
  display: flex;
  gap: 18px;
}

/* ---------- 产物抽屉（默认不展示，点击按钮弹出） ---------- */
.drawer-overlay {
  position: fixed;
  inset: 0;
  z-index: 1200;
  display: flex;
  justify-content: flex-end;
  background: rgba(15, 23, 42, 0.42);
}

.artifact-drawer {
  height: 100%;
  max-width: 96vw;
  display: flex;
  flex-direction: column;
  background: var(--surface);
  border-left: 1px solid var(--line);
  box-shadow: -24px 0 64px -32px rgba(15, 23, 42, 0.55);
  animation: drawer-in 0.22s var(--ease-out) both;
}

.artifact-drawer.is-list {
  width: 340px;
}

.artifact-drawer.is-preview {
  width: min(980px, 94vw);
}

@keyframes drawer-in {
  from {
    opacity: 0;
    transform: translateX(28px);
  }
  to {
    opacity: 1;
    transform: none;
  }
}

.drawer-head {
  display: flex;
  align-items: center;
  justify-content: space-between;
  gap: 16px;
  flex-shrink: 0;
  padding: 13px 16px;
  border-bottom: 1px solid var(--line);
}

.drawer-head .list-head {
  padding: 0;
  margin: 0;
  border-bottom: none;
}

.drawer-head-actions,
.preview-actions {
  display: flex;
  align-items: center;
  gap: 10px;
  flex-shrink: 0;
  font-size: 13px;
}

.icon-btn {
  display: inline-flex;
  align-items: center;
  justify-content: center;
  width: 28px;
  height: 28px;
  padding: 0;
  border: 1px solid var(--line);
  border-radius: 6px;
  background: var(--paper);
  color: var(--ink-2);
  font-size: 14px;
  line-height: 1;
  cursor: pointer;
}

.icon-btn:hover:not(:disabled) {
  color: var(--accent);
  border-color: var(--accent);
  background: var(--accent-soft);
}

.icon-btn:disabled {
  opacity: 0.4;
  cursor: not-allowed;
}

.text-btn {
  border: none;
  background: none;
  padding: 0;
  color: var(--accent);
  font-size: 13px;
  cursor: pointer;
}

.text-btn:hover {
  text-decoration: underline;
}

.product-body {
  flex: 1;
  min-height: 0;
  overflow-y: auto;
  padding: 10px 12px 16px;
  display: flex;
  flex-direction: column;
}

.product-item {
  border-radius: 8px;
  cursor: pointer;
  transition: background 0.2s var(--ease-out);
}

.product-item:hover {
  background: var(--paper);
}

.product-item.active {
  background: var(--accent-soft);
}

.product-item-name {
  display: block;
  font-size: 13.5px;
  font-weight: 600;
  line-height: 1.5;
  color: var(--ink);
  word-break: break-all;
}

.product-item-path {
  min-width: 0;
  overflow: hidden;
  text-overflow: ellipsis;
  white-space: nowrap;
}

/* ---------- 产物预览（抽屉内） ---------- */
.preview-title {
  display: flex;
  flex-direction: column;
  min-width: 0;
  gap: 2px;
}

.preview-title strong {
  font-size: 14px;
  color: var(--ink);
}

.preview-title span {
  overflow: hidden;
  text-overflow: ellipsis;
  white-space: nowrap;
  color: var(--ink-3);
  font-family: var(--font-mono);
  font-size: 11px;
}

.preview-actions a {
  color: var(--accent);
  text-decoration: none;
}

.preview-actions a:hover {
  text-decoration: underline;
}

.preview-body {
  flex: 1;
  min-height: 0;
  overflow: auto;
  padding: 18px 22px 22px;
  background: var(--paper);
}

.preview-frame {
  display: block;
  width: 100%;
  height: 100%;
  min-height: 62vh;
  border: none;
  border-radius: 6px;
  background: #fff;
}

.preview-image {
  display: block;
  max-width: 100%;
  max-height: 100%;
  margin: 0 auto;
  border-radius: 6px;
}

.preview-markdown {
  max-width: 860px;
  margin: 0 auto;
}

.preview-text {
  margin: 0;
  padding: 14px 16px;
  overflow: auto;
  background: var(--surface);
  border: 1px solid var(--line);
  border-radius: 6px;
  color: var(--ink-2);
  font-family: var(--font-mono);
  font-size: 13px;
  line-height: 1.65;
  white-space: pre-wrap;
  word-break: break-word;
}

.preview-table-wrap {
  overflow: auto;
  border: 1px solid var(--line);
  border-radius: 6px;
  background: #fff;
}

.preview-table {
  width: 100%;
  border-collapse: collapse;
  color: var(--ink);
  font-size: 13px;
}

.preview-table th,
.preview-table td {
  padding: 7px 10px;
  border: 1px solid var(--line);
  text-align: left;
  vertical-align: top;
}

.preview-table th {
  position: sticky;
  top: 0;
  background: var(--surface);
  color: var(--ink);
  font-weight: 600;
}

.preview-sheet-tabs {
  display: flex;
  flex-wrap: wrap;
  gap: 6px;
  margin-bottom: 10px;
}

.preview-sheet-tabs button {
  padding: 5px 11px;
  border: 1px solid var(--line);
  border-radius: 999px;
  background: var(--surface);
  color: var(--ink-2);
  font-size: 12px;
  cursor: pointer;
}

.preview-sheet-tabs button.active {
  border-color: var(--accent);
  background: var(--accent-soft);
  color: var(--accent);
}

.preview-state {
  padding: 40px 20px;
  text-align: center;
  color: var(--ink-2);
}

.preview-error {
  color: var(--bad);
}

.preview-download p {
  margin: 0;
  line-height: 1.7;
}

.preview-download-btn {
  display: inline-block;
  margin-top: 14px;
  padding: 8px 18px;
  border-radius: 999px;
  background: var(--accent);
  color: #fff;
  text-decoration: none;
  font-size: 13px;
}

.preview-truncated {
  margin: 12px 0 0;
  color: var(--ink-3);
  font-size: 12px;
}

@media (max-width: 720px) {
  .artifact-drawer.is-list {
    width: min(340px, 88vw);
  }

  .artifact-drawer.is-preview {
    width: 100vw;
  }

  .preview-body {
    padding: 12px;
  }
}

/* ---------- 产物列表共用样式 ---------- */
.list-head {
  display: flex;
  align-items: center;
  gap: 7px;
  font-size: 13px;
  font-weight: 600;
  color: var(--ink-2);
  padding-bottom: 10px;
  border-bottom: 1px solid var(--line);
  margin-bottom: 8px;
}

.list-count {
  font-family: var(--font-mono);
  font-size: 11px;
  color: var(--ink-3);
}

.list-empty {
  font-size: 13px;
  line-height: 1.8;
  color: var(--ink-3);
  padding: 8px 0;
}

.list-error {
  font-size: 13px;
  color: var(--bad);
  padding: 8px 0;
}

.session-items {
  list-style: none;
  display: flex;
  flex-direction: column;
  gap: 2px;
}

.session-item {
  flex: 1;
  min-width: 0;
  width: 100%;
  text-align: left;
  background: none;
  border: none;
  padding: 9px 10px;
}

.session-meta {
  display: flex;
  justify-content: space-between;
  gap: 8px;
  margin-top: 5px;
  font-family: var(--font-mono);
  font-size: 11.5px;
  color: var(--ink-3);
}

/* ---------- 右侧对话区 ---------- */
.chat-main {
  flex: 1;
  min-width: 0;
  display: flex;
  flex-direction: column;
}

.history-loading {
  font-family: var(--font-mono);
  font-size: 12px;
  color: var(--ink-3);
  padding: 8px 4px;
}

.message-stage {
  position: relative;
  flex: 1;
  min-height: 0;
  display: flex;
  gap: 4px;
}

.message-body {
  flex: 1;
  min-width: 0;
  min-height: 0;
  overflow-y: auto;
  padding: 10px 4px 22px;
  display: flex;
  flex-direction: column;
  gap: 16px;
}

/* ---------- 左侧提问定位条 ---------- */
.question-rail {
  flex: 0 0 22px;
  display: flex;
  flex-direction: column;
  align-items: center;
  gap: 5px;
  padding: 14px 0;
  overflow-y: auto;
  scrollbar-width: none;
}

.question-rail::-webkit-scrollbar {
  display: none;
}

.rail-btn {
  display: inline-flex;
  align-items: center;
  justify-content: center;
  width: 22px;
  height: 18px;
  flex-shrink: 0;
  padding: 0;
  border: none;
  border-radius: 4px;
  background: none;
  cursor: pointer;
}

.rail-bar {
  display: block;
  width: 12px;
  height: 2px;
  border-radius: 999px;
  background: var(--line);
  transition: width 0.18s var(--ease-out), background 0.18s var(--ease-out);
}

.rail-btn:hover .rail-bar,
.rail-btn:focus-visible .rail-bar,
.rail-btn.active .rail-bar {
  width: 17px;
  background: var(--accent);
}

.rail-preview {
  position: absolute;
  left: 28px;
  z-index: 30;
  max-width: 300px;
  padding: 8px 10px;
  border: 1px solid var(--line);
  border-radius: 8px;
  background: var(--surface);
  box-shadow: 0 10px 28px -14px rgba(15, 23, 42, 0.35);
  color: var(--ink-2);
  font-size: 12.5px;
  line-height: 1.55;
  word-break: break-word;
  transform: translateY(-50%);
  overflow: hidden;
  display: -webkit-box;
  -webkit-line-clamp: 3;
  -webkit-box-orient: vertical;
  pointer-events: none;
}

.message {
  display: flex;
  gap: 10px;
  align-items: flex-start;
  animation: rise 0.3s var(--ease-out) both;
}

.message.user {
  flex-direction: row-reverse;
}

.msg-label {
  display: inline-flex;
  align-items: center;
  justify-content: center;
  width: 27px;
  height: 27px;
  flex-shrink: 0;
  margin-top: 4px;
  border-radius: 8px;
  background: var(--paper);
  color: var(--ink-3);
  font-size: 10.5px;
  letter-spacing: 0.02em;
}

.message.user .msg-label {
  background: var(--accent-soft);
  color: var(--accent);
}

.msg-column {
  display: flex;
  flex-direction: column;
  gap: 6px;
  min-width: 0;
  max-width: min(80%, 760px);
}

.message.user .msg-column {
  align-items: flex-end;
}

.msg-bubble {
  /* min-width:0：flex 子项默认 min-width:auto，会被图片固有宽度撑开导致 max-width 失效溢出；
     设 0 允许气泡按容器收缩，图片 max-width:100% 才能正确生效 */
  min-width: 0;
  /* 兜底：任何内容（图片/长串）都不越出气泡边界 */
  overflow: hidden;
  max-width: 100%;
  padding: 13px 16px;
  border-radius: 11px;
  line-height: 1.8;
  font-size: 15.5px;
  word-break: break-word;
}

.message.assistant .msg-bubble {
  background: var(--paper);
  border: 1px solid transparent;
}

.message.user .msg-bubble {
  background: var(--accent-soft);
  color: var(--ink);
  border-top-right-radius: 4px;
}

/* ---------- 消息操作行（复制 / 分叉 / 分享） ---------- */
.msg-actions {
  display: flex;
  align-items: center;
  gap: 2px;
  padding: 0 2px;
}

.msg-action-btn {
  display: inline-flex;
  align-items: center;
  gap: 4px;
  padding: 3px 6px;
  border: none;
  border-radius: 5px;
  background: none;
  color: var(--ink-3);
  font-family: inherit;
  font-size: 12px;
  line-height: 1.4;
  cursor: pointer;
  transition: color 0.2s var(--ease-out), background 0.2s var(--ease-out);
}

.msg-action-btn:hover:not(:disabled) {
  color: var(--accent);
  background: var(--accent-soft);
}

.msg-action-btn:disabled {
  opacity: 0.4;
  cursor: not-allowed;
}

/* ---------- 分享对话弹窗 ---------- */
.share-overlay {
  position: fixed;
  inset: 0;
  z-index: 1300;
  display: flex;
  align-items: center;
  justify-content: center;
  padding: 24px;
  background: rgba(15, 23, 42, 0.5);
}

.share-dialog {
  display: flex;
  flex-direction: column;
  width: min(560px, 94vw);
  max-height: min(78vh, 720px);
  overflow: hidden;
  background: var(--surface);
  border: 1px solid var(--line);
  border-radius: 14px;
  box-shadow: 0 24px 80px -24px rgba(15, 23, 42, 0.55);
}

.share-dialog-head {
  display: flex;
  align-items: flex-start;
  justify-content: space-between;
  gap: 16px;
  padding: 18px 20px 12px;
}

.share-dialog-head h2 {
  margin: 0;
  font-family: var(--font-display);
  font-size: 18px;
  letter-spacing: -0.01em;
}

.share-dialog-sub {
  margin: 5px 0 0;
  color: var(--ink-3);
  font-size: 12.5px;
}

.share-close {
  display: inline-flex;
  align-items: center;
  justify-content: center;
  width: 28px;
  height: 28px;
  flex-shrink: 0;
  padding: 0;
  border: 1px solid var(--line);
  border-radius: 6px;
  background: var(--paper);
  color: var(--ink-2);
  cursor: pointer;
}

.share-close:hover {
  color: var(--bad);
  border-color: var(--bad);
}

.share-select-bar {
  display: flex;
  align-items: center;
  justify-content: space-between;
  gap: 12px;
  padding: 0 20px 10px;
  border-bottom: 1px solid var(--line);
  font-size: 12.5px;
  color: var(--ink-2);
}

.share-check-all {
  display: inline-flex;
  align-items: center;
  gap: 6px;
  cursor: pointer;
}

.share-check-all input,
.share-turn-option input {
  accent-color: var(--accent);
  cursor: pointer;
}

.share-selected-count {
  color: var(--ink-3);
  font-family: var(--font-mono);
  font-size: 11.5px;
}

.share-turn-list {
  flex: 1;
  min-height: 0;
  overflow-y: auto;
  padding: 10px 14px;
  display: flex;
  flex-direction: column;
  gap: 4px;
}

.share-empty {
  margin: 0;
  padding: 16px 6px;
  color: var(--ink-3);
  font-size: 13px;
}

.share-turn-option {
  display: flex;
  align-items: flex-start;
  gap: 10px;
  padding: 9px 8px;
  border-radius: 8px;
  cursor: pointer;
  transition: background 0.2s var(--ease-out);
}

.share-turn-option:hover,
.share-turn-option.checked {
  background: var(--paper);
}

.share-turn-option input {
  margin-top: 3px;
}

.share-turn-main {
  display: flex;
  flex-direction: column;
  gap: 3px;
  min-width: 0;
}

.share-turn-number {
  font-family: var(--font-mono);
  font-size: 11px;
  color: var(--ink-3);
}

.share-turn-question {
  font-size: 13.5px;
  line-height: 1.55;
  color: var(--ink);
  word-break: break-word;
  overflow: hidden;
  display: -webkit-box;
  -webkit-line-clamp: 2;
  -webkit-box-orient: vertical;
}

.share-error {
  margin: 0 20px 8px;
  color: var(--bad);
  font-size: 12.5px;
}

.share-dialog-foot {
  display: flex;
  justify-content: flex-end;
  gap: 8px;
  padding: 12px 20px 16px;
  border-top: 1px solid var(--line);
}

.share-btn {
  display: inline-flex;
  align-items: center;
  justify-content: center;
  padding: 8px 14px;
  border: 1px solid var(--line);
  border-radius: 7px;
  font-family: inherit;
  font-size: 13px;
  font-weight: 600;
  cursor: pointer;
  transition: background 0.2s var(--ease-out), border-color 0.2s var(--ease-out), color 0.2s var(--ease-out);
}

.share-btn.ghost {
  background: var(--surface);
  color: var(--ink-2);
}

.share-btn.ghost:hover {
  color: var(--ink);
  background: var(--paper);
}

.share-btn.primary {
  border-color: var(--accent);
  background: var(--accent);
  color: #fff;
}

.share-btn.primary:hover:not(:disabled) {
  border-color: var(--accent-deep);
  background: var(--accent-deep);
}

.share-btn:disabled {
  opacity: 0.45;
  cursor: not-allowed;
}

.share-btn.danger {
  border-color: var(--bad);
  background: var(--bad);
  color: #fff;
}

.share-btn.danger:hover:not(:disabled) {
  border-color: #b63333;
  background: #b63333;
}

/* ---------- 裁剪对话弹窗 ---------- */
.trim-dialog {
  max-height: min(82vh, 760px);
}

.trim-tabs {
  display: flex;
  gap: 4px;
  margin: 0 16px 12px;
  padding: 3px;
  border-radius: 8px;
  background: var(--paper);
}

.trim-tab {
  flex: 1;
  padding: 6px 10px;
  border: none;
  border-radius: 6px;
  background: transparent;
  color: var(--ink-2);
  font-family: inherit;
  font-size: 12.5px;
  font-weight: 600;
  cursor: pointer;
  transition: color 0.2s var(--ease-out), background 0.2s var(--ease-out);
}

.trim-tab:hover:not(:disabled) {
  color: var(--ink);
}

.trim-tab.active {
  background: var(--surface);
  color: var(--accent);
  box-shadow: 0 1px 3px rgba(15, 23, 42, 0.1);
}

.trim-tab:disabled {
  opacity: 0.4;
  cursor: not-allowed;
}

.trim-tip {
  margin: 0 20px 8px;
  color: var(--ink-3);
  font-size: 12.5px;
  line-height: 1.6;
}

.trim-radio-option.disabled {
  opacity: 0.42;
  cursor: not-allowed;
}

.trim-radio-option:not(.disabled) {
  align-items: center;
}

.trim-keep-badge {
  flex: none;
  margin-left: auto;
  padding: 2px 7px;
  border-radius: 999px;
  background: var(--accent-soft);
  color: var(--accent-deep);
  font-size: 11px;
  white-space: nowrap;
}

.trim-summary {
  margin: 0 20px 8px;
  padding: 8px 10px;
  border-radius: 7px;
  background: var(--paper);
  color: var(--ink-2);
  font-size: 12.5px;
  line-height: 1.6;
}

.trim-summary strong {
  color: var(--accent-deep);
}

.trim-confirm-warn {
  margin: 0 20px 10px;
  padding: 9px 10px;
  border: 1px solid rgba(209, 67, 67, 0.28);
  border-radius: 7px;
  background: var(--bad-soft);
  color: var(--bad);
  font-size: 12.5px;
  line-height: 1.6;
}

.share-result {
  display: flex;
  flex-direction: column;
  gap: 10px;
  padding: 6px 20px 20px;
}

.share-result-title {
  margin: 0;
  font-size: 14px;
  font-weight: 600;
  color: var(--ink);
}

.share-result-tip {
  margin: 0;
  color: var(--ink-3);
  font-size: 12.5px;
  line-height: 1.65;
}

.share-link-row {
  display: flex;
  gap: 8px;
}

.share-link-input {
  flex: 1;
  min-width: 0;
  padding: 8px 10px;
  border: 1px solid var(--line);
  border-radius: 7px;
  background: var(--paper);
  color: var(--ink-2);
  font-family: var(--font-mono);
  font-size: 12px;
  outline: none;
}

.share-result-actions {
  display: flex;
  align-items: center;
  justify-content: space-between;
  gap: 12px;
}

.share-open-link {
  color: var(--accent);
  font-size: 13px;
}

.share-open-link:hover {
  text-decoration: underline;
}

/* ---------- 工具调用折叠区 ---------- */
.tool-log {
  margin-top: 10px;
  border-top: 1px dashed var(--line);
  padding-top: 8px;
  font-family: var(--font-mono);
}

.tool-log summary {
  cursor: pointer;
  font-size: 13px;
  color: var(--ink-2);
  user-select: none;
}

.tool-log summary:hover {
  color: var(--accent);
}

.step-item {
  margin-top: 10px;
}

.step-tag {
  font-size: 13px;
  color: var(--ink-3);
  background: var(--paper-deep);
  border: 1px solid var(--line);
  border-radius: 3px;
  padding: 1px 6px;
}

.tool-name {
  font-size: 13px;
  color: var(--accent);
  background: var(--accent-soft);
  border: 1px solid var(--line);
  border-radius: 3px;
  padding: 1px 6px;
}

.tool-result {
  margin: 6px 0 0;
  padding: 8px 10px;
  max-height: 220px;
  overflow: auto;
  background: var(--paper-deep);
  border: 1px solid var(--line);
  border-radius: 4px;
  font-size: 13px;
  line-height: 1.6;
  white-space: pre-wrap;
  word-break: break-word;
  color: var(--ink-2);
}

.msg-bubble.error {
  background: var(--bad-soft);
  border-color: rgba(163, 39, 31, 0.4);
  color: var(--bad);
}

.msg-text {
  white-space: pre-wrap;
}

.thinking {
  display: inline-flex;
  gap: 5px;
  align-items: center;
  margin-left: 2px;
}

/* ---------- 回答末尾的本轮产物 ---------- */
.msg-artifacts {
  margin-top: 12px;
  padding-top: 10px;
  border-top: 1px dashed var(--line);
}

.msg-artifacts-title {
  margin: 0 0 7px;
  font-family: var(--font-mono);
  font-size: 11px;
  letter-spacing: 0.08em;
  color: var(--ink-3);
}

.msg-artifact-list {
  display: flex;
  flex-wrap: wrap;
  gap: 8px;
}

.msg-artifact-card {
  display: inline-flex;
  align-items: center;
  gap: 8px;
  max-width: 100%;
  padding: 7px 10px;
  border: 1px solid var(--line);
  border-radius: 8px;
  background: var(--surface);
  color: var(--ink);
  text-align: left;
  transition: border-color 0.2s var(--ease-out), background 0.2s var(--ease-out);
}

.msg-artifact-card:hover {
  border-color: var(--accent);
  background: var(--accent-soft);
}

.msg-artifact-format {
  flex: none;
  padding: 2px 5px;
  border-radius: 4px;
  background: var(--accent-soft);
  color: var(--accent-deep);
  font-family: var(--font-mono);
  font-size: 10px;
  font-weight: 600;
  letter-spacing: 0.03em;
}

.msg-artifact-name {
  min-width: 0;
  overflow: hidden;
  text-overflow: ellipsis;
  white-space: nowrap;
  font-size: 13px;
  font-weight: 600;
}

.msg-artifact-hint {
  flex: none;
  font-size: 12px;
  color: var(--ink-3);
}

.tdot {
  width: 6px;
  height: 6px;
  border-radius: 50%;
  background: var(--ink-3);
  animation: blink 1.2s var(--ease-out) infinite;
}

.tdot:nth-child(2) {
  animation-delay: 0.18s;
}

.tdot:nth-child(3) {
  animation-delay: 0.36s;
}

/* ---------- 知识库来源卡片 ---------- */
.citations {
  margin-top: 12px;
  padding-top: 10px;
  border-top: 1px dashed var(--line);
}

.citations-title {
  margin: 0 0 6px;
  font-family: var(--font-mono);
  font-size: 11px;
  letter-spacing: 0.08em;
  color: var(--ink-3);
}

.citation-list {
  display: flex;
  flex-direction: column;
  gap: 6px;
}

.citation-card {
  display: flex;
  gap: 8px;
  padding: 8px 10px;
  background: var(--surface);
  border: 1px solid var(--line);
  border-radius: 8px;
}

.citation-index {
  display: flex;
  align-items: center;
  justify-content: center;
  flex: none;
  width: 18px;
  height: 18px;
  margin-top: 1px;
  border-radius: 5px;
  background: var(--accent-soft);
  color: var(--accent-deep);
  font-family: var(--font-mono);
  font-size: 11px;
}

.citation-body {
  min-width: 0;
}

.citation-head {
  margin: 0 0 2px;
  font-size: 12.5px;
  line-height: 1.5;
  color: var(--ink-2);
}

.citation-kb {
  color: var(--ink);
  font-weight: 600;
}

.citation-loc {
  color: var(--ink-3);
}

.citation-snippet {
  display: -webkit-box;
  overflow: hidden;
  margin: 0;
  font-size: 12.5px;
  line-height: 1.6;
  color: var(--ink-2);
  -webkit-box-orient: vertical;
  -webkit-line-clamp: 2;
}

.citation-meta {
  margin: 4px 0 0;
  font-family: var(--font-mono);
  font-size: 11px;
  color: var(--ink-3);
}

/* ---------- 写盘确认卡片 ---------- */
.confirm-bar {
  display: flex;
  flex-direction: column;
  gap: 10px;
  margin: 10px 0;
  padding: 12px 14px;
  background: var(--accent-soft);
  border: 1px solid var(--accent);
  border-radius: 10px;
  animation: rise 0.3s var(--ease-out) both;
}

.confirm-head {
  display: flex;
  flex-wrap: wrap;
  align-items: flex-start;
  justify-content: space-between;
  gap: 14px;
}

.confirm-msg {
  font-size: 15px;
  line-height: 1.6;
  color: var(--ink);
}

.confirm-actions {
  display: flex;
  gap: 8px;
  flex-shrink: 0;
}

.confirm-list {
  max-height: 35vh;
  overflow-y: auto;
  display: flex;
  flex-direction: column;
  gap: 8px;
}

.confirm-action {
  padding: 8px 10px;
  background: var(--paper);
  border: 1px solid var(--line);
  border-radius: 8px;
}

.confirm-action .tool-name {
  font-size: 11px;
  color: var(--accent-deep);
}

.confirm-desc {
  margin: 5px 0 0;
  max-height: 180px;
  overflow: auto;
  white-space: pre-wrap;
  word-break: break-word;
  font-family: var(--font-mono);
  font-size: 12px;
  line-height: 1.55;
  color: var(--ink-2);
}

.confirm-btn {
  font-family: var(--font-mono);
  font-size: 13px;
  letter-spacing: 0.1em;
  padding: 7px 16px;
  border-radius: 999px;
  cursor: pointer;
  transition: background 0.25s var(--ease-out), color 0.25s var(--ease-out), border-color 0.25s var(--ease-out);
}

.confirm-btn.reject {
  background: none;
  border: 1px solid var(--line);
  color: var(--ink-2);
}

.confirm-btn.reject:hover:not(:disabled) {
  border-color: var(--bad);
  color: var(--bad);
  background: var(--bad-soft);
}

.confirm-btn.approve {
  background: var(--accent);
  border: 1px solid var(--accent);
  color: #fff;
}

.confirm-btn.approve:hover:not(:disabled) {
  background: var(--accent-deep);
}

.confirm-btn:disabled {
  opacity: 0.6;
  cursor: not-allowed;
}

/* ---------- 澄清反问面板 ---------- */
.clarify-panel {
  margin: 10px 0;
  padding: 14px 16px;
  background: var(--surface);
  border: 1px solid var(--accent);
  border-radius: 10px;
  animation: rise 0.3s var(--ease-out) both;
}

.clarify-title {
  display: flex;
  align-items: center;
  gap: 8px;
  margin: 0 0 4px;
  font-family: var(--font-mono);
  font-size: 14px;
  letter-spacing: 0.12em;
  color: var(--ink);
}

.clarify-title-dot {
  width: 8px;
  height: 8px;
  border-radius: 50%;
  background: var(--accent);
  box-shadow: 0 0 0 3px var(--accent-soft);
}

.clarify-error {
  margin: 0 0 8px;
  font-size: 13px;
  line-height: 1.6;
  color: var(--bad);
  background: var(--bad-soft);
  border: 1px solid rgba(163, 39, 31, 0.4);
  border-radius: 4px;
  padding: 6px 10px;
}

.clarify-question {
  margin-top: 10px;
  padding-top: 10px;
  border-top: 1px dashed var(--line);
}

.clarify-q-text {
  margin: 0 0 6px;
  font-size: 15px;
  line-height: 1.7;
  color: var(--ink);
}

.clarify-options {
  display: flex;
  flex-wrap: wrap;
  gap: 8px;
}

.clarify-option {
  display: inline-flex;
  align-items: center;
  gap: 6px;
  padding: 6px 12px;
  border: 1px solid var(--line);
  border-radius: 999px;
  font-size: 14px;
  color: var(--ink-2);
  cursor: pointer;
  transition: color 0.2s var(--ease-out), border-color 0.2s var(--ease-out), background 0.2s var(--ease-out);
}

.clarify-option:hover {
  border-color: var(--accent);
  color: var(--accent);
}

.clarify-option.active {
  border-color: var(--accent);
  background: var(--accent-soft);
  color: var(--accent-deep);
}

/* 隐藏原生单选钮但保留可聚焦：label 整块承担选中态反馈 */
.clarify-option input {
  position: absolute;
  opacity: 0;
}

.clarify-open textarea {
  width: 100%;
  resize: vertical;
  padding: 8px 10px;
  border: 1px solid var(--line);
  border-radius: 6px;
  background: var(--paper);
  color: var(--ink);
  font-family: inherit;
  font-size: 14px;
  line-height: 1.6;
  outline: none;
  transition: border-color 0.2s var(--ease-out);
}

.clarify-open textarea:focus {
  border-color: var(--accent);
}

.clarify-actions {
  display: flex;
  align-items: center;
  justify-content: space-between;
  gap: 10px;
  margin-top: 12px;
}

.clarify-tip {
  font-size: 13px;
  color: var(--ink-3);
  line-height: 1.6;
}

/* ---------- 输入区（DeepSeek 风格圆角容器） ---------- */
.composer {
  display: flex;
  flex-direction: column;
  gap: 4px;
  border: 1px solid var(--line);
  background: var(--surface);
  border-radius: 13px;
  padding: 11px 13px 8px;
  box-shadow: 0 8px 24px -20px rgba(17, 17, 22, 0.35);
  transition: border-color 0.25s var(--ease-out), box-shadow 0.25s var(--ease-out);
}

.composer:focus-within {
  border-color: var(--accent);
  box-shadow: 0 0 0 3px var(--accent-soft);
}

.input {
  flex: 1;
  resize: none;
  border: none;
  background: none;
  color: var(--ink);
  font-family: inherit;
  font-size: 15.5px;
  line-height: 1.7;
  padding: 4px 2px;
  outline: none;
}

.input:focus {
  border: none;
}

.input:disabled {
  opacity: 0.6;
}

/* ---------- 会话附件：输入框上方 chips + 回形针入口 ---------- */
.hidden-file {
  display: none;
}

.attachment-tray {
  display: flex;
  flex-wrap: wrap;
  align-items: center;
  gap: 7px;
  padding: 2px 2px 7px;
}

.attachment-chip {
  display: inline-flex;
  align-items: center;
  gap: 7px;
  max-width: 100%;
  border: 1px solid var(--line);
  background: var(--surface);
  color: var(--ink-2);
  border-radius: 999px;
  padding: 5px 10px;
  font-size: 12.5px;
  line-height: 1.2;
}

.attachment-chip.is-parsing {
  border-color: var(--accent);
  background: var(--accent-soft);
  color: var(--accent);
}

.attachment-chip.is-failed {
  border-color: #e3b4b4;
  background: #fff5f5;
  color: #b03030;
}

.attachment-name {
  max-width: 220px;
  overflow: hidden;
  text-overflow: ellipsis;
  white-space: nowrap;
}

.attachment-state {
  color: var(--ink-3);
  font-family: var(--font-mono);
  font-size: 11.5px;
  white-space: nowrap;
}

.attachment-chip.is-parsing .attachment-state,
.attachment-chip.is-failed .attachment-state {
  color: inherit;
}

.attachment-spinner {
  display: inline-block;
  animation: attachment-spin 0.9s linear infinite;
}

@keyframes attachment-spin {
  to {
    transform: rotate(360deg);
  }
}

.attachment-remove {
  border: none;
  background: none;
  color: inherit;
  font-size: 12px;
  line-height: 1;
  padding: 0 1px;
  cursor: pointer;
  opacity: 0.65;
}

.attachment-remove:hover {
  opacity: 1;
}

.attachment-error {
  color: #b03030;
  font-size: 12px;
  max-width: 100%;
  overflow: hidden;
  text-overflow: ellipsis;
  white-space: nowrap;
}

.attach-btn {
  display: inline-flex;
  align-items: center;
  justify-content: center;
  width: 34px;
  height: 34px;
  border: 1px solid var(--line);
  background: var(--surface);
  border-radius: 999px;
  cursor: pointer;
  font-size: 15px;
  line-height: 1;
  transition: border-color 0.2s var(--ease-out), background 0.2s var(--ease-out);
}

.attach-btn:hover:not(:disabled) {
  border-color: var(--accent);
  background: var(--accent-soft);
}

.attach-btn:disabled {
  cursor: not-allowed;
  opacity: 0.55;
}

/* 输入容器底部工具行：左模型选择 + 深度检索开关，右侧发送靠边 */
.composer-toolbar {
  display: flex;
  flex-wrap: wrap;
  align-items: flex-end;
  gap: 10px;
}

.composer-toolbar .send {
  margin-left: auto;
}

/* ---------- 知识库范围选择器（左下角） ---------- */
.scope-picker {
  position: relative;
}

.scope-btn {
  display: inline-flex;
  align-items: center;
  gap: 7px;
  max-width: 220px;
  border: 1px solid var(--line);
  background: var(--surface);
  color: var(--ink-2);
  font-family: var(--font-mono);
  font-size: 13px;
  padding: 7px 12px;
  border-radius: 999px;
  cursor: pointer;
  transition: color 0.2s var(--ease-out), border-color 0.2s var(--ease-out), background 0.2s var(--ease-out);
}

.scope-btn:hover:not(:disabled),
.scope-btn.is-open,
.scope-btn.has-kb {
  color: var(--accent);
  border-color: var(--accent);
  background: var(--accent-soft);
}

.scope-btn:disabled {
  cursor: not-allowed;
  opacity: 0.75;
}

.scope-plus {
  font-size: 15px;
  line-height: 1;
}

.scope-label {
  overflow: hidden;
  text-overflow: ellipsis;
  white-space: nowrap;
}

.scope-lock {
  font-size: 10px;
  opacity: 0.65;
}

.scope-menu {
  position: absolute;
  bottom: calc(100% + 10px);
  left: 0;
  width: 290px;
  max-height: 380px;
  overflow-y: auto;
  padding: 12px;
  background: var(--surface);
  border: 1px solid var(--line);
  border-radius: 8px;
  box-shadow: 0 12px 36px rgba(0, 0, 0, 0.14);
  z-index: 50;
}

.scope-menu-head {
  display: flex;
  align-items: center;
  justify-content: space-between;
  margin-bottom: 8px;
}

.scope-menu-title {
  font-family: var(--font-mono);
  font-size: 13px;
  letter-spacing: 0.1em;
  color: var(--ink-3);
}

.scope-menu-close {
  border: none;
  background: transparent;
  color: var(--ink-3);
  font-size: 13px;
  cursor: pointer;
  padding: 2px 6px;
}

.scope-menu-close:hover {
  color: var(--accent);
}

.scope-search {
  width: 100%;
  margin-bottom: 8px;
  padding: 7px 9px;
  border: 1px solid var(--line);
  border-radius: 6px;
  background: var(--paper);
  color: var(--ink);
  font-family: var(--font-body);
  font-size: 13px;
  outline: none;
  box-sizing: border-box;
}

.scope-search:focus {
  border-color: var(--accent);
}

.scope-option {
  display: flex;
  align-items: center;
  justify-content: space-between;
  gap: 10px;
  width: 100%;
  padding: 8px 9px;
  border: 1px solid transparent;
  border-radius: 6px;
  background: transparent;
  color: var(--ink-2);
  font-family: var(--font-body);
  font-size: 13px;
  text-align: left;
  cursor: pointer;
}

.scope-option:hover,
.scope-option.active {
  background: var(--accent-soft);
  color: var(--accent);
}

.scope-option-name {
  overflow: hidden;
  text-overflow: ellipsis;
  white-space: nowrap;
}

.scope-option small {
  flex: 0 0 auto;
  color: var(--ink-3);
  font-family: var(--font-mono);
  font-size: 11px;
}

.scope-empty {
  margin: 8px 2px 2px;
  color: var(--ink-3);
  font-size: 12px;
  line-height: 1.6;
}

/* ---------- 模型选择器（左下角） ---------- */
.model-picker {
  position: relative;
}

.model-btn {
  display: inline-flex;
  align-items: center;
  gap: 7px;
  border: 1px solid var(--line);
  background: var(--surface);
  color: var(--ink-2);
  font-family: var(--font-mono);
  font-size: 13px;
  padding: 7px 12px;
  border-radius: 999px;
  cursor: pointer;
  transition: color 0.2s var(--ease-out), border-color 0.2s var(--ease-out), background 0.2s var(--ease-out);
}

.model-btn:hover,
.model-btn.is-open {
  color: var(--accent);
  border-color: var(--accent);
  background: var(--accent-soft);
}

.model-dot {
  width: 7px;
  height: 7px;
  border-radius: 50%;
  background: var(--ok);
  box-shadow: 0 0 0 3px var(--ok-soft);
}

.model-label {
  max-width: 180px;
  overflow: hidden;
  text-overflow: ellipsis;
  white-space: nowrap;
}

.model-caret {
  font-size: 11px;
  color: var(--ink-3);
}

/* ---------- 深度检索开关（模型选择右侧） ---------- */
.deep-toggle {
  display: inline-flex;
  align-items: center;
  gap: 7px;
  border: 1px solid var(--line);
  background: var(--surface);
  color: var(--ink-3);
  font-family: var(--font-mono);
  font-size: 13px;
  padding: 7px 12px;
  border-radius: 999px;
  cursor: pointer;
  white-space: nowrap;
  transition: color 0.2s var(--ease-out), border-color 0.2s var(--ease-out), background 0.2s var(--ease-out);
}

.deep-toggle:hover:not(:disabled) {
  color: var(--accent);
  border-color: var(--accent);
}

.deep-toggle:disabled {
  cursor: not-allowed;
  opacity: 0.6;
}

.deep-toggle.is-on {
  color: var(--accent);
  border-color: var(--accent);
  background: var(--accent-soft);
}

.deep-dot {
  width: 7px;
  height: 7px;
  border-radius: 50%;
  background: var(--line);
}

.deep-toggle.is-on .deep-dot {
  background: var(--accent);
  box-shadow: 0 0 0 3px var(--accent-soft);
}

.model-menu {
  position: absolute;
  bottom: calc(100% + 10px);
  left: 0;
  width: 300px;
  max-height: 400px;
  overflow-y: auto;
  padding: 12px;
  background: var(--surface);
  border: 1px solid var(--line);
  border-radius: 8px;
  box-shadow: 0 12px 36px rgba(0, 0, 0, 0.14);
  z-index: 50;
}

.model-menu-head {
  display: flex;
  align-items: center;
  justify-content: space-between;
  margin-bottom: 8px;
}

.model-menu-title {
  font-family: var(--font-mono);
  font-size: 13px;
  letter-spacing: 0.1em;
  color: var(--ink-3);
}

.model-menu-close {
  border: none;
  background: transparent;
  color: var(--ink-3);
  font-size: 13px;
  cursor: pointer;
  padding: 2px 6px;
}

.model-menu-close:hover {
  color: var(--accent);
}

.model-option {
  display: flex;
  align-items: center;
  gap: 8px;
  width: 100%;
  text-align: left;
  border: 1px solid transparent;
  border-radius: 6px;
  background: none;
  padding: 8px 10px;
  cursor: pointer;
  transition: background 0.2s var(--ease-out), border-color 0.2s var(--ease-out);
}

.model-option:hover {
  background: var(--paper-deep);
}

.model-option.active {
  border-color: var(--accent);
  background: var(--accent-soft);
}

.model-option-main {
  flex: 1;
  min-width: 0;
  display: flex;
  flex-direction: column;
  gap: 2px;
}

.model-option-label {
  font-size: 14px;
  color: var(--ink);
  overflow: hidden;
  text-overflow: ellipsis;
  white-space: nowrap;
}

.model-option-sub {
  font-family: var(--font-mono);
  font-size: 12px;
  color: var(--ink-3);
  overflow: hidden;
  text-overflow: ellipsis;
  white-space: nowrap;
}

.model-option-del {
  flex-shrink: 0;
  color: var(--ink-3);
  font-size: 12px;
  padding: 2px 6px;
  border-radius: 3px;
}

.model-option-del:hover {
  color: var(--bad);
  background: var(--bad-soft);
}

.model-menu-divider {
  height: 1px;
  margin: 8px 0;
  background: var(--line);
}

.model-form {
  display: flex;
  flex-direction: column;
  gap: 8px;
}

.model-field {
  display: flex;
  flex-direction: column;
  gap: 4px;
}

.model-field > span {
  font-size: 12px;
  color: var(--ink-3);
}

.model-field input {
  padding: 7px 10px;
  border: 1px solid var(--line);
  border-radius: var(--radius);
  background: var(--surface);
  color: var(--ink);
  font-family: var(--font-mono);
  font-size: 13px;
  outline: none;
  transition: border-color 0.2s var(--ease-out);
}

.model-field input:focus {
  border-color: var(--accent);
}

.model-error {
  margin: 0;
  font-size: 12px;
  color: var(--bad);
}

.model-submit {
  border: none;
  background: var(--accent);
  color: #fff;
  font-family: var(--font-mono);
  font-size: 13px;
  letter-spacing: 0.08em;
  padding: 8px 0;
  border-radius: var(--radius);
  cursor: pointer;
  transition: background 0.2s var(--ease-out);
}

.model-submit:hover {
  background: var(--accent-deep);
}

.send {
  display: inline-flex;
  align-items: center;
  gap: 8px;
  border: none;
  background: var(--accent);
  color: #fff;
  font-size: 13.5px;
  font-weight: 600;
  padding: 8px 15px;
  border-radius: 8px;
  white-space: nowrap;
  transition: background 0.25s var(--ease-out), transform 0.25s var(--ease-out);
}

.send:hover:not(:disabled) {
  background: var(--accent-deep);
  transform: translateY(-1px);
}

.send:disabled {
  background: var(--line);
  color: var(--ink-3);
  cursor: not-allowed;
}

.send-arrow {
  transition: transform 0.25s var(--ease-out);
}

.send:hover:not(:disabled) .send-arrow {
  transform: translateX(4px);
}

/* ---------- 动效 ---------- */
@keyframes rise {
  from {
    opacity: 0;
    transform: translateY(12px);
  }
  to {
    opacity: 1;
    transform: none;
  }
}

@keyframes blink {
  0%,
  100% {
    opacity: 1;
  }
  50% {
    opacity: 0.4;
  }
}

/* ---------- 响应式 ---------- */
@media (max-width: 720px) {
  .layout {
    flex-direction: column;
  }

  .msg-column {
    max-width: 88%;
  }

  .msg-label {
    display: none;
  }

  .question-rail {
    display: none;
  }
}
</style>

<!--
  视口锁定（非 scoped：需作用于 body / .app 全局节点）
  进入聊天页时 body 挂 .chat-locked：整页固定为视口高度、禁止页面滚动，
  对话增长只在 .message-body 内部滚动；离开页面时类被移除，其他页面恢复正常整页滚动。
-->
<style>
body.chat-locked {
  height: 100vh;
  height: 100dvh;
  overflow: hidden;
}

body.chat-locked .app {
  height: 100vh;
  height: 100dvh;
  min-height: 0;
  overflow: hidden;
}

/* ---------- Markdown 正文样式（必须全局非 scoped） ----------
   v-html 注入的内容不带 data-v 属性，scoped 规则（.markdown-body img[data-v-x]）
   匹配不到，会导致图片等按原始尺寸渲染而溢出/被裁切。
   统一挂在 .chat-page 下避免影响其他页面。 */
.chat-page .markdown-body {
  line-height: 1.8;
  font-size: 15.5px;
  word-break: break-word;
  color: var(--ink);
}

/* 回答里的知识库引用编号（v-html 注入，必须非 scoped） */
.chat-page .markdown-body .cite-ref {
  display: inline-block;
  margin: 0 1px;
  padding: 0 4px;
  border-radius: 5px;
  background: var(--accent-soft);
  color: var(--accent-deep);
  font-family: var(--font-mono);
  font-size: 11px;
  line-height: 1.5;
  vertical-align: super;
}

.chat-page .markdown-body > :first-child {
  margin-top: 0;
}

.chat-page .markdown-body > :last-child {
  margin-bottom: 0;
}

.chat-page .markdown-body p {
  margin: 0.5em 0;
}

.chat-page .markdown-body h1,
.chat-page .markdown-body h2,
.chat-page .markdown-body h3,
.chat-page .markdown-body h4,
.chat-page .markdown-body h5,
.chat-page .markdown-body h6 {
  margin: 1.1em 0 0.5em;
  font-weight: 700;
  line-height: 1.4;
}

.chat-page .markdown-body h1 {
  font-size: 1.45em;
}

.chat-page .markdown-body h2 {
  font-size: 1.3em;
}

.chat-page .markdown-body h3 {
  font-size: 1.15em;
}

.chat-page .markdown-body h4,
.chat-page .markdown-body h5,
.chat-page .markdown-body h6 {
  font-size: 1em;
}

.chat-page .markdown-body ul,
.chat-page .markdown-body ol {
  margin: 0.5em 0;
  padding-left: 1.6em;
}

.chat-page .markdown-body li {
  margin: 0.2em 0;
}

.chat-page .markdown-body code {
  font-family: var(--font-mono);
  font-size: 0.9em;
  background: var(--paper-deep);
  border: 1px solid var(--line);
  border-radius: 3px;
  padding: 0.1em 0.35em;
}

.chat-page .markdown-body pre {
  margin: 0.7em 0;
  padding: 12px 14px;
  background: var(--paper-deep);
  border: 1px solid var(--line);
  border-radius: 4px;
  overflow-x: auto;
}

.chat-page .markdown-body pre code {
  background: none;
  border: none;
  padding: 0;
  font-size: 0.85em;
}

.chat-page .markdown-body blockquote {
  margin: 0.7em 0;
  padding: 0.2em 1em;
  border-left: 3px solid var(--accent);
  color: var(--ink-2);
  background: var(--accent-soft);
}

.chat-page .markdown-body table {
  border-collapse: collapse;
  margin: 0.7em 0;
  max-width: 100%;
  display: block;
  overflow-x: auto;
}

.chat-page .markdown-body th,
.chat-page .markdown-body td {
  border: 1px solid var(--line);
  padding: 6px 12px;
  text-align: left;
}

.chat-page .markdown-body th {
  background: var(--paper-deep);
  font-weight: 600;
}

.chat-page .markdown-body a {
  color: var(--accent);
  text-decoration: underline;
}

.chat-page .markdown-body img {
  display: block;
  max-width: 100%;
  height: auto; /* 等比缩放，防止宽图拉伸变形 */
  margin: 8px 0;
  border: 1px solid var(--line);
  border-radius: 2px;
}

.chat-page .markdown-body hr {
  border: none;
  border-top: 1px solid var(--line);
  margin: 1em 0;
}

/* v-html / JS 创建的裂图占位（同样不带 data-v，需全局） */
.chat-page .msg-img-fallback {
  display: inline-block;
  font-family: var(--font-mono);
  font-size: 12px;
  color: var(--ink-3);
  padding: 4px 0;
}
</style>
