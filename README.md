# Mosaic · Personal Knowledge Workbench

面向个人知识工作的工作台：把文档、资料与对话整理成**可检索、可计划、可产出、会记住你**的工作空间，覆盖文档摄入、混合检索、多轮助手、文件产物、长期记忆与离线评测。

![CI](https://github.com/yunpingwu/mosaic/actions/workflows/ci.yml/badge.svg) ![python](https://img.shields.io/badge/Python-3.13-blue) ![framework](https://img.shields.io/badge/Assistant-LangGraph%20%2B%20FastAPI-green)

## 核心指标

| 指标 | 结果 | 说明 |
|---|---|---|
| Recall@5（300 题检索评测集，历史） | 79.6% → **84.8%** | 旧快路径（混合召回）→ 旧深度路径（HyDE + RRF + Rerank）；现行链路为混合召回 20 条 + 精排 5 条，待重评 |
| 多轮会话评测 | **50 会话 × 200 轮全部通过** | 无会话串扰；检索触发率 88% → 99%，追问轮 hit@5 0.662 → 0.887 |
| 跨轮缓存命中率 | 49% → **92%** | 13 轮会话逐次调用实测：静态壳 + 尾部本轮指令 + 往轮原文回收让断裂点只随轮首前移（数据口径见 `logs/<日期>/metrics.log` 的 `cached`/`input_digest`） |

以上数据来自历史评测。新题集待重建，当前摄入验证见[并发测试记录](docs/ingestion-load-check.md)。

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
- **混合召回**：硅基流动 BGE-M3 稠密向量 + Milvus BM25 中文全文检索（WeightedRanker 0.8/0.2），Milvus 单请求完成，单库召回 20 条候选；
- **精排**：BGE-Reranker-v2-m3 对 20 条候选纯精排取 top-5；跨库检索每库召回 10 条 → RRF 合并取前 20 条 → 精排取 5 条，精排失败时回退首阶段顺序；
- **上下文控制**（三层，逐层都只动「发给模型的视图」，不动 state 台账）：
  1. **静态壳 + 尾部本轮指令**：system prompt 只装全局静态内容，知识库名/任务目标每轮作为一条尾部 SystemMessage 追加一次——前缀缓存从第一条 token 起命中；
  2. **往轮原文回收**：轮首把上一轮用过的工具原文换成一句占位（判据是「体积过线 + `artifact` 里存着干净原文」，不认工具名单）；原文随 ToolMessage 的 artifact 落 checkpoint 但不进请求，`/assistant/history` 回显仍读得到原文；
  3. **会话压缩**：视图逼近模型窗口一半（`MODEL_CONTEXT_WINDOW` / `DEEPSEEK_CONTEXT_WINDOW` × 50%）时，在轮首把更早的历史收成一份中文回顾置顶，水位线之后的消息原样保留；被压掉的消息留在 state 里，回显与审计不受影响。摘要调用失败时保持完整历史（下轮再试），不会用一条报错顶掉对话。
  另有一道 per-session 成本护栏兜底（轮内不设体积闸门：成批取材料的大任务需要它）。

### 助手能力

- 单一通用提示词：静态壳描述依据、检索策略、工具用法与安全边界，本轮知识库名与任务目标作为尾部指令追加；不做前置意图分类，模型在 ReAct 循环里自行决定检索、章节定位、出题/计划/资料生成等路径；
- 工具：`search_textbook`（限定当前知识库检索）、`list_chapters`、`write_file`/`edit_file`/`append_file`（资料生成，Human-in-the-loop 写盘确认）、`clarify`（澄清反问）、联网搜索（MCP）；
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

# 3. 启动后端（启动时初始化 checkpoint 和长期记忆表）
# 必须在 backend 目录用 -m；直接 python app/main.py 会找不到 app 包
uv run python -m app.main   # http://localhost:8000, 交互式文档见 /docs

# 4. 前端：另开终端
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

`backend/Dockerfile` 仍可单独构建 CPU 镜像；`docker/docker-compose.yml` 已不再包含后端服务，本地开发直接用 `uv run python -m app.main`。

### 主要接口

| 方法 | 路径 | 说明 |
|---|---|---|
| POST | `/auth/register` `/auth/login` `/auth/logout` | 服务端 session 认证（HttpOnly cookie + CSRF） |
| POST | `/assistant/chat` | 统一对话入口，SSE 事件流（tool/thought/token/ask_confirm/ask_clarify/done）；`kb_id` 为空即简单对话 |
| GET | `/assistant/sessions` `/assistant/history`；DELETE `/assistant/sessions/{id}` | 当前用户的全部会话、历史消息与删除 |
| GET | `/assistant/files` `/assistant/file` | 会话产物文件列表与文本读取（路径沙箱校验） |
| GET | `/assistant/file/preview` `/assistant/file/preview.pdf` `/assistant/file/raw` | 产物预览描述、Office→PDF 缓存流、原始文件流（Range/下载） |
| POST/GET/DELETE | `/assistant/attachments` | 会话附件上传、解析状态轮询与删除 |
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
└── logs/             # 运行日志（不入库）
frontend/             # Vue 3 + TypeScript 前端（Vite）
docker/               # Milvus 全家桶 + PostgreSQL + MinIO 编排
docs/                 # 设计文档（图片 caption、chunk 对齐修复、网关设计）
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
