# 知识库评测集（`app/engine/eval`）

离线知识库评测的题集构建与检索侧 Ragas 评测。只供 CLI / 测试导入，**不要**被 `app/web`
或运行期 `app/engine` 模块引用。不生成用户答案。

[首轮 40、精排 20、单库 5 和跨库 10 的线上结果](results-2026-12-30-pool.md) · [594 题线上基线与问题定位](results-2026-12-27-expanded.md)

当前共 594 题，覆盖 20 个知识库、90 份文档。552 道单库题和 42 道跨库题共引用 752 次证据，其中 436 道单证据、158 道双证据。原评测结果留在 `data/eval/2026-12-27/`，仅适用于修订前题集。[下一批资料下载清单](sources.md)

## 新增 4 个知识库（2026-12-27）

按 [sources.md](sources.md) 清单新增 4 个知识库（`owner_id=1`）：当前共 20 个库、90 份文档、
46,836 chunk。旧 16 个库与 `2026-12-27.3` 题集未改动；新题集 revision `2026-12-27.4`，
共 110 题，均通过 schema 与 Milvus 证据哈希校验：

| 知识库名称 | 文档 | chunk | 数据集 | 题数 | 说明 |
|---|---|---:|---|---:|---|
| 规章制度-高校差旅管理 | 浙江师范大学 2021/2024 版 PDF | 34 | `policy_travel.json` | 20 | 题面均写明所问版本 |
| 企业年报-华为 | 2023/2024 中文完整年报 | 864 | `report_huawei.json` | 30 | 含跨年度对照题 |
| 技术文档-PostgreSQL | 16/17 A4 全本 PDF | 25,718 | `doc_postgresql.json` | 30 | 题面均写明 16/17 版本 |
| 学术论文-多跳检索 | HotpotQA / MuSiQue | 109 | `paper_multihop.json` | 30 | 英文出题，10 题跨两篇论文 |

整本 PostgreSQL 手册超过单集合 16,384 行的 query 窗口：`count_by_field` 与出题 `load_chunks`
改用 Strong consistency 的 `query_iterator`；超大表格块嵌入前按 BGE-M3 8192 token 截断。

新增题中原地修订 29 题，见各文件的 `review.changed_ids`。差旅制度 9 题拆分相似场景并纠正跨版证据，年报 5 题明确年份、单位与比较口径，论文 6 题细化评测条件和输出要求，PostgreSQL 9 题修正命令、权限和证据归属。例如 PG-020 询问 ALTER TABLE，PG-001、PG-021、PG-029 使用同一版本的两段直接证据。原始新题备份在 `data/eval/2026-12-27-expanded/original/`。

本轮共修改 26 道题面、20 道参考答案、21 道答案要点、5 道证据集合，计数存在重叠。对新增库按去除首尾空白后的正文哈希比对，有 18 道 PostgreSQL 题和 3 道差旅题的至少一段证据在另一个版本中原样出现。保留指定版本的严格 ID 指标，同时查看 `same_text_recall` 和 Ragas。命中相同正文不能证明版本选择正确。

## 原 484 题修订（2026-12-27.3）

| 项目 | 修订前 | 修订后 |
|---|---:|---:|
| 单证据 | 444 | 346 |
| 双证据（含跨库） | 40 | 138 |
| 跨库 | 5 | 42 |
| 并列意图 multi_intent | 19 | 0 |

