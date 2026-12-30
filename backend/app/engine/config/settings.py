"""统一配置中心：pydantic-settings 聚合，环境变量名经 ``validation_alias`` 映射。

settings 在 import 时实例化一次；运行时改值请 monkeypatch 域对象属性。
"""

from __future__ import annotations

import os
from typing import Literal

from dotenv import load_dotenv
from pydantic import BaseModel, Field
from pydantic_settings import BaseSettings, SettingsConfigDict

# 全项目仅此一处加载 .env；子 Settings 类从 os.environ 读取
load_dotenv()

# 部分桌面代理导出 socks://，HTTPX 只接受明确的版本。仅规范当前进程，保留代理优先级和 NO_PROXY。
for _key in ("ALL_PROXY", "all_proxy", "HTTP_PROXY", "http_proxy", "HTTPS_PROXY", "https_proxy"):
    if os.getenv(_key, "").lower().startswith("socks://"):
        os.environ[_key] = "socks5://" + os.environ[_key].split("://", 1)[1]


class LLMSettings(BaseSettings):
    """大语言模型配置（默认走阿里云百炼 OpenAI 兼容接口，可切 DeepSeek 官方平台）。"""

    model_config = SettingsConfigDict(extra="ignore")

    # 供应商选择：alibaba=阿里云百炼（默认）；deepseek=DeepSeek 官方平台（见 DeepSeekSettings）
    provider: Literal["alibaba", "deepseek"] = Field(default="alibaba", validation_alias="LLM_PROVIDER")
    model: str = Field(default="deepseek-v4-flash", validation_alias="MODEL")
    # 模型输入窗口（token）：会话压缩的触发线（窗口 × 50%）按它算
    # （见 assistant/middleware/compaction.py，取值入口 current_context_window）。
    # 按所用模型的真实窗口填——填小了过早压缩、填大了窗口溢出前不压缩，都不报错，只是行为悄悄变。
    context_window: int = Field(default=500_000, validation_alias="MODEL_CONTEXT_WINDOW")
    base_url: str = Field(
        default="https://dashscope.aliyuncs.com/compatible-mode/v1",
        validation_alias="ALIBABA_BASE_URL",
    )
    api_key: str = Field(default="", validation_alias="ALIBABA_API_KEY")
    temperature: float = 0.1


class DeepSeekSettings(BaseSettings):
    """DeepSeek 官方平台配置（``LLM_PROVIDER=deepseek`` 时启用）。"""

    model_config = SettingsConfigDict(extra="ignore")

    api_key: str = Field(default="", validation_alias="DEEPSEEK_API_KEY")
    base_url: str = Field(default="https://api.deepseek.com", validation_alias="DEEPSEEK_BASE_URL")
    model: str = Field(default="deepseek-flash", validation_alias="DEEPSEEK_MODEL")
    # 默认关思考：助手一轮十几到几十次调用，思考是主要耗时与成本项；需要时再开
    enable_thinking: bool = Field(default=False, validation_alias="DEEPSEEK_ENABLE_THINKING")
    # 思考强度（官方取值 low/high/max，默认 high；关闭思考走 enable_thinking）
    reasoning_effort: Literal["low", "high", "max"] = Field(default="high", validation_alias="DEEPSEEK_REASONING_EFFORT")
    # 模型输入窗口（token）：两家平台的窗口各配各的（含义见 LLMSettings.context_window）
    context_window: int = Field(default=500_000, validation_alias="DEEPSEEK_CONTEXT_WINDOW")


