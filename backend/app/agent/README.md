# Agent CLI

从 `backend/` 运行。CLI 直接构建现有 Agent 图，不需要启动 FastAPI、前端或登录。基础对话只需在 `.env` 配好 `LLM_PROVIDER` 对应的密钥，默认百炼用 `ALIBABA_API_KEY`，DeepSeek 用 `DEEPSEEK_API_KEY`。

```bash
uv run python -m app.agent.cli
uv run python -m app.agent.cli -q "二加二等于几？"
```

联网搜索独立使用 `DEEPSEEK_API_KEY`，可用 `WEB_SEARCH_ENABLED=false` 关闭搜索。每次运行主模型调用上限由 `AGENT_MODEL_CALL_LIMIT` 控制，默认 80，最后一次保留给无工具收尾。

交互模式下输入 `/new` 开新会话，`/exit` 退出。澄清时可输入选项编号或自由文本。写入交付物前，每个操作单独确认，只有 `y` 或 `yes` 放行。单次提问遇到中断会以状态码 2 退出。普通执行错误返回 1。

每次执行到结束或中断都会打印模型调用次数、工具回执数、供应商上报的 token 数和耗时，不含等待输入的时间。供应商未返回用量时显示未知，只有部分调用上报时标注部分上报。模型及联网工具可能产生费用。CLI 未注入 Web 用户的知识库或附件，原有工具注册和审批策略保持不变。

## 上下文统计与 Python

每个模型步骤单独显示 API 上报的输入、缓存命中和输出，缺失时标为未知。缓存命中包含在输入中。编号为本次请求内的步骤序号，工具步骤也占序号，审批恢复会开启新请求。

下一行按照最终消息和已绑定工具估算输入组成，包括系统正文、技能索引和正文、本轮指令、摘要、工具定义，以及分轮统计的用户消息、AI 正文、调用参数和工具回执。按每 3.5 个 UTF-8 字节约一个 token 粗估，另估消息封装。多模态非文本块只计占位符。不要用分项估算计费或计算缓存命中率。

Web 端仅向标准输出写入请求汇总指标，不保存调用明细。CLI 在终端展示上下文统计。详见[会话存储与迁移](../../../docs/agent-session-storage.md)。

[独立 Worker](../../../docs/workspace-sandbox.md) 就绪后可运行 `MOSAIC_PYTHON_SANDBOX=1 .venv/bin/python -m app.agent.cli`。沙箱探测通过后可直接调用 `run_python`，无需加载技能。执行前确认代码，生成文件后再次确认发布。详见[沙箱说明](../../../docs/sandbox-agent-cli.md)。

## 会话与文件

默认使用内存保存会话和记忆，退出后丢弃。需要持久化时使用本地开发库，确认 `POSTGRES_URI` 指向预期的数据库。

```bash
uv run python -m app.agent.cli --postgres
# 把下方 UUID 换成启动时打印的会话 ID
uv run python -m app.agent.cli --postgres --session 00000000-0000-0000-0000-000000000000
```

CLI 使用独立线程前缀 `cli:` 和固定调试身份 `-1`。同一存储中的 CLI 会话共享长期记忆，`/new` 只切换对话。请勿同时打开同一会话。两种模式下文件工具默认写入 `backend/assistant/cli/<会话 ID>/`，配置统一根目录后写入 `agent/workspaces/cli/<会话 ID>/`，上下文归档也可能写入本地磁盘。

## 行为测试

```bash
uv run pytest -q tests/test_agent_cli.py
# 可选，需要本地 PostgreSQL
uv run pytest -q -m integration tests/test_agent_cli.py
```

测试用脚本化模型驱动真实图、工具、中间件和事件流，无需真实 API Key。它验证执行和恢复流程，不评价真实模型能否自主选对工具。PostgreSQL 测试会初始化所需表、重连并恢复澄清中断，最后删除自己的测试线程。