- 212 道题面变更，120 道更新参考答案，117 道调整证据集合。这些数字有重叠。各文件的 `review.changed_ids` 列出变更项，`generated_by` 与 `generated_at` 保留最初出题信息。
- 138 道双证据题含 42 道跨库（18 种库组合）、16 道同库跨文档、69 道同文档不同标题路径、11 道同标题路径的不同文段。标题路径来自解析器，不能等同于教材章号。`multi_hop` 包含基于两份资料的对照题，不代表全部需要串行推理。
- 例如 DSK-013 用同款电脑的两段手册区分恢复默认设置与重置密码，NET-015 对比两系列设备恢复配置后的重启行为，CN-012 将地址租用期概念与路由器实际查询入口结合。
- 保留题号用于追踪，37 道改为跨库的题移至 `cross_kb.json`。评测范围以所在文件与 `kb_keys` 为准，不能靠题号前缀推断。重生成单库候选可能与这些题号冲突，请输出到独立目录。
- 按原检索协议保留 484 道有证据的正例，含可由原文纠正的错误前提。无答案拒答率不能从该集推断。题集使用已有材料与部分相同证据，适合回归，不宜作为独立盲测集。
- 本版核对了全部题号、题面去重、知识库归属和证据正文哈希。版本比较应固定题集，旧输出只可用于分析未变更的题目。

## 知识库与素材

一次性脚本（仓库根 `.agent/bootstrap_kbs.py`，不入库）复用 Web 服务层，在
`owner_id=1`（当前登录账号）下创建 16 个知识库并调用 MinerU / 嵌入完成入库：
9 本教材各 1 个 KB，80 份设备手册按产品性质分 7 个 KB（同 md5 文件去重 7 份后 73 份）。
本机映射（`kb_key → kb_id / collection_name / 文件清单`）写在 `.agent/kb_manifest.json`，
不入库；题集只记逻辑 `kb_key`，不写 kb_id/collection。
硅基流动免费 `BAAI/bge-m3` 偶发 502/超时，可仅在摄入进程设
`EMBEDDING_MODEL=Pro/BAAI/bge-m3`（同模型不同通道，与免费向量余弦约 0.99995）绕过。

## 题集格式（schema v1）

每个 KB 一份 JSON：`datasets/<kb_key>.json`；跨库题单独放 `datasets/cross_kb.json`
（顶层 `kb_key` 为 `cross_kb`，题目多一个 `kb_keys` 字段，`gold_chunks` 条目带 `kb_key`）。

```jsonc
{
  "schema": 1,
  "kb_key": "textbook_db",
  "kb_name": "教材-数据库系统概论(王珊第6版)",
  "revision": "2026-12-26.1",
  "gold_policy": "直接证据集合；每题保留支撑参考答案的主 chunk，未做全库穷举相关性标注。",
  "generated_by": {"provider": "deepseek", "model": "deepseek-flash"},
  "generated_at": "2026-12-26T12:57:17+00:00",
  "questions": [
    {
      "id": "DB-001",
      "question": "……",
      "reference_answer": "……",
      "answer_points": ["要点1", "要点2"],
      "category": "reasoning",
      "gold_chunk_ids": ["ch_..."]
    }
  ],
  "gold_chunks": {
    "ch_...": {
      "doc_id": "...",
      "doc_filename": "...",
      "heading_path": "...",
      "page_start": 12,
      "text_sha1": "..."
    }
  }
}
```

- 字段映射到 ragas `SingleTurnSample`：`question → user_input`，
  `reference_answer → reference`，`gold_chunk_ids → reference_context_ids`；
  `retrieved_contexts` 来自精排前五，评测中没有 `response`。
- 类别词表：`lexical` / `confusable` / `multi_hop` / `reasoning` / `procedure` / `multi_intent`，
  只用于分组报告，不参与指标。
- gold 正文不落题集，评测时按 chunk id 从 Milvus 取回并用 `text_sha1` 校验；
  chunk id 由 `doc_id`（含 `kb_id`）与内容 hash 生成，**重建 KB 后旧题集的 chunk id
  会失效**，需要按 `kb_key + doc_filename + text_sha1` 重新绑定。
- `schema.validate_dataset` 做硬校验（schema/唯一 id/类别/必填字段/gold 引用完整）。

## 出题

```bash
cd backend
# 先小样本试跑
uv run python -m app.engine.eval.generate --kb dev_other --limit 3 --out ../.agent/test_datasets
# 全量（目标约 490 题：教材各 30，设备手册按文档量 10~48）
uv run python -m app.engine.eval.generate --out data/eval/candidates
```

