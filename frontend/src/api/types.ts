/* ============================================================
   后端接口类型定义：只保留当前在用的响应结构
   ============================================================ */

/** GET /knowledge-bases 知识库条目（PG knowledge.knowledge_bases） */
export interface KnowledgeBaseInfo {
  id: string
  name: string
  description: string
  status: string
  document_count: number
  created_at: string
  updated_at: string
}

/** GET /knowledge-bases 分页响应；total 是 KB 数，total_documents 是全量文档合计 */
export interface KnowledgeBasePage {
  items: KnowledgeBaseInfo[]
  total: number
  page: number
  page_size: number
  total_documents: number
}

/** GET /knowledge-bases/{id}/documents 已入库文档 */
export interface KnowledgeDocumentInfo {
  doc_id: string
  filename: string
  chunk_count: number
  created_at: string
  updated_at: string
}

/** GET /knowledge-bases/{id}/documents 分页响应；total 用于分页器，默认每页 10 条 */
export interface KnowledgeDocumentPage {
  items: KnowledgeDocumentInfo[]
  total: number
  page: number
  page_size: number
}

/** 摄入任务状态：queued → running → succeeded/partial/failed/cancelled */
export type IngestionTaskStatus =
  | 'queued'
  | 'running'
  | 'succeeded'
  | 'partial'
  | 'failed'
  | 'cancelled'

/** 摄入阶段：前端用于显示解析/切分/增强/索引进度 */
export type IngestionStage =
  | 'queued'
  | 'parsing'
  | 'chunking'
  | 'enriching'
  | 'indexing'
  | 'finished'

/** POST /knowledge-bases/{id}/documents 与任务查询响应 */
export interface IngestionTaskInfo {
  task_id: string
  kb_id: string
  status: IngestionTaskStatus
  stage: IngestionStage
  file_count: number
  success_count: number
  failed_count: number
  error: string | null
  created_at: string
  updated_at: string
  finished_at: string | null
}

/** 处理过程时间线里的一步：思考（thought）或工具结果（tool），按到达顺序穿插 */
export type StepItem =
  | { type: 'thought'; content: string }
  | { type: 'tool'; name: string; content?: string }

/** 知识库引用来源（done 事件与 /history 回显带回），用于回答下方来源卡片 */
export interface Citation {
  /** 短引用 id：回答里的 [ch_xxxxxxxx] 标记按它映射到卡片编号 */
  id: string
  /** 完整 chunk id（观测/审计用，前端不展示） */
  chunk_id?: string
  kind: 'kb'
  kb_id?: string
  kb_name?: string
  doc_id?: string
  /** 章节/小节位置 */
  location?: string
  page_start?: number | null
  page_end?: number | null
  /** 片段摘要，卡片里截断展示 */
  snippet?: string
}

/** GET /assistant/sessions 会话摘要 */
export interface SessionInfo {
  session_id: string
  /** 首条用户提问（侧栏标题）；截断由后端完成 */
  title: string
  updated_at: string
  message_count: number
  /** 最新用户问题原文；截断等展示整形由前端负责 */
  last_question: string
  /** 会话锁定的单库；null 表示通用对话 */
  kb_id: string | null
  kb_name: string | null
}

/** GET /assistant/history 会话消息与知识库范围 */
export interface HistoryResponse {
  messages: HistoryMessage[]
  kb_id: string | null
  kb_name: string | null
  /** 临时会话：历史回显时同步锁定记忆开关 */
  memory_enabled?: boolean
}

/** 公开分享页中的一轮问答（一问一答为最小快照单元） */
export interface ShareTurn {
  question: string
  answer: string
  citations?: Citation[]
}

/** POST /assistant/shares 创建结果 */
export interface CreateShareResponse {
  share_id: string
  title: string
  created_at: string
}

/** GET /shares/{share_id} 公开分享内容 */
export interface ShareResponse {
  share_id: string
  title: string
  created_at: string
  turns: ShareTurn[]
}

/** 长期记忆类型/状态（与后端 memory_schema 对齐） */
export type MemoryKind = 'fact' | 'preference' | 'goal' | 'project' | 'procedure' | 'progress'
export type MemoryStatus = 'active' | 'candidate' | 'superseded' | 'archived'

/** GET /assistant/memories 单条记忆 */
export interface MemoryItem {
  memory_id: string
  kind: MemoryKind
  content: string
  source: string
  confidence: number
  status: MemoryStatus
  importance: number
  project_id: string | null
  tags: string[]
  created_at: string
  updated_at: string
  version: number
}

/** 情节记忆（GET /assistant/memories/episodes） */
export interface MemoryEpisode {
  memory_id: string
  content: string
  summary: string
  session_id: string | null
  project_id: string | null
  topics: string[]
  decisions: string[]
  artifacts: string[]
  open_threads: string[]
  status: string
  created_at: string
  updated_at: string
}

/** 本轮产物引用（done 事件与 /history 回显带回），用于回答末尾的产物卡片 */
export interface TurnArtifact {
  filename: string
  rel_path: string
  format: string
}

/** GET /assistant/history 消息条目 */
export interface HistoryMessage {
  role: 'user' | 'assistant'
  content: string
  /** 思考 + 检索工具结果按真实顺序穿插的时间线（历史回显折叠展示） */
  steps?: StepItem[]
  /** 本轮知识库来源卡片（历史回显与实时 done 事件同构） */
  citations?: Citation[]
  /** 本轮产物（历史回显与实时 done 事件同构） */
  artifacts?: TurnArtifact[]
}

/** 对话模型配置（用户本地偏好）：切换/新增模型用，随 /assistant/chat 请求传给后端 */
export interface ModelConfig {
  /** 本地唯一 id（uuid） */
  id: string
  /** 展示名（用户起名，如「DeepSeek 主力」） */
  label: string
  /** 模型名（OpenAI 兼容，如 deepseek-v4-flash） */
  model: string
  /** OpenAI 兼容地址 */
  base_url: string
  /** 密钥 */
  api_key: string
}