class EmbeddingSettings(BaseSettings):
    """硅基流动嵌入和精排共用 API 密钥。"""

    model_config = SettingsConfigDict(extra="ignore")

    api_key: str = Field(default="", validation_alias="SILICONFLOW_API_KEY", repr=False)
    rpm: int = Field(default=1800, gt=0, validation_alias="SILICONFLOW_RPM")
    tpm: int = Field(default=450000, gt=0, validation_alias="SILICONFLOW_TPM")
    # Pro 模型单独计 TPM，与普通模型共享 RPM。
    tpm_pro: int = Field(default=1_000_000, gt=0, validation_alias="SILICONFLOW_TPM_PRO")
    pro_fallback: bool = Field(default=False, validation_alias="SILICONFLOW_PRO_FALLBACK")
    search_reserve_percent: int = Field(default=10, ge=0, lt=100, validation_alias="SILICONFLOW_SEARCH_RESERVE_PERCENT")
    quota_group: str = Field(default="default", min_length=1, validation_alias="SILICONFLOW_QUOTA_GROUP")
    # 可选的本地 tokenizer，用于切分和限流
    model_path: str = Field(default="", validation_alias="EMBEDDING_MODEL_PATH")
    model_name: str = Field(default="BAAI/bge-m3", validation_alias="EMBEDDING_MODEL")
    dim: int = Field(default=1024, validation_alias="EMBEDDING_DIM")


class MilvusSettings(BaseSettings):
    """Milvus 向量数据库配置。"""

    model_config = SettingsConfigDict(extra="ignore")

    uri: str = Field(default="http://localhost:19530", validation_alias="MILVUS_URI")
    token: str = Field(default="", validation_alias="MILVUS_TOKEN")


class MineruSettings(BaseSettings):
    """MinerU 文档解析服务配置。"""

    model_config = SettingsConfigDict(extra="ignore")

    url: str = Field(default="", validation_alias="MINERU_BASE_URL")
    token: str = Field(default="", validation_alias="MINERU_API_KEY")
    # 单批轮询超时：全本手册分片多，16 片并发解析可能需要 >10 分钟
    poll_timeout_seconds: float = Field(default=600.0, gt=0, validation_alias="MINERU_POLL_TIMEOUT")


class MinioSettings(BaseSettings):
    """MinIO 对象存储配置。"""

    model_config = SettingsConfigDict(extra="ignore")

    endpoint: str = Field(default="localhost:9000", validation_alias="MINIO_ENDPOINT")
    access_key: str = Field(default="admin", validation_alias="MINIO_ACCESS_KEY")
    secret_key: str = Field(default="", validation_alias="MINIO_SECRET_KEY")
    bucket: str = Field(default="textbook-assets", validation_alias="MINIO_BUCKET")
    secure: bool = Field(default=False, validation_alias="MINIO_SECURE")


class PostgresSettings(BaseSettings):
    """PostgreSQL 配置（LangGraph checkpoint 持久化）。

    对话图使用独立 ``assistant`` schema，由连接 search_path 隔离；
    摄入图不挂 checkpointer，不需要额外 schema。
    """

    model_config = SettingsConfigDict(extra="ignore")

    uri: str = Field(
        default="postgresql://postgres:postgres@localhost:5432/mosaic",
        validation_alias="POSTGRES_URI",
    )
    assistant_schema: str = Field(default="assistant", validation_alias="POSTGRES_ASSISTANT_SCHEMA")
    # 长期记忆用 LangGraph AsyncPostgresStore；表由 store.setup() 建在该 schema
    memory_schema: str = Field(default="memory_store", validation_alias="POSTGRES_MEMORY_SCHEMA")
    pool_min_size: int = Field(default=1, validation_alias="POSTGRES_POOL_MIN_SIZE")
    pool_max_size: int = Field(default=5, validation_alias="POSTGRES_POOL_MAX_SIZE")
    # checkpoint 连接池（psycopg_pool）：取连接超时、空闲回收、连接寿命
    pool_timeout: float = Field(default=30.0, validation_alias="POSTGRES_POOL_TIMEOUT")
    pool_max_idle: float = Field(default=600.0, validation_alias="POSTGRES_POOL_MAX_IDLE")
    pool_max_lifetime: float = Field(default=3600.0, validation_alias="POSTGRES_POOL_MAX_LIFETIME")
    # 应用表连接池（SQLAlchemy AsyncEngine）：auth/knowledge 等业务表
    app_pool_size: int = Field(default=5, validation_alias="POSTGRES_APP_POOL_SIZE")
    app_pool_max_overflow: int = Field(default=10, validation_alias="POSTGRES_APP_POOL_MAX_OVERFLOW")
    app_pool_timeout: float = Field(default=30.0, validation_alias="POSTGRES_APP_POOL_TIMEOUT")


