# CLAUDE.md

This file provides guidance to Claude Code (claude.ai/code) when working with code in this repository.

## 语言与写作约定

- 注释、docstring、测试说明、日志、提交信息**一律中文**。docstring 讲「为什么这样设计/踩过什么坑」，不复述代码在做什么。
- **可读性优先于 DRY**：不为一行逻辑再包一层私有函数（如 `_utcnow()` 只是 `datetime.now(UTC)`），直接内联；重复一两次可以接受。例外：跨层契约、FastAPI 依赖、安全/协议不变量（如 `format_sse`、`hash_password`）保留命名函数。
- 提交信息格式：标题 `主题：要点、要点`（可带实测数据与日期），正文分点写理由与证据。参考 `git log` 既有风格。
- 用户面向的内容（README、设计文档）也是中文。

## 常用命令

```bash
# 仓库根目录：中间件（milvus/etcd/minio/postgresql；redis 预留，加 --profile redis 才启动）
# PostgreSQL 用 pgvector/pgvector:pg17：记忆 M2 的 Store 语义索引依赖 CREATE EXTENSION vector；
# 旧 postgres:17-alpine 会在启动时降级为无索引记忆，但不影响聊天。
docker compose -f docker/docker-compose.yml up -d

# 实际部署：compose/.env/data 在仓库外（默认 /home/ypw/docker/mosaic，
# 该目录 .env 的 DATA_ROOT 指向仓库外的 data/）
docker compose --env-file /home/ypw/docker/mosaic/.env \
  -f /home/ypw/docker/mosaic/docker-compose.yml up -d

# backend/：后端安装、启动、测试（下文 app/... 均指 backend/app/...）
cd backend
uv sync                                        # 安装依赖（Python 3.13）
cp .env.example .env                           # 填入密钥；模型供应商见下
# 首次启动前初始化认证表（已有库可跳过；幂等）
docker exec -i postgres-db psql -U postgres -d mosaic < ../sql/init.sql
uv run python -m app.main                      # 启服务（启动时预热 BGE-M3 / Reranker）

uv run pytest                                  # 单测（默认 -m "not integration"）
uv run pytest tests/engine/trace/test_metrics.py::test_xxx    # 单条
uv run pytest -m integration                   # 端到端（需真实 MinerU/Milvus/凭据，共 10 条，缺前置条件自动 skip）
uv run ruff check .                            # line-length 150，select E/F/W/I/UP/B

# frontend/：前端开发与构建
cd ../frontend
npm ci
npm run dev                                    # http://localhost:5173
npm run build                                  # vue-tsc 类型检查 + Vite 构建
```

- **依赖变更必须 `uv lock` 并提交 `uv.lock`**，CI 用 `uv sync --locked` 会直接失败。CI 的 ruff/uv 版本钉死（`ruff==0.16.3` / `uv==0.11.16`，见 `.github/workflows/ci.yml`），本地版本更旧时 CI 仍可能报错。
- CI 的 pytest job 起 `postgres:17-alpine` 并塞 `ALIBABA_API_KEY=dummy`：`tests/engine` 直接调用 `build_graph` 需要 dummy key；服务图的 `AsyncPostgresSaver` 改为在 FastAPI lifespan 内初始化，import 阶段不再连库。
- 评测/探针（评测在 `backend/eval/`，临时探针在 `backend/scripts/`，在 `backend/` 下全部 `python -m` 运行）：
  - **ragas 四指标（现行，见 `backend/eval/rag/README.md`）**：`eval.rag.rag <配置>`（生成样本：检索 → 单轮生成）、`eval.rag.evals <配置>`（评测：Context Precision / Recall + Faithfulness / Answer Relevancy）。配置为 `hyb_50`（非深度）/ `rerank`（深度）。题集里的 `collection` 直接决定检索目标，不再按教材名查注册表。
  - 旧自研消融 `eval/retrieval/`（`run_ablation` / `run_rewrite_ablation` / `dump_chunks`）已删除；`run_multi_user_eval` / `run_agent_eval` 更早已随旧 `textbook_name` 对话接口下线。
  - 日志探针：`scripts.chat_probe`（按 `probe_questions.json` 跑多会话，读 `logs/<日期>/metrics.log` 汇总命中率曲线与压缩事件；想看压缩得用小窗口起服务，见其 docstring）。
  - 记忆回填：`scripts.memory_backfill --dry-run`（把旧记录归一成当前 schema 并重放生成向量；需 pgvector）。