流程：分页读取 collection 的 `text` 块（跳过目录/图片占位/过短片段）→ 按文档题量配额与
一级标题轮转到不同章节采样 → 按类别配比（教材偏理解、手册偏操作流程）套用
`prompts/generate_question.prompt` 调 LLM（结构化输出）→ 生成 `question` /
`reference_answer` / `answer_points`，多跳题额外配一段不同节/不同文档的片段 →
校验并写盘。被模型判定信息不足的片段会跳过，因此会多抽约 1/3 任务再截断到目标题数。
跨库题只在存在两段片段缺一不可的真实案例时收录（`cross_kb.json`，当前 42 题）。

## 历史复核记录（修订前）

2026-12-27 保留题号和总数，首轮修改过的文件版本为 `2026-12-27.1`。复核范围为全量结构与正文哈希、52 道原双证据题和单证据抽查。未逐条人工验收全部参考答案。

- OTH-003、CN-002、COW-010/024/027、DS-019/024、PM-025 去掉与答案无关的证据。DS-005 去掉银行排队背景，保留归并排序。PRN-019/033 去掉查目录和术语表的附加问题。COW-003 改用教材解答段，区分数学值和寄存器溢出。
- 19 道独立子问题改标为 `multi_intent`，独立观察并列意图检索。余下 21 道 `multi_hop` 表示同一问题的组合证据，不能据此断言只有这两段才能作答。单证据共 444 题。
- DSK-001/032、LAP-010/041 原有两对跨设备重题，根据来源手册区分机型。XKB-004 修正缺页处理与物理地址形成的顺序。
- 出题脚本会重写文件。新生成的候选题请用 `--out` 单独保存，人工复核后再更新基准。

第二轮版本 `2026-12-27.2` 调整 16 题。COB-020、COW-004/013/014/016/018/023/025/028/030、ML-001、OS-005/013 重新绑定到解答或讲解段。修正磁盘、借位和寄存器位宽等问题。DS-008、PM-020、OS-019 收窄到原段直接支持的内容。可用 `--ids` 指定题号重跑。详见[线上结果分析](results-2026-12-27.md)。

## 来源感知排序

[594 题来源感知排序对照结果](results-2026-12-27-source.md)

Web 在请求内按用户及 (kb_id, doc_id) 批量读取入选文档名称，评测从本地 manifest 的 files 读取。调序只使用问题与入选来源，不使用标准证据。引用卡片显示文件名，公开分享隐藏该字段。检索与评测共享以下模式。

| RERANKER_SOURCE_MODE | 精排输入 | 本地来源调序 |
|---|---|---|
| text | 正文 | 关 |
| heading | 章节路径与正文 | 关 |
| local | 正文 | 开 |
| source（默认） | 章节路径与正文 | 开 |

章节路径最多使用前 256 字符，已有相同路径前缀的正文不重复添加。线上模式会将章节路径随正文提交给重排模型。文件名无需加入模型输入。评测仍以原始正文做证据校验和 Ragas 评分。历史结果无 source_mode 时按 text 处理。

输出包含调序前后 ID。first_hit 衡量首条指定证据命中，first_doc_hit 衡量首条来源文档命中，source_reordered 表示实际顺序是否变化，before_source_rr 衡量调序前倒数排名。single_version 分组限定三个版本库里标准证据来自同一文档的题。来源调序仅改变同库内部顺序，Recall@5 与完整率变化应检查更早的精排和候选阶段。

## 运行

当前默认 `RERANKER_KEEP_FIRST=2`，在最终 Top K 中保留首轮前两条，其余由精排补齐。设为 0 可复现旧版纯精排。历史结果没有 `keep_first` 字段时按 0 处理，禁止混合汇总。

在 `backend/` 下执行。以下命令将问题和候选段发给硅基流动，再将问题、参考答案和最终返回的片段发给 DeepSeek。原始产物含知识库正文，只保存到 Git 忽略的目录。线上检索使用项目配置，语义评分使用独立可选依赖。