class AuthSettings(BaseSettings):
    """认证配置：所有客户端都走服务端 session。

    session ID 只存在 HttpOnly cookie 里，服务端存 SHA-256；CSRF 用「会话内
    同步令牌」——登录响应下发，写请求通过 ``AUTH_CSRF_HEADER_NAME`` 回传。
    没有匿名回退，也没有其他令牌通道。
    """

    model_config = SettingsConfigDict(extra="ignore")

    password_min_length: int = Field(default=8, validation_alias="AUTH_PASSWORD_MIN_LENGTH")

    # 浏览器会话：空闲超时 + 绝对超时；cookie 的 Max-Age 按绝对超时下发
    session_idle_minutes: int = Field(
        default=120, gt=0, validation_alias="AUTH_SESSION_IDLE_MINUTES"
    )
    session_absolute_days: int = Field(
        default=30, gt=0, validation_alias="AUTH_SESSION_ABSOLUTE_DAYS"
    )
    # 每次请求都写 last_seen 太贵；间隔小于该值就跳过滑动续期
    session_touch_interval_seconds: int = Field(
        default=60, gt=0, validation_alias="AUTH_SESSION_TOUCH_INTERVAL_SECONDS"
    )
    session_cookie_name: str = Field(
        default="mosaic_sid", validation_alias="AUTH_SESSION_COOKIE_NAME"
    )

    # 本地 http 开发可 cookie_secure=false；生产必须 true。
    # 生产建议 cookie 名用 __Host- 前缀（要求 Secure、Path=/、无 Domain）。
    cookie_secure: bool = Field(default=False, validation_alias="AUTH_COOKIE_SECURE")
    cookie_samesite: Literal["lax", "strict", "none"] = Field(
        default="lax", validation_alias="AUTH_COOKIE_SAMESITE"
    )
    cookie_domain: str = Field(default="", validation_alias="AUTH_COOKIE_DOMAIN")
    csrf_header_name: str = Field(
        default="X-CSRF-Token", validation_alias="AUTH_CSRF_HEADER_NAME"
    )
    # 逗号分隔；allow_credentials=True 时不能用 *
    # 本地同时放行 localhost 与 127.0.0.1，避免浏览器地址栏写法不同导致登录/注册 403
    cors_origins: str = Field(
        default="http://localhost:5173,http://127.0.0.1:5173",
        validation_alias="CORS_ORIGINS",
    )

    @property
    def cors_origin_list(self) -> list[str]:
        return [origin.strip() for origin in self.cors_origins.split(",") if origin.strip()]


class KnowledgeSettings(BaseSettings):
    """知识库上传与摄入任务限制。

    单文件上限 500MB；PDF 解析器会把超过 MinerU 200MB 单包限制的文件切分后分批上传。
    总上限是单次任务所有文件的合计。
    """

    model_config = SettingsConfigDict(extra="ignore")

    concurrency: int = Field(default=3, ge=1, le=16, validation_alias="KNOWLEDGE_CONCURRENCY")
    upload_max_files: int = Field(default=50, gt=0, validation_alias="KNOWLEDGE_UPLOAD_MAX_FILES")
    upload_max_file_mb: int = Field(default=500, gt=0, validation_alias="KNOWLEDGE_UPLOAD_MAX_FILE_MB")
    upload_max_total_mb: int = Field(default=500, gt=0, validation_alias="KNOWLEDGE_UPLOAD_MAX_TOTAL_MB")
    # 软配额：防止单用户/单库无限增长；真正的大规模限流仍应放在网关
    max_bases_per_user: int = Field(default=20, gt=0, validation_alias="KNOWLEDGE_MAX_BASES_PER_USER")
    max_documents_per_kb: int = Field(
        default=200, gt=0, validation_alias="KNOWLEDGE_MAX_DOCUMENTS_PER_KB"
    )
    # 请求体上限（Content-Length 预检）；上传总量 500MB，留 multipart 开销
    max_request_mb: int = Field(default=550, gt=0, validation_alias="KNOWLEDGE_MAX_REQUEST_MB")


