# Python 文件制作与审批

## 本机运行

仓库根目录执行。已构建过镜像可跳过第一条。环境变量仅对本次 CLI 生效。

```sh
docker build -t mosaic-python-sandbox:dev docker/sandbox
cd backend
MOSAIC_PYTHON_SANDBOX=1 .venv/bin/python -m app.agent.cli
```

默认关闭。启动时用固定脚本测试沙箱，结果按进程缓存。Docker 或镜像不可用时不会在宿主机执行 Python。若探测时沙箱繁忙或未就绪，恢复后重启进程。请使用可信本机 Docker context，仅限受控试用。

1. 沙箱可用且用户和任务信息齐全时，run_python 直接作为通用工具开放，无需加载 Skill。服务端注入用户、工作区及任务，每次新建容器。`attachment_ids` 选当前会话的附件原件，`inputs` 选工作区文件，`images` 指定已授权图片来源和别名。容器从 `/input/文件名` 只读访问。文件同名时分开处理。预览正文可按需调用 attachment_read。
2. 审核代码、输入和目标。执行成功后无文件则直接返回摘要，有文件则容器先退出，checkpoint 保存候选元数据。用户拒绝执行或发布后，本轮不再开放 run_python。
3. 候选字节保存在后端账号私有临时目录，绑定用户和任务。15 分钟有效。确认发布时校验摘要，只创建新文件。重名在审批前选择带序号的新名称。审批期间目标被占用则跳过冲突项，按文件回报结果。拒绝、完成或定时过期后清理，进程异常退出后下次启用时扫描过期目录。
4. 发布由独立的 before_model 节点完成，不向模型提供发布工具。CLI 和 Web 共用 ask_confirm、artifact 和 done 事件。Web 端本次验证覆盖后端事件流，未做浏览器端到端测试。

## 真实模型验证

从 backend 目录运行。需要已配置的 DeepSeek 密钥，会产生费用。测试使用临时会话、合成 CSV 和真实 Docker，自动批准限定输入和输出的脚本及发布。请在隔离测试环境运行。固定脚本的检查见[沙箱验证](workspace-sandbox.md)。

```sh
LLM_PROVIDER=deepseek MOSAIC_PYTHON_SANDBOX=1 MOSAIC_LIVE_OUTPUTS=1 .venv/bin/python -m pytest -qs -m integration tests/engine/assistant/test_live_outputs.py
```