## 架构总览

两条 LangGraph 流水线 + 一套存储（Milvus / PostgreSQL / MinIO / 本地盘），架构图与检索链路见 README。需要读多处代码才能拼出来的部分：

- **问答助手**（`backend/app/engine/assistant/`：`graph.py` / `middleware/` / `tools/` / `templates/` / `exporters/` / `prompts/` / `search/` / `state.py` / `events.py`）：`create_agent` 单层 ReAct，动态提示词与上下文治理全部走 middleware（`graph.py` 的列表就是装配全景图：会话压缩 → 状态归档/真删 → 本轮指令 → 历史回收 → 计划重述 → 静态壳 → 轮内清理 → 重复调用/大结果外溢 → 步数/工具限流/重试/HITL（scratch 自动、交付物确认）/成本预算护栏）。线程归档在 `backend/data/thread_archives/`（运行数据、不入库），`/history` 与会话列表合并归档与当前 state。意图识别已下线，行为选择交给模型在 ReAct 循环里按工具说明自行编排；`assistant` 只依赖共享底座，不被底座反向依赖。知识库范围由 Web 每轮注入 `kb_catalog`（含 collection 名，但不进模型可见参数），请求 `kb_id` 只更新默认库；agent 可 `knowledge_list` 发现、`knowledge_search` 指定 `kb_id` 或 `"all"` 跨库，工具只认逻辑 kb_id。`search/` 是知识库检索实现（混合召回 / HyDE / RRF / 精排 / Milvus 访问），只认 `collection_name`。
- **教材摄入**（`backend/app/engine/ingestion/`）：`prepare → Send(格式) → 并行 parser（md/txt/pdf/docx/pptx/xlsx/html/unknown）→ finalize → chunk → enrich → index`。IR 落盘、state 只传路径；`enrich` 当前是校验/统计透传；索引只认 `kb_id` 决定的 collection，不写业务表。没有 TOC/页码偏移人工中断。聊天附件复用同一套 parser（`parse_attachment_file`，只解析不索引）。
- **观测**（`backend/app/engine/trace/`）：横切两条流水线，回调自动采集每次 LLM 调用与工具执行。
- **基础设施**（`backend/app/engine/infra/`）：只放连接与客户端生命周期（Milvus/MinIO 客户端、checkpoint 的 psycopg 池、LLM 供应商门面）；知识库 collection schema、图片/表格资产、MinerU 适配分别在 `ingestion/utils/`，业务表 SQLAlchemy 引擎在 `web/db/postgres.py`。单例通过 `get_client()` 公共访问器使用，`_client` 是实现细节。
- **检索子包**（`backend/app/engine/assistant/search/`）：助手内置的知识库检索能力，`tools/search.py` 与 `tools/chapters.py` 直接调用；`eval/rag` 也复用它（分层测试只放行 `app.engine.assistant.search`，助手的图与工具仍不得被 eval 依赖）。检索侧不维护教材名注册表，只按 `collection_name` 访问。
- **开发探针**（`backend/scripts/`）：`chat_probe`、`parse_graph_dump`、`kb_reconcile` 等临时脚本不进入服务进程导入路径，也不入库。
- **Web**（`backend/app/web/`）：按层 + 按业务域组织——`api/`、`services/`、`repo/`、`models/`、`exceptions/` 下统一 `{auth,assistant,ingest}/`；`schemas/requests|responses/{auth,assistant,ingest}/` 是第三层；`core/`（安全原语 / FastAPI 依赖 / 生命周期）、`db/`、`utils/` 为共享设施。新增业务实体在对应域包落位：`models/` 共享同一个 `Base`、`repo/` 只做查询/写入、`services/` 管事务与业务规则。应用实例、lifespan 与 uvicorn 启动同在 `app/main.py`（进程唯一入口，`cd backend && uv run python -m app.main`，不要直接执行文件）；`web/api/router.py` 只汇总 auth / assistant / ingest 三个域路由。
- **Web 与助手边界**：进程组合根是 `app/main.py`，`web` 是 Web 组合层（api → services → repo / `app.engine`）；`app/engine/assistant/events.py` 只产出领域事件，`web/utils/sse.py` 只拼 SSE 帧；`web/api` 不得直接 import 任何 `app.engine` 模块（`tests/test_layering.py` 路径级钉住）。
- **技能与记忆**：技能是 `assistant/skills/<name>/SKILL.md`，索引静态拼进 system prompt，正文由 `load_skill` 按需读取（一次一个）。记忆走 `create_agent(store=...)` 的 `AsyncPostgresStore`（`memory_store` schema）：`(user_id, "memories")` 存长期记忆（fact/preference/goal/project/procedure，状态 active/archived）；智能体运行时记忆包在 `engine/assistant/memory/`（`schema.py` 记录契约与校验、`store.py` Store 读写与向量降级、`runtime.py` 轮首上下文加载/工具写入/按需召回），`save_memory`/`recall_memory` 直接经 `ToolRuntime.store` 读写；Web 面板业务在 `web/services/assistant/memory.py`（列表筛选、手动新增、编辑、软删除；轮首上下文委托运行时加载），Web 轮首按 query 选出 ≤2k 字符注入 `user_profile`，面板 API 复用同一 Store；engine 不直连业务表。语义索引（BGE-M3 + pgvector）由 `engine/infra/store_embeddings.py` 适配，不可用时自动降级关键词/最近条目；临时会话在 state 里锁 `memory_enabled=False`，工具不读不写。
- **知识库元数据与摄入任务**（Web 领域）：`knowledge` schema 有 `knowledge_bases`（含 `document_count`）、`documents`（已入库文档名/分块数，仅展示用）与 `ingestion_tasks`（任务状态/阶段/计数/错误）。模型/仓储/服务在 `web/models|repo|services` 的 `ingest/` 域包；上传、后台执行、任务轮询、取消/重试、清空 KB 在 `web/services/ingest/tasks.py`，任务结束后按 Milvus 的 doc_id 集合同步 `knowledge.documents` 并回写 `document_count`；`GET /knowledge-bases/{kb_id}/documents` 供详情页展示。`/knowledge-bases` 与摄入接口按 `auth.users.id` 隔离，Milvus 只存 chunk 向量。
- **摄入后台执行**：上传落盘到 `backend/uploads/{owner_id}/{kb_id}/{task_id}/`，`asyncio.create_task` 在进程内跑 `build_ingestion_graph`（`astream(stream_mode="values")` 推进阶段）；同一 KB 只允许一个 queued/running 任务；重启时残留任务标 failed，可重试。成功任务自动删临时目录；失败/部分成功/取消保留供重试。
- **限流与请求体**：slowapi 全局限流器在 `web/core/rate_limit.py`（key 优先 session ID 哈希、回退 IP；登录 10/min、上传 5/min、写接口 60/min），429 统一 `{detail, code}`；`memory://` 只对单进程有效，多 worker 要设 `RATE_LIMIT_STORAGE_URI=redis://...`。`web/core/limits.py` 预检 `Content-Length`，chunked 请求由网关兜底。
- **认证**：所有客户端走 PG `auth.sessions` 服务端会话（cookie 只放不透明 session ID，库内存 SHA-256；空闲 + 绝对过期，登出/封禁立即生效）。模型在 `web/models/auth/`、数据访问在 `web/repo/auth/`、业务在 `web/services/auth/`、安全原语在 `web/core/security.py`，请求 schema 在 `web/schemas/requests/auth/`、响应 schema 在 `web/schemas/responses/auth/`，异常在 `web/exceptions/auth/` 并由全局 handler 统一映射。所有业务路由统一用 `get_current_user_id`（int）；对话 `thread_id` 仍拼成 `str(user.id):session_id`。业务表走 `app/web/db/postgres.py` 的 SQLAlchemy AsyncEngine，checkpoint 仍走 `psycopg_pool`。前端 `frontend/src/stores/auth.ts` 只保留用户与 CSRF 令牌内存态；session ID 由后端写 HttpOnly cookie，CSRF 令牌从登录/`/auth/session` 响应体取、写请求回传 `X-CSRF-Token`。`api/http.ts` 只负责注入 CSRF 与 401 跳登录。