class AttachmentSettings(BaseSettings):
    """聊天会话附件：上传/解析限制与保留期。"""

    model_config = SettingsConfigDict(extra="ignore")

    max_file_mb: int = Field(default=50, gt=0, validation_alias="ATTACHMENT_MAX_FILE_MB")
    max_files_per_session: int = Field(default=10, gt=0, validation_alias="ATTACHMENT_MAX_FILES")
    ttl_hours: int = Field(default=48, gt=0, validation_alias="ATTACHMENT_TTL_HOURS")
    parse_timeout_seconds: int = Field(
        default=300, gt=0, validation_alias="ATTACHMENT_PARSE_TIMEOUT_SECONDS"
    )


class MemorySettings(BaseSettings):
    """长期记忆：语义索引与轮首选择。

    语义检索依赖 pgvector + 硅基流动 BGE-M3；索引初始化失败时 Store 会降级为无索引，
    记忆仍可读写，只是检索退回关键词/最近条目。
    """

    model_config = SettingsConfigDict(extra="ignore")

    enabled: bool = Field(default=True, validation_alias="MEMORY_ENABLED")
    semantic_enabled: bool = Field(default=False, validation_alias="MEMORY_SEMANTIC_ENABLED")
    # 轮首注入硬上限；内部再按 always-on / relevant 分预算
    snapshot_chars: int = Field(default=2000, gt=0, validation_alias="MEMORY_SNAPSHOT_CHARS")
    always_on_chars: int = Field(default=800, gt=0, validation_alias="MEMORY_ALWAYS_ON_CHARS")
    relevant_chars: int = Field(default=600, gt=0, validation_alias="MEMORY_RELEVANT_CHARS")
    relevant_limit: int = Field(default=4, gt=0, validation_alias="MEMORY_RELEVANT_LIMIT")


class RateLimitSettings(BaseSettings):
    """请求限流（slowapi）。

    memory:// 只在本进程内有效；多 worker / 多实例部署要换 redis:// 等共享存储。
    限流值用 limits 的字符串语法（如 ``10/minute``）。
    """

    model_config = SettingsConfigDict(extra="ignore")

    enabled: bool = Field(default=True, validation_alias="RATE_LIMIT_ENABLED")
    storage_uri: str = Field(default="memory://", validation_alias="RATE_LIMIT_STORAGE_URI")
    login: str = Field(default="10/minute", validation_alias="RATE_LIMIT_LOGIN")
    upload: str = Field(default="5/minute", validation_alias="RATE_LIMIT_UPLOAD")
    mutation: str = Field(default="60/minute", validation_alias="RATE_LIMIT_MUTATION")


class WebSearchSettings(BaseSettings):
    """百炼 WebSearch MCP 联网搜索配置。"""

    model_config = SettingsConfigDict(extra="ignore")

    mcp_url: str = Field(
        default="https://dashscope.aliyuncs.com/api/v1/mcps/WebSearch/mcp",
        validation_alias="WEB_SEARCH_MCP_URL",
    )
    tool_name: str = Field(default="bailian_web_search", validation_alias="WEB_SEARCH_TOOL")
    search_count: int = Field(default=3, validation_alias="WEB_SEARCH_COUNT")


class RerankSettings(BaseSettings):
    """硅基流动精排。"""

    model_config = SettingsConfigDict(extra="ignore")

    model_name: str = Field(default="BAAI/bge-reranker-v2-m3", validation_alias="RERANKER_MODEL")
    top_k: int = Field(default=5, gt=0, validation_alias="RERANKER_TOP_K")
    cross_kb_top_k: int = Field(default=10, gt=0, validation_alias="RERANKER_CROSS_KB_TOP_K")
    retrieval_pool: int = Field(default=40, gt=0, validation_alias="RETRIEVAL_CANDIDATE_POOL")
    candidate_pool: int = Field(default=20, gt=0, validation_alias="RERANKER_CANDIDATE_POOL")
    source_mode: Literal["text", "heading", "local", "source"] = Field(default="source", validation_alias="RERANKER_SOURCE_MODE")
    keep_first: int = Field(default=2, ge=0, validation_alias="RERANKER_KEEP_FIRST")
    # 旧 RRF+精排加权融合权重仅用于复现历史配置
    fusion_alpha: float = Field(default=0.6, validation_alias="RERANKER_FUSION_ALPHA")

    def limits(self, scope_count: int) -> tuple[int, int, int]:
        """返回每库检索深度、精排总上限、最终条数。各阶段受上游预算约束。"""
        if scope_count < 1:
            raise ValueError("至少需要一个检索范围")
        depth = (self.retrieval_pool + scope_count - 1) // scope_count
        pool = min(self.retrieval_pool, self.candidate_pool)
        return depth, pool, min(pool, self.cross_kb_top_k if scope_count > 1 else self.top_k)


