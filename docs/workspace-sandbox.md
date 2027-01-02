# Workspace 和 Docker Sandbox 本机验证

[启用方式与审批](sandbox-agent-cli.md)。镜像内置 Python 3.13、LibreOffice、Noto CJK 和[锁定的脚本依赖](../docker/sandbox/requirements.in)。

## 复现

在项目根目录执行，需本机 Docker 和已有后端虚拟环境。使用本地 Docker context，Linux 容器须提供 cgroup v2 计数器。请勿启用 Python 的 -O 选项，脚本依靠断言验收。

```sh
docker build -t mosaic-python-sandbox:dev docker/sandbox
cd backend
.venv/bin/python -m tests.check_sandbox
docker ps -a --filter label=io.mosaic.python-sandbox=dev-v1
```

脚本会主动触发一次容器内存超限。测试使用独立临时任务目录，结束后清理。最后一条命令应只显示表头。

## 文件边界

- Workspace 只对指定的任务文件比较写入前后 SHA-256。新增或修改生成交付引用。同内容、内部文件、失败、拒绝和只读操作不生成新交付。旧消息兼容原工具成功文本。
- 受信调用方选择任务目录和授权文件。run_python 将脚本和输入副本只读挂载到 /input。输入上限为 32 个文件、合计 64 MiB，脚本上限为 128 KiB。
- 每次新建非 root 容器。根文件系统只读，禁用外网和提权。/tmp 为 64 MiB，/output 为 20 MiB，均为 tmpfs。最多返回 5 个声明的单层普通文件。超长日志保留首尾共 16 KiB。
- 返回内容仍不可信。测试先用 openpyxl 复读校验，再通过 publish_new 显式写入新文件。禁止自动发布或覆盖已有文件。固定脚本不走人工审批。

## 验收范围

每次运行最多 90 秒、1 CPU、512 MiB 内存、零交换空间、64 个进程。同机同账号共享临时目录时只允许一个任务。固定脚本覆盖万行 CSV 汇总和公式、中文 DOCX 与 PPTX 生成、LibreOffice 转 PDF 及关键数字回读，同时验证错误格式、残留进程、链接、越限、超时、取消和恢复。

容器内回读 DOCX、XLSX、PPTX、PDF 和常见图片，其他格式仅做通用文件检查。结构可读无法证明内容正确或排版合格。审批时核对来源、目标与脚本，交付前仍应按任务核对数值、来源、公式和页面。