## 关键不变量（违反会静默变贵/变错，不报错）

### 1. 前缀缓存纪律（整个仓库最贵的隐性约束）

提示词与消息的排布都是为「从第一条 token 起完全相同」的缓存命中服务的，改动前先想缓存：

- `dynamic_prompt` 的 system prompt **只装全局静态壳**；知识库名 / 任务目标一律由 `record_turn_instruction`（`assistant/middleware/prompt.py`）作为**尾部 SystemMessage 每轮追加一次**（`lc_source="turn_instruction"` 标记，同内容不重复追加）。别把这些塞回 system prompt，也别每次模型调用重贴。
- **会话压缩分两步：先摘要，再归档后真删**（`middleware/compaction.py` + `middleware/thread_archive.py`，自研件，不用官方 `SummarizationMiddleware`）：超「窗口 × 50%」（窗口默认 50w → 触发线 25w）时 `before_agent` 生成回顾追加进消息流 + 推进水位线 `compacted_upto`；紧随其后的 `StateArchiveMiddleware` 把水位线之前的消息写 `backend/data/thread_archives/`，再 `RemoveMessage` 真删。归档失败就返回 None、保留 state——宁可全量，也不能删了历史却回显不出来。`awrap_model_call` 仍按水位线裁请求视图（兼容旧线程）；轮内 `ContextEditingMiddleware` 只清理旧工具结果、不改 state。三条纪律：①压缩必须排在 `record_turn_instruction` **之前**（否则本轮指令会被折进回顾）；②摘要调用失败/产出为空就返回 None、state 一条不动（官方件会把报错写成回顾再删历史）；③触发读数取 provider 上报的 `usage_metadata.total_tokens`，字符估算（1.3 字符/token + 8k 固定开销）只作兜底且生效时告警——中文内容下 chars/4 会低估约 3 倍。
- 压缩注入的整篇回顾（`lc_source="summarization"`）**不是用户消息**：回显与会话计数一律用 `message_sources.is_summary_message` 排除（标记词表见 `app/engine/core/message_sources.py`，别再抄字面量）。
- 预算降级的收尾说明是**转瞬即逝**的（不进 checkpoint、不动静态壳）。
- `safety.wrap_untrusted` 的边界随机串每次包裹新生成并**冻结进文本**；往轮检索原文回收（`assistant/middleware/tool_history.py`）是**一次性、永不回改**的。大工具结果由 `ToolResultOffloadMiddleware` 外溢到任务目录 `tool_results/`，state 只留预览 + `artifact.full_path`；回显优先读 `full_path`，模型侧预览仍重新包边界。
- 判断缓存是否被打断看 `logs/<日期>/metrics.log` 里每次调用的 `cached` 与 `input_digest`（相邻调用 digest 相同即前缀未变）。

