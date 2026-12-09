# 通用智能体场景评测（Phase 1 最小集）

`eval/rag/` 评的是「检索 + 单轮生成」；这里评的是**智能体行为**：是否选对工具、是否按计划推进、
是否引用附件/知识库、是否在预算内收尾。Phase 1 先落场景集与手工/半自动跑法，自动 runner
在 Phase 2 接入。

## 场景格式

`smoke.json` 是场景数组，每条：

| 字段 | 含义 |
| --- | --- |
| `id` | 场景标识 |
| `query` | 发给 `/assistant/chat` 的用户原话 |
| `kb` | 是否选择默认知识库（`false` 即简单对话/附件场景） |
| `attachment` | 可选：先上传的附件文件名（需放在 `samples/` 或由测试脚本准备） |
| `expect_tools` | 期望出现的工具名（子集断言） |
| `expect_any` | 可选：至少出现其中一个工具 |
| `notes` | 判定说明 |

## 当前场景

1. **simple_qa**：简单常识问答，不应为了「显得在检索」而调用知识库。
2. **kb_answer**：课程资料问答，应调用 `knowledge_search` 并带引用。
3. **multi_kb**：对比两个库，应先 `knowledge_list`，再指定 `kb_id` 或 `"all"`。
4. **plan_task**：多步任务，应先 `write_todos`，并在过程中更新计划。
5. **web_research**：知识库未覆盖的时效信息，应 `web_search`，需要时 `web_fetch`。
6. **attachment_read**：上传附件后总结，应 `attachment_list` → `attachment_outline`/`attachment_read`。

## 手工跑法

1. 启动后端与前端，登录后创建会话；
2. 有附件场景先 `POST /assistant/attachments`（multipart：`file`，可选 `session_id`），等 `status=ready`；
3. 用同一个 `session_id` 调 `POST /assistant/chat`，记录 SSE 里的 `tool`/`todo`/`done` 事件；
4. 对照 `expect_tools` 与 `notes` 判定；同时记录步数、token/成本、首 token 延迟、引用条数。

自动 runner 需要的输入已经具备：`done` 事件带 `retrieved_chunk_ids`，`tool` 事件带工具名，
`todo` 事件带计划快照；Phase 2 只需加一个 HTTP 客户端与断言器。

## 不在本期

- LLM-as-judge 的答案质量评分（Phase 2 接）；
- 多轮/HITL 拒绝/预算耗尽等长场景（Phase 2/3）；
- 与 `eval/rag` 的联合回归（先保证 RAG 基线不回退）。
