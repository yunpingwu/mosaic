# Agent 会话存储与部署

## 数据边界

Web 会话的主键为 `user_id:session_id`。PostgreSQL 的 `assistant` schema 保存可恢复状态和分享快照，`memory_store` 保存长期记忆。CLI 默认使用内存，显式传入 `--postgres` 时使用独立的 `cli:` 线程。文件工具在两种模式下都会写磁盘。

应用配置 `MOSAIC_DATA_ROOT` 后使用下表的相对目录。该变量必须是绝对路径。未配置时继续使用原开发目录。

| 内容 | 统一布局 | 旧目录，相对 backend |
| --- | --- | --- |
| 生成文件、工具全文 | agent/workspaces | assistant，排除 .previews |
| 会话上传与解析缓存 | agent/attachments | uploads/chat |
| 已压缩的历史消息 | agent/archives | data/thread_archives |
| 可重建的预览缓存 | agent/previews | assistant/.previews |
| 知识库上传与摄入工作目录 | knowledge/uploads | uploads，排除 chat |

新工具结果指针相对于任务目录。展开外置结果时只从当前用户当前会话的 `tool_results` 读取文件，缺失时保留预览。附件清单内路径相对单个附件目录，checkpoint 内路径相对附件存储根。旧版清单会在读取时重定位。迁移前先结束待审批操作，旧 checkpoint 的绝对路径发生变化时，恢复校验可能要求重新发起任务。沙箱待发布候选是有时限的临时文件，不迁移。

## Docker 部署与切换

仓库根目录执行。宿主机的 `DATA_ROOT` 同时决定 PostgreSQL、Milvus、MinIO 等服务的挂载来源。**已有实例须沿用原 DATA_ROOT**，更改它可能启动空库。已有外部数据库时用 `BACKEND_POSTGRES_URI` 指定容器可达的连接串。密码含 URI 特殊字符时也应显式设置已编码的连接串。后端读取 `backend/.env` 中的模型和认证配置。上线前替换示例凭据并限制中间件端口访问。

1. 停止写入，备份数据库和运行文件。新部署可跳过复制。旧部署在启动后端容器前执行迁移，确保目标下尚无 agent 和 knowledge 目录。
2. 以下命令以仓库默认数据目录为例。迁移脚本只复制文件，默认预演。旧目录不变。脚本不迁移数据库、历史日志或模型。中途失败时先检查部分复制的目录，避免与现有数据混用。

```bash
export DATA_ROOT="$PWD/docker/data"
python3 docker/migrate_storage.py "$DATA_ROOT"
python3 docker/migrate_storage.py "$DATA_ROOT" --apply
docker compose -f docker/docker-compose.yml --profile backend config -q
docker compose -f docker/docker-compose.yml --profile backend up -d --build
```

3. 后端容器固定使用 `/data/mosaic`，只挂载 agent、knowledge 两个子目录，监听宿主机回环地址 8000。验证历史回显、产物下载、附件读取和分叉。重建容器后再验证一次。回退前先停写，若切换后已有新数据，要同步恢复同一时点的数据库和文件备份。
4. 该配置面向单后端实例。独立沙箱 Worker 需要额外配置套接字目录挂载与权限，见[沙箱部署](workspace-sandbox.md)。后端无需 Docker socket。

## 清理和统计

- 完整收到 done 后立即保留最新快照。Compose 默认设置 `MOSAIC_CHECKPOINT_MAINTENANCE=1`，启动时和每隔 24 小时分页检查一次，其他启动方式默认关闭。只处理超过 24 小时无更新、存在多份主图快照且图已结束的 Web 线程。跳过中断、未完成任务和 CLI。不会删除最新会话或回收所有已分配的 PostgreSQL 磁盘空间。
- 删除会话同步清除 checkpoint、归档、工作区、预览和附件。独立分享快照及用户长期记忆沿用原生命周期。分叉使用文件副本。数据库与文件系统没有跨介质事务，文件清理异常时可用同一会话 ID 重试删除。避免边生成边删除。
- 附件沿用 `ATTACHMENT_TTL_HOURS`，默认 48 小时，启动和上传时清理。持久卷不会延长有效期。
- Web 每次请求向标准输出写一条 `agent_metrics` JSON，只有时间、调用次数、Token、阶段耗时、压缩及异常标志。会话内应用日志静默。服务启动、运维告警和第三方组件仍可能有独立输出。旧 metrics.log 不再追加，按原有数据保留策略处理。CLI 终端与 SSE 的交互内容不受影响。