### 2. 观测单一来源：`app/engine/trace`

- 调用方一律 `from app.engine.trace import ...`，**不要**引 `app.engine.core` 门面（会构成循环导入）。包内依赖方向见 `app/engine/trace/metrics.py` 顶层 docstring。
- 每次 LLM 调用与工具执行自动进 `metrics.steps` 时间线（`LLMStep`/`ToolStep`，`tool_call_id`/`parent_id` 互相关联），覆盖 create_agent 内部、工具内部的调用，以及 `tool.ainvoke` 直调——**不要**在工具里手写新的请求级字段。
- 工具自定义指标走 `mark_tool(**fields)`（落在当前工具步的 `meta`）；阶段耗时走 `mark_stage`：工具内触发的进该步 `meta.phases`，工具外的进请求级 `stage_ms`。
- 回调 `run_inline=True`（ContextVar 要传进工具体）：回调里**只做 sha1/切片这类轻活，不能塞 I/O**。
- 请求级 `retrieved_chunk_ids` 由工具步 `meta.chunk_ids` 派生，别另存一份。
- 落盘 `logs/<日期>/metrics.log`（缩进 JSON + 空行分隔，探针按此格式解析）。`TRACE_PAYLOAD=digest|preview|full` 控制正文保真度，chars/sha1 恒定全量计算。

