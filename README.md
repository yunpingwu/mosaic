# Mosaic · Personal Knowledge Workbench

面向个人知识工作的工作台：把文档、资料与对话整理成**可检索、可计划、可产出、会记住你**的工作空间，覆盖文档摄入、混合检索、多轮助手、文件产物、长期记忆与离线评测。

![CI](https://github.com/yunpingwu/mosaic/actions/workflows/ci.yml/badge.svg) ![python](https://img.shields.io/badge/Python-3.13-blue) ![framework](https://img.shields.io/badge/Assistant-LangGraph%20%2B%20FastAPI-green)

## 核心指标

| 指标 | 结果 | 说明 |
|---|---|---|
| 检索证据找齐率（594 题） | **469/594** | 给定正确库范围，单库 451/552，跨库 18/42，详见[检索报告](backend/app/engine/eval/results-2026-12-30-pool.md) |
| 多轮会话评测 | **50 会话 × 200 轮全部通过** | 无会话串扰；检索触发率 88% → 99%，追问轮 hit@5 0.662 → 0.887 |
| 跨轮缓存命中率 | 49% → **92%** | 13 轮会话逐次调用实测：静态壳 + 尾部本轮指令 + 往轮原文回收让断裂点只随轮首前移（历史评测数据） |

多轮会话和缓存命中率来自历史评测。当前工作见 [Agent 第二阶段审计与优化计划](docs/agent-phase-2.md)和[并发摄入验证](docs/ingestion-load-check.md)。

## 架构

系统由两条 LangGraph 流水线组成，共享一套存储（Milvus / PostgreSQL / MinIO）：

```mermaid
flowchart LR
  subgraph ingest [文档摄入流水线 ingestion]
    Files[上传文件] --> Parse[按格式解析为统一文档]
    Parse --> Chunk[按标题或段落切块]
    Chunk --> Index[校验分块、上传资产与远程嵌入]
    Index --> Store[(Milvus + MinIO)]
  end

  subgraph assistant [问答助手 assistant]
    Q[用户消息 SSE] --> Ctx[静态壳 + 尾部本轮指令<br/>知识库名 / 任务目标]
    Ctx --> React[ReAct 循环<br/>检索/读写/澄清工具编排]
    React --> R[FastAPI SSE 流式输出]
  end

  Store -.knowledge_search.-> React
```

### 检索链路（混合召回 + 精排）

- **检索问句**：由模型在 ReAct 循环里结合对话历史自行组织成自包含问句（检索侧无状态，不读历史），不做前置改写，省一次 LLM 往返；
- **混合召回**：硅基流动 BGE-M3 稠密向量 + Milvus BM25 中文全文检索（WeightedRanker 0.8/0.2），Milvus 单请求完成，单库默认召回 40 条候选；
- **精排**：BGE-Reranker-v2-m3 默认精排 20 条候选，单库返回 5 条，跨库返回 10 条。
- **上下文控制**（轮首指令、历史回收与归档）：
  1. **静态壳 + 尾部本轮指令**：system prompt 只装全局静态内容，知识库范围和用户偏好每轮作为一条尾部 SystemMessage 追加一次，用户原话保留在用户消息中——前缀缓存从第一条 token 起命中；
  2. **工作区与检索证据**：每个会话使用独立任务目录。历史产物生成参数和文件正文不自动发回模型，先用 `list_files` 定位，再用 `read_file` 读取或向脚本提供原件。可回收的大段检索正文在往轮视图中缩写，保留实际引用的片段编号、位置与简短摘录。历史和实时步骤默认展示预览，长结果可分页展开。单条和累计预算见[工具结果与上下文预算](docs/agent-session-storage.md#工具结果与上下文预算)。
  3. **会话压缩**：在轮首按当前模型窗口的 90% 尝试压缩，默认保留最近两轮。前端模型配置可填写 `context_window`（Token），留空时沿用服务端 `MODEL_CONTEXT_WINDOW` 或 `DEEPSEEK_CONTEXT_WINDOW`，超出时取服务端上限。长摘要输入按序列化长度分段，任一段失败时保留原始历史。归档成功后才移出旧消息。

### 助手能力

- 主模型按本轮要求和可用资源选择工具。用户输入中的关键词不会改变工具权限。关闭「联网搜索」后，后端禁用网页搜索和抓取。
- `knowledge_list`、`knowledge_search` 和 `knowledge_outline` 用于知识库检索。`web_search` 使用 DeepSeek Search，`web_fetch` 直接读取指定网页。文件交付保留人工审批。
- 单次运行默认允许 80 次主模型调用，最后一次留给收尾。各工具次数见[工具注册表](backend/app/engine/assistant/tools/registry.py)。历史用量不会触发会话降级。
- 会话状态经 PostgreSQL checkpointer（`AsyncPostgresSaver`）持久化，`thread_id = user_id:session_id`，支持断流续跑与写盘确认 resume；对话使用独立 `assistant` schema（摄入图不挂 checkpointer）。

## 技术栈

LangGraph / LangChain · FastAPI (SSE) · Milvus 2.6 · PostgreSQL · MinIO · BGE-M3 · BGE-Reranker-v2-m3 · MinerU · Vue 3 / TypeScript · Docker · uv · pytest / ruff

## 快速开始

```bash
# 1. 启动依赖中间件（Milvus + etcd + MinIO + PostgreSQL）
#    Redis 为预留服务，需要时加 --profile redis
docker compose -f docker/docker-compose.yml up -d

# 2. 后端：安装依赖并配置环境变量
cd backend
uv sync
cp .env.example .env   # 填 LLM API Key、MinerU Key；POSTGRES_URI 与 compose 默认值保持一致

# 首次启动或升级到 PostgreSQL 共享限流时执行，脚本幂等
docker exec -i postgres-db psql -U postgres -d mosaic < ../sql/init.sql

# 3. 启动后端（启动时初始化 checkpoint、会话摘要和长期记忆表）
# 必须在 backend 目录用 -m；直接 python app/main.py 会找不到 app 包
uv run python -m app.main   # http://localhost:8000, 交互式文档见 /docs

# 4. 前端（Node.js 22.13+ 或 24+）：另开终端
cd frontend
cp .env.example .env
npm ci
npm run dev                     # http://localhost:5173
```

实际部署建议把 compose、`.env` 和数据都放在仓库外（例如 `/home/ypw/docker/mosaic/`）：

```bash
docker compose --env-file /home/ypw/docker/mosaic/.env \
  -f /home/ypw/docker/mosaic/docker-compose.yml up -d
```

仓库里的 `docker/docker-compose.yml` 只作为参考实例；数据路径默认 `${DATA_ROOT:-./data}`，部署时用外部 `.env` 把 `DATA_ROOT` 指到仓库外目录。PostgreSQL 使用 `pgvector/pgvector:pg17`（长期记忆语义索引依赖 pgvector）。

若使用本地 compose 的 Milvus / MinIO，`.env` 里 `MILVUS_URI` 用 `http://localhost:19530`、`MINIO_ENDPOINT` 用 `localhost:9000`，MinIO 凭据与 compose 的 `MINIO_ROOT_USER/PASSWORD` 保持一致；继续用远程存储则保留原值。

联网搜索需要 `DEEPSEEK_API_KEY`，对话使用百炼时也一样。`web_search` 只向 [DeepSeek Search API](https://api-docs.deepseek.com/zh-cn/guides/search/) 发送模型生成的检索词和结果条数，独立计费。默认 `WEB_SEARCH_COUNT=3`，范围 1 至 50。设置 `WEB_SEARCH_ENABLED=false` 可关闭搜索，直接访问网址的 `web_fetch` 仍可用。旧的 `WEB_SEARCH_MCP_URL` 和 `WEB_SEARCH_TOOL` 已不再读取。

生成、修改 Office、PDF 和图片需要[离线 Python 沙箱](docs/sandbox-agent-cli.md)。先[部署独立 Worker](docs/workspace-sandbox.md)，再给后端进程设置 `MOSAIC_PYTHON_SANDBOX=1` 并重启。默认关闭。脚本执行和新文件发布分别确认。普通文本读写、已有 Office 文件的文字读取和预览可独立使用。

Word 和演示文稿的版式预览使用同一 Docker 镜像中的 LibreOffice 和字体。固定预览脚本独立于模型执行开关，沙箱不可用时提供原件下载。systemd 服务使用 gVisor，Docker 全局默认运行时保持不变。前端按需加载 PDF.js，Word 和 PDF 连续滚动，演示文稿逐页查看。可选取已有文本层的文字，扫描页不会自动 OCR。部署时请完整发布 `frontend/dist`（含 `pdfjs/`），并为 `.mjs` 返回 JavaScript MIME 类型，见 [Nginx 示例](frontend/nginx.conf)。

`AGENT_MODEL_CALL_LIMIT` 调整单次运行主模型调用上限（至少 2 次，含最后一次无工具回答）。摘要和完成检查会另用模型。调高上限可能增加费用。每次请求仅向标准输出发送汇总指标，包括模型调用次数、实际执行的工具次数、输入与输出 Token、缓存命中量和阶段耗时。

知识库和语义记忆使用 `SILICONFLOW_API_KEY`。入库文本、查询、精排候选和启用语义记忆后的记忆文本会发送至硅基流动。默认使用 `BAAI/bge-m3`（1024 维）和 `BAAI/bge-reranker-v2-m3`。基础对话无需该密钥。

Milvus 2.6.28 根据 `text` 自动生成 BM25 稀疏向量。旧 BGE 稀疏索引无法原地复用，请保留旧集合，在新知识库重新导入原文件，验证后再切换。升级容器本身不会转换已有集合。

### 摄入并发与硅基流动额度

每个任务按文件并行解析，切分完成后并行索引，最后统一刷新一次 Milvus。解析和索引分别受 `KNOWLEDGE_CONCURRENCY` 限制，默认每个任务同时处理 3 个文件。单份文档每批最多嵌入 32 个分块，按顺序提交。单次上传仍受 50 个文件和 500 MB 总量限制。

硅基流动嵌入和精排使用 PostgreSQL 的 `knowledge.siliconflow_quota` 表协调摄入、检索、记忆和评测。新环境和由 SQLite 限流升级的旧环境都需执行一次 [sql/init.sql](sql/init.sql)。首次切换时先停旧进程，待上一分钟用量过期后再启用新进程。限流表只存组名、过期时间、请求数和估计 token 数，不存密钥和正文。数据库不可用时请求会失败，避免各进程独立放行。

| backend/.env 变量 | 含义 |
|---|---|
| `SILICONFLOW_RPM` | 普通与 Pro 共享的每分钟请求数 |
| `SILICONFLOW_TPM` | 普通模型每分钟 token 上限 |
| `SILICONFLOW_TPM_PRO` | Pro 模型每分钟 token 上限 |
| `SILICONFLOW_SEARCH_RESERVE_PERCENT` | 默认 10。入库时共享窗口的请求数和对应档位的 token 用量均不得超过上限的 90%。其他调用可用到完整上限。设为 0 关闭预留 |
| `SILICONFLOW_QUOTA_GROUP` | 默认 default。同一账号的所有进程使用同一组、同一 PostgreSQL 数据库和同一套额度，独立账号使用不同组名 |
| `SILICONFLOW_PRO_FALLBACK` | 默认 false。开启后，普通模型重试或额度等待耗尽时可自动切换到可能付费的 Pro 模型。显式配置的 `Pro/...` 始终直接使用 Pro 额度 |

额度升级后只需修改前三项中对应的值并重启所有相关服务和脚本。容器注入的环境变量优先于文件，需要同步更新并重建相应容器。预留量自动按比例变化。单次嵌入的批大小和模型输入长度仍独立受限。

滑动窗口为 60 秒，按数据库时间每秒汇总，向上取整可多等待不到一秒。每次重试重新预留额度。优先用本地 BGE-M3 分词器预估 token，缺少分词器时按 UTF-8 字节保守估算。等待额度时释放事务锁和连接，异步等待可取消。每个进程按需额外使用至多一个 PostgreSQL 连接。

网络错误、408、429、5xx 和嵌入接口偶发的 400 每档最多尝试 4 次。优先遵守秒数形式的 `Retry-After`，429 缺少秒数时等待 60 秒。嵌入 400 持续失败不会切换 Pro。单批重试不会重发已成功的批次。服务重启后需要在任务列表重试中断任务，仍会重新生成向量。Milvus 按文档先删后插，写入中断时可能需要重新入库。

### 后端镜像（可选）

Compose 默认只启动中间件，加 `--profile backend` 可启动后端并挂载会话和知识库目录。已有文件先按[会话存储与迁移](docs/agent-session-storage.md)切换。本地开发可直接用 `uv run python -m app.main`。

### 主要接口

| 方法 | 路径 | 说明 |
|---|---|---|
| POST | `/auth/register` `/auth/login` `/auth/logout` | 服务端 session 认证（HttpOnly cookie + CSRF） |
| POST | `/assistant/chat` | 统一对话入口，SSE 事件流（tool/thought/token/ask_confirm/ask_clarify/done）；`kb_id` 为空即简单对话 |
| GET | `/assistant/sessions` `/assistant/history` | 当前用户的会话摘要和历史消息 |
| GET | `/assistant/sessions/{id}/tool-results/{key}` | 按字符分页读取工具全文 |
| DELETE | `/assistant/sessions/{id}` | 删除会话与关联文件 |
| GET | `/assistant/files` `/assistant/file` | 会话产物文件列表与文本读取（路径沙箱校验） |
| GET | `/assistant/file/preview` `/assistant/file/preview.pdf` `/assistant/file/raw` | 产物预览描述、Office→PDF 缓存流、原始文件流（Range/下载） |
| POST/GET/DELETE | `/assistant/attachments` | 会话附件上传、按需解析、列表与删除 |
| GET/POST/PATCH/DELETE | `/knowledge-bases...` | 知识库 CRUD 与已入库文档列表 |
| POST | `/knowledge-bases/{kb_id}/documents` | 上传文档并创建摄入任务（202 + task_id） |
| DELETE | `/knowledge-bases/{kb_id}/documents/{doc_id}` | 删除单份资料（Milvus 向量、PG 明细与 MinIO 资产） |
| GET/POST | `/knowledge-bases/{kb_id}/tasks...` | 摄入任务状态、取消、重试与清空 |
| GET | `/kb-images/...` `/kb-tables/...` | 受属主保护的图片与表格资产 |

## 目录结构

```
backend/
├── app/              # FastAPI + LangGraph 后端
│   ├── main.py       # 进程唯一入口与 FastAPI 装配（cd backend && uv run python -m app.main）
│   ├── web/          # Web 分层 + 按域分包：auth / assistant / ingest（api、services、repo、models、exceptions、schemas）
│   └── engine/       # 业务运行时
│       ├── assistant/    # 问答助手：图、中间件、工具、提示词与知识库检索（search/）
│       ├── ingestion/    # 文档摄入流水线：解析、切分、校验、入库
│       ├── infra/        # Milvus / PostgreSQL / MinIO / LLM
│       │   └── rag/      # 嵌入、精排、限流、分词与长期记忆向量适配
│       ├── core/         # 横切基础件：日志、提示词加载、安全边界、消息标记
│       └── trace/        # 请求级观测
├── tools/            # 开发期探针（chat_probe 等，不参与服务进程）
├── tests/            # pytest 单测（engine/ 镜像运行时包，web/ 镜像 Web 层）
├── textbooks/        # 历史 PDF 与解析产物（不入库）
├── assistant/        # 助手产物（不入库）
└── uploads/          # 默认上传目录（不入库）
frontend/             # Vue 3 + TypeScript 前端（Vite）
docker/               # Milvus 全家桶 + PostgreSQL + MinIO 编排
docs/                 # Agent 审计计划、沙箱验证、知识库摄入与检索实验
```

## 测试与代码检查

```bash
cd backend
uv run pytest            # 单元测试（默认 -m "not integration"，不依赖真实外部服务）
uv run pytest -m integration   # 端到端测试，需 .env 中的真实凭据
uv run ruff check .

cd ../frontend
npm run build            # vue-tsc 类型检查 + Vite 构建
```

push / PR 到 `main` 后由 GitHub Actions 自动执行后端 ruff + pytest 与前端构建（`.github/workflows/ci.yml`）；CI 自带 PostgreSQL 容器，单元测试不依赖本地中间件。依赖由 `backend/uv.lock` 锁定，**修改依赖后需在 `backend/` 下 `uv lock` 并把锁文件一并提交**，否则 CI 的 `uv sync --locked` 会直接失败。