class BudgetSettings(BaseSettings):
    """会话成本预算护栏配置（per-session 加权 token 上限，口径见 app/engine/trace/llm_usage.weighted_cost）。"""

    model_config = SettingsConfigDict(extra="ignore")

    enabled: bool = Field(default=True, validation_alias="BUDGET_ENABLED")
    # 会话累计加权 token 上限；默认 100w：≈30 个中位轮、≈¥2-3 量级——护栏兜的是失控会话，
    # 且超限只是降级（停追问/收尾说明）不是中断。标定口径见 logs/<日期>/metrics.log 的 turn_cost
    limit: float = Field(default=1_000_000, validation_alias="BUDGET_LIMIT")
    # 缓存命中 token 的折扣权重（与 tool_history「命中按 20% 计费折算」的既有口径一致）
    cache_weight: float = Field(default=0.2, validation_alias="BUDGET_CACHE_WEIGHT")
    # 输出 token 相对未命中输入 token 的权重（DeepSeek 系输出单价约为输入的数倍）
    output_weight: float = Field(default=4.0, validation_alias="BUDGET_OUTPUT_WEIGHT")


class TraceSettings(BaseSettings):
    """观测落盘保真度（steps 时间线里 message/工具结果的正文留多少）。

    三档：digest 只留长度与指纹（最省，判「两次调用是否同前缀」够用）；preview 另留首尾
    摘要（排障主用档）；full 连正文一起落（日志大 10~20 倍，只在复现具体问题时开）。
    单个助手调用的输入有一两万 token，全量落盘会让单条记录膨胀到数百 KB。
    """

    model_config = SettingsConfigDict(extra="ignore")

    payload: Literal["digest", "preview", "full"] = Field(default="preview", validation_alias="TRACE_PAYLOAD")
    preview_head: int = Field(default=120, validation_alias="TRACE_PREVIEW_HEAD")
    preview_tail: int = Field(default=40, validation_alias="TRACE_PREVIEW_TAIL")


class Settings(BaseModel):
    """顶层配置聚合：实例化一次后按域访问。"""

    llm: LLMSettings = Field(default_factory=LLMSettings)
    deepseek: DeepSeekSettings = Field(default_factory=DeepSeekSettings)
    embedding: EmbeddingSettings = Field(default_factory=EmbeddingSettings)
    milvus: MilvusSettings = Field(default_factory=MilvusSettings)
    mineru: MineruSettings = Field(default_factory=MineruSettings)
    minio: MinioSettings = Field(default_factory=MinioSettings)
    postgres: PostgresSettings = Field(default_factory=PostgresSettings)
    auth: AuthSettings = Field(default_factory=AuthSettings)
    knowledge: KnowledgeSettings = Field(default_factory=KnowledgeSettings)
    attachments: AttachmentSettings = Field(default_factory=AttachmentSettings)
    memory: MemorySettings = Field(default_factory=MemorySettings)
    rate_limit: RateLimitSettings = Field(default_factory=RateLimitSettings)
    web_search: WebSearchSettings = Field(default_factory=WebSearchSettings)
    rerank: RerankSettings = Field(default_factory=RerankSettings)
    budget: BudgetSettings = Field(default_factory=BudgetSettings)
    trace: TraceSettings = Field(default_factory=TraceSettings)