### 3. 工具失败处理分层（`app/engine/assistant/tools/`）

- **模型能自愈的**（文件不存在、没先读过、old_string 不匹配）→ 返回一句括号指引，不抛异常（不白耗一次重试）。
- **真故障**（路径越界、检索链路挂）→ 抛异常，交给图上的官方 `ToolRetryMiddleware` 兜成说明文本。
- 限流/重试等护栏只装在图侧（`assistant/graph.py`），工具文件里不写；**工具清单唯一来源**是 `assistant/tools/__init__.py` 的 `ASSISTANT_TOOLS`。

### 4. 配置与 LLM 供应商

- `app/engine/config/settings.py` 是唯一配置源：pydantic-settings，环境变量名写在 `validation_alias`；各域对象经 `app.engine.config` 扁平导出（`llm_config` / `budget_config` / `trace_config`…），新增变量要同步补 `.env.example`。settings 在 import 时实例化一次，**运行时改值只能 monkeypatch 域对象属性**（测试即此法）。
- `app/engine/infra/llm/llm.py` 是供应商门面：`get_llm_client(provider=...)`、`bind_structured_output(...)`（后者当前仅测试使用，为后续结构化输出预留）。供应商差异（思考开关写法、结构化输出方式）各自关在 `llm_<供应商>.py`，契约是 `NAME / API_KEY_ENV / STRUCTURED_OUTPUT_METHOD / client_kwargs`。
- 助手主体 `enable_thinking=False`；摄入的 `enrich` 当前是确定性校验/统计透传，未接入视觉模型。

### 5. 线程、checkpoint 与 HITL

- 身份以 `auth.users` 为准：只认 session cookie，没有凭证一律 401；对话 `thread_id = user.id:session_id`。不存在匿名或可伪造请求头回退。
- 对话图用独立 `assistant` schema（表由 `AsyncPostgresSaver.setup()` 在 lifespan 里创建，连接通过 `search_path` 隔离）；摄入图不挂 checkpointer（产物在 work_dir），启动时不再为它创建连接池/schema，KB 的 `document_count` 由 Web 上传流程维护。
- 业务表（`auth` / `knowledge`）走 `app/web/db/postgres.py` 的 SQLAlchemy AsyncEngine；表结构由仓库根目录 `sql/init.sql` 管理，应用启动只调用 `init_engine()`，不再在 lifespan 里建表。与 checkpoint 的 `psycopg_pool` 分开（`AsyncPostgresSaver` 只接受 psycopg 池）。
- `AsyncPostgresSaver` 构造时要求当前线程有运行中的事件循环，所以图和 checkpointer 都在 `app/main.py` 的 lifespan 里 `init_graph`，不能在 import 阶段建。
- HITL 写盘确认按 `scratch/` / 交付物分级（`middleware/human_review.py`）：只给官方 `HumanInTheLoopMiddleware` 提供 per-tool `when` / `description`，不另写中断协议。`scratch/` 中间稿自动放行；其余写文件、`template_fill`、`artifact_export` 一律确认，说明里带路径、增量与预览。一轮内所有待确认调用打包进**同一个** interrupt，resume 的 decisions 数必须等于挂起调用数（`app/web/services/assistant/chat.py` 的 `_hanging_write_count` 数 `action_requests`）；数错会抛 "Number of human decisions … does not match" 并卡死线程。
- 引用卡片：`knowledge_search` 的 artifact 带 `citations`（短 id `ch_`+sha1 前 8 位、完整 chunk_id、kb/位置/页码/摘要），模型在回答句末标 `[ch_xxxxxxxx]`；`done` 从 checkpoint 的**本轮**消息回溯收集（HITL 续跑不重放确认前的工具消息），`/history` 同样从 artifact 回显。别在流里临时累加、也别另建引用登记表。
- SSE 事件协议（前端契约）：`tool`/`thought`/`token`/`ask_confirm`/`ask_clarify`/`done`/`error`；摄入走任务轮询，没有 SSE。