```bash
uv run --with 'transformers==4.57.6' python -m app.engine.eval.run --remote --out data/eval/hits.jsonl
uv run --with 'ragas==0.4.3' --with 'langchain-community==0.3.31' python -m app.engine.eval.judge data/eval/hits.jsonl --out data/eval/scores.jsonl --tpm 450000 --concurrency 16
uv run python -m app.engine.eval.report data/eval/hits.jsonl --judgments data/eval/scores.jsonl --expected 594 --details data/eval/details.csv > data/eval/summary.json
```

- 第一步验证清单和证据，输出文件须为新文件。可用 `--kb dev_other --limit 3` 试跑，或用 `--manifest` 指定清单。本机有 BGE-M3 tokenizer 时以它估算硅基流动用量，缺少时按字节保守估算。移除 `--remote` 可用本地 BGE-M3 和 bge-reranker-large（512 token，需另装 sentence-transformers 5.6.1 及兼容的 PyTorch，权重位于 `models/BAAI`）。
- 第二步逐题落盘。重跑时按题号和完整检索行指纹跳过成功项。一次只启动一个评分进程，重启时注意上一分钟的用量。DeepSeek 的 45 万 TPM 是实验预算，可按账号余量调整。HTTP 层在 60 秒滑窗内按输入字节和输出上限预留，成功后换成实际用量，429 时全局等待。硅基流动独立使用项目的 RPM/TPM 设置。
- 第三步按题宏平均，输出全局、领域、库、类别与证据数分组。只跑确定性指标可跳过第二步并去掉 `--judgments`。子集的 `--expected` 需改为对应数量。失败、重复、缺失评分或指纹不匹配时拒绝汇总。

## 检索侧指标

按 ragas 0.4 的 collections API 与确定性护栏各两条，共 4 个指标：

| 指标 | 口径 | 是否需 LLM |
| --- | --- | --- |
| Context Precision | `ContextPrecisionWithReference`（按顺序逐条判是否有助于得出 reference → AP） | 是 |
| Context Recall | `ContextRecall`（按 reference 逐句判能否归因到 retrieved） | 是 |
| gold recall@k | `\|gold ∩ top-k\| / \|gold\|`（确定性护栏） | 否 |
| MRR@k | 首个命中 gold 的排名倒数（确定性护栏） | 否 |

评测和生产检索共用 `RerankSettings.limits`。首轮目标 `RETRIEVAL_CANDIDATE_POOL=40`，跨库按库数均分并向上取整，RRF 合并后按目标截取。生产跨库 `all` 最多搜索 5 个库。每题最多送 `RERANKER_CANDIDATE_POOL=20` 条精排，单库返回 `RERANKER_TOP_K=5` 条，跨库返回 `RERANKER_CROSS_KB_TOP_K=10` 条。实际条数受上游候选数量限制。

评测给定正确的知识库范围，使用原始问题，批量编码。跨库保留精排前的代码补拉，单库排除精排后附加的代码。精排失败按失败记录，未评估选库、改写或回答生成。

- `retrieval_recall` 和 `pool_recall` 分别统计首轮列表和送精排候选的严格 ID 召回。旧结果仅记录后者。
- `before_recall` 与 `before_rr` 统计精排前的前 K 条。精排后 `recall` 和 `rr` 分别为严格 ID 召回与首个命中的排名倒数，`complete` 表示找齐全部标注的题目比例。
- `recall_at_5` 与 `complete_at_5` 统一截取最终结果前五条。保留首轮候选和来源调序会受 K 影响，因此跨库截前五与直接设置 K=5 可能不同。Ragas 使用实际返回的完整列表，Context Precision 按相关项排名计算 AP。
- `same_text_recall` 额外允许同库且去首尾空白后正文完全相同的替代段，只作诊断，不能证明机型或版本匹配。