## 工具结果与上下文预算

| 配置 | 默认值 | 行为 |
| --- | ---: | --- |
| `AGENT_TOOL_RESULT_CHARS` | 30000 | 单条成功的文本结果达到阈值时外置 |
| `AGENT_TURN_TOOL_CHARS` | 48000 | 从本轮用户消息开始累计工具参数和已保留的工具正文，同批并行调用平分剩余额度 |

预算用字符估算。超出剩余额度时，超过 1000 字符的普通成功结果写到任务目录的 `tool_results/`，消息里保留首尾预览、相对路径、长度和引用。小结果的展示正文与模型正文去除边界后相同时只存一份。外置写入失败时保留原结果。分叉和裁剪另存只复制选中步骤引用的外置文件。原地截断只移除消息引用，磁盘上的旧文件随会话删除统一清理。

这是软预算。工具实参参与计量，原始审批参数不改写。待审批、错误、部分成功、核验异常、技能说明和工具全文的分页回读不做普通外置。模型视图里的工具正文累计超过预算或接近模型窗口上限时，从较早的大结果开始缩写，保留最近三条、当前技能和异常证据。视图缩写不修改 checkpoint，图仍然使用同步持久化。

SSE 和历史接口对长工具结果返回前 2000 字符和 `result_id`。在「处理过程」点击「查看完整结果」才请求 `GET /assistant/sessions/{session_id}/tool-results/{key}`。按字符传入 `offset` 和 `limit`，默认每页 8000 字符，最多 16000。响应含 `content` 和 `next_offset`，末页游标为 null。用户身份来自登录会话，结果必须仍被该线程的消息引用。旧的内联正文和绝对路径记录也可分页读取。每次翻页会重新核对当前消息和归档，长归档的查询成本仍需关注。

## 侧栏索引

后端在 checkpointer 初始化后自动建立 `assistant.sessions` 及按用户、更新时间排序的索引，运行账号需要对应 schema 的建表权限。每个 Web 线程保存一行，含最新主图快照 ID、更新时间及摘要 JSON。摘要包括标题、可见消息数、最近提问前 300 字符、知识库和状态。状态值为 completed、waiting 或 unfinished。CLI 和子图不进入列表。

启动时为历史线程及异常退出后有新快照的线程登记空摘要。列表首次遇到空摘要时读取归档与当前状态并回填。之后列表只读摘要表。Web 回答完成或暂停时复用图的最终快照写摘要，分叉、另存和截断也会更新。删除通过快照外键级联完成。旧请求不能覆盖更新版本。摘要写入失败时，聊天流仍可结束，收尾会重试一次，连续失败会跳过即时裁剪，后续维护或重启可修复。

## 验证与观察

汇总输出新增 `tool_output_offloaded`、`tool_output_offloaded_chars`、`context_editing_cleared` 和 `session_index_failed`。关注外置频率、回读次数、延迟、模型输入量及结果文件占用，同时检查引用完整性和审批恢复。

一次离线合成回放使用同轮十次串行网页工具返回，每次 9000 个中文字符，原始消息与回执各含一份正文。默认配置下，最新 messages 的 MsgPack 序列化大小由 545355 字节降至 155735 字节，五份外置文件另占 135000 字节。该样本没有测量 PostgreSQL 压缩、索引、WAL、历史版本及真实负载，不能直接推断线上磁盘节省比例。

## 设计参考

大结果回读参考 [Deep Agents](https://docs.langchain.com/oss/javascript/deepagents/quickstart)，近期调用保护参考 [Claude Context Editing](https://platform.claude.com/docs/en/build-with-claude/context-editing)，上下文保留与预留窗口参考 [OpenCode](https://opencode.ai/docs/config/#compaction)。本项目采用本地工作区和模型请求视图实现，不依赖某一家模型服务的压缩接口。