### 6. 提示词（`app/engine/assistant/prompts/` 与 `app/engine/assistant/search/prompts/`）

- 提示词是 `.prompt` 文件，经 `load_prompt(name, prompts_dir=...)` 读取，**带 lru_cache**——开发期不会热更新，改完要重启进程。`prompts_dir` 必须显式给出，没有全局默认目录。
- 助手主体提示词在 `app/engine/assistant/prompts/`（`system` 静态壳 / `turn` 本轮指令 / `summary` 会话回顾 / `budget_exhausted`），统一经 `load_assistant_prompt(name)` 读取；HyDE 提示词随检索能力放在 `assistant/search/prompts/`。`app/engine/prompts/` 已删除。
- 意图行为块已下线：单一静态壳覆盖问答、归纳、计划、出题与资料生成，具体走哪条路由由模型在 ReAct 循环里按工具说明自行决定。

### 7. 外部内容边界与 artifact 分工（`app/engine/core/safety.py`）

- 教材/网页/文件正文给模型前一律 `wrap_untrusted` 包边界；**artifact、落盘、前端回显、/assistant/history 一律用干净原文**（实时 SSE 与回显都走「优先 artifact、无 artifact 剥标记」）。
- 输出侧 `detect_prompt_leak` 只留痕告警（`output_leak_suspected`），不拦截。

### 8. 知识库摄入的幂等与重灌

- 同一 KB 同时只允许一个 queued/running 摄入任务；任务结束按 Milvus 的 `doc_id` 集合同步 `knowledge.documents` 与 `document_count`。
- 重灌同一文档按 `doc_id` **先删后插**（`nodes/index.py`），不维护教材注册表；失败/部分成功任务保留上传目录供重试，成功后清理临时目录。
- chunk 主键是内容 hash（`nodes/chunk.py` 的 `ch_<sha1(doc_id+index+strategy+max_tokens+heading_path+block_type+text)[:16]>`），改正文即新 ID，评测 gold 集因此能跨重灌保持稳定。
- 图片：二进制进 MinIO（`kb/{kb_id}/{doc_id}/images/`），正文内以 `【图: 简介】` 占位；`metadata_json.images` 带 `url=/kb-images/...`（旧数据可从 `object_key` 反推），检索侧 `search.py` 的 `_FIGURE_MARK_PATTERN` 负责回绑为 Markdown 图片。
- 表格完整内容进 MinIO（`kb/{kb_id}/{doc_id}/tables/`），Milvus 只存 `table_id/object_key` 引用；`/kb-tables` 读取入口当前为预留（仅测试覆盖）。
- 上传目录布局：`uploads/{owner_id}/{kb_id}/{task_id}/{files,work}`；MinerU 切分产物在任务的 work 目录下。

### 9. 文件工具沙箱

`MATERIAL_ROOT = <backend>/assistant`（定义在 `app/engine/core/paths.py`，web 与 engine 共用），目标路径固定为 `assistant/u{user_id}/{task_id}/`；拒绝对路径、`..`、symlink 逃逸；`edit_file` 要求本进程先 `read_file` 过（`_known_files`）。改落盘根只改 `app/engine/core/paths.py` 的常量。

### 10. 业务数据归属 Web

- 面向用户的业务元数据（auth、knowledge、摄入任务等）只在 `app/web/models|repo|services` 里定义与读写；`engine` 只产出解析/索引结果与产物，不 import web、不直连业务表。
- 摄入需要更新 KB 计数、任务状态时，由 Web 侧的上传/任务编排在调用 engine 前后完成；engine 不提供写业务表的接口。上传文件的暂存目录与任务状态都属于 Web 领域，不要塞进 ingestion 节点。

## 测试约定（`tests/`）

- 目录镜像 `app/`，每级都有 `__init__.py`（测试间用 `tests.*` 包路径互相导入）。文件名 `test_<被测模块>.py`；模块 docstring 写清「桩了什么、钉的是什么」。
- **不用 `unittest.mock`**。主流写法：`monkeypatch` 打在**被测模块**的引用上（如 `search.search_by_query`，不是源模块）；手写 `_Fake*` 记录器；抓图装配用 `monkeypatch.setattr(graph_mod, "create_agent", lambda **kw: captured.update(kw) or "stub")`。
- 官方假件：`GenericFakeChatModel`（可造 usage/reasoning）、`InMemorySaver`、`httpx.MockTransport` 假 SSE；文件与日志类用 `tmp_path` + patch 常量（`LOGS_DIR` / `MATERIAL_ROOT`）。
- 带 lru_cache 的工厂（`get_llm_client`）要在用例前后 `cache_clear()`。
- 断言写「机制」而非精确耗时（用比较/比例），失败信息用中文说明断的是什么。
- 需要真实外部环境的一律 `@pytest.mark.integration` 并在缺前置条件时 `pytest.skip`；`tests/web`、`tests/engine` **必须**能无外部服务跑过（`tests/eval` 已随旧评测删除；`backend/scripts/` 是临时探针，不为它保留测试）。

## 文档现状（部分陈旧，别照抄）

- `docs/image-caption-design.md`：承诺的「缺 `full_captioned.md` 时回退 `full.md`」**未实现**（缺富化副本的章节直接跳过）。
- `docs/image-chunk-offset-mismatch.md`：图片偏移部分**已修**（Plan A），「非首个子块的代码块丢失」仍是未修项。
- 旧检索消融 `eval/retrieval/` 已整体删除（README 里曾提的「显著性检验」与 `run_rewrite_ablation` 都随之消失）。现行评测是 `eval/rag/`，配对 bootstrap 检验见其 README 的实测结论。
- `docs/java-gateway-design.md` 是**设计中**（未实现）的方案；其中 JWT 只属于未来网关内部令牌，当前 Python 只有浏览器 session。
- `docs/general-knowledge-base-design.md` 是通用知识库设计稿；PG 用户/服务端 session、KB 元数据（`knowledge` schema + `/knowledge-bases`）与助手单库检索（`kb_id → collection`）**已落地**，IR / 策略路由 / 父子块部分未实现。
- `docs/ragas-retrieval-eval-design.md` 是评测重构的**设计过程稿**（含 ragas 0.4.3 的踩坑记录：`langchain-community` 必须钉 `<0.4`、collections 指标不能用 `aevaluate`、供应商吞吐顶棚等）；落地后的操作口径以 `eval/rag/README.md` 为准。
- `docs/eval-dataset-schema.md` 是评测集格式规范（已落地，`eval/rag/datasets/`）。

## 仓库边界

单仓形态：`backend/`（FastAPI + LangGraph 后端）与 `frontend/`（Vue3 + TypeScript + Pinia，Vite 构建，走浏览器 session cookie + `/assistant/chat` SSE）**均入库**；`docker/`、`docs/`、`.github/` 服务于整个仓库。

以下本地运行数据**不入库**（见 `.gitignore`），改它们不会进 commit：`backend/data/`（评测集与结果）、`backend/textbooks/`、`backend/assistant/`（助手产物）、`backend/uploads/`（知识库上传暂存与摄入产物）、`backend/logs/`、`backend/scripts/`（一次性评测集构建工具）、`docker/data/`（容器数据；实际部署在仓库外 `/home/ypw/docker/mosaic/data/`）。

`backend/mcp/milvus.py` 是给开发期用的只读 Milvus MCP 服务器（查集合元数据与数据），不参与运行时。

可选容器化：`backend/Dockerfile`（CPU 镜像，模型目录运行时挂载）+ `docker/` compose 的 `app` profile；默认 `docker compose up -d` 仍只起中间件。
