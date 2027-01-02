# Mosaic 单机沙箱

Web 和 CLI 通过 Unix 套接字请求独立 Worker。Worker 管理队列和 Docker 权限，每次执行创建一个断网容器。模型脚本、固定的 Office 预览脚本共用队列，审批及文件发布留在 Web 进程。

## 安装

适用于同机 Linux、systemd、Python 3.11+、Docker Engine 和 cgroup v2。先按 [gVisor 安装说明](https://gvisor.dev/docs/user_guide/install/) 向 Docker 注册名为 `runsc` 的运行时。保留 Docker 原有默认运行时。以下安装命令在仓库根目录执行。

```sh
docker info --format '{{range $name, $_ := .Runtimes}}{{$name}} {{end}}'
docker build -t mosaic-python-sandbox:dev docker/sandbox
web_group=$(id -gn)
sudo docker/sandbox/install-worker.sh "$web_group"
systemctl status "mosaic-sandbox@$web_group"
journalctl -u "mosaic-sandbox@$web_group" -n 20
```

示例使用当前用户的主组。如果 Web 服务采用独立账号，请指定只包含可信 Web 或 CLI 账号的现有组。只安装一个实例。安装脚本从当前受信任检出复制 Worker 的三个标准库模块到 `/opt/mosaic-sandbox/sandbox`，创建不可登录账号 `mosaic-executor`，安装、重启并启用系统服务。更新 Worker 代码后重新运行安装脚本。更新镜像后重启服务以重新自检。

服务使用 `runsc`，通过固定脚本验证镜像和限额后才监听 `/run/mosaic-sandbox/worker.sock`。权限为 0660。能访问该套接字的程序可提交任意容器脚本和用户标识，只应授权可信后端。生产 Web 账号无需加入 docker 组，禁止把套接字映射给用户容器。Web 和 CLI 设置 `MOSAIC_PYTHON_SANDBOX=1` 后允许模型申请运行脚本。Office 版式预览独立于模型开关。见[审批流程](sandbox-agent-cli.md)。

## 调度与数据

- 默认并发为 2。每个用户同时运行一个任务，最多再排队 3 个。全局最多等待 32 个任务，等待上限 90 秒。每个用户内部先进先出，执行结束后该用户的剩余任务排到其他用户之后。断开连接会撤销排队或取消运行。
- 使用 `sudo systemctl edit "mosaic-sandbox@$web_group"` 在 `[Service]` 下设置 `Environment=MOSAIC_SANDBOX_CONCURRENCY=2`，可选 1 至 16。按主机余量设置，修改后重启服务。每个任务另有 90 秒执行上限、1 CPU、512 MiB 内存、零交换空间和 64 个宿主任务上限。
- 获得执行槽位后客户端才传输选定文件的字节。任务目录、宿主路径、镜像名和 Docker 参数不由模型指定。脚本最多 128 KiB，输入最多 32 份共 64 MiB。输入副本挂在只读的 `/input`。临时区 64 MiB，输出区 20 MiB，最多回传 5 个声明的独立普通文件。超长日志取首尾共 16 KiB。
- 容器内回读 DOCX、XLSX、PPTX、PDF 和常见图片，结构可读无法证明内容和排版正确。其他格式只做通用文件检查。Web 暂存候选 15 分钟，按用户、会话和摘要确认后发布。会话工作区和候选均保存在本机。多进程 Web 须共享账号、临时目录和工作区，跨主机部署时再评估共享存储。
- Word 和幻灯片使用固定的 LibreOffice 脚本，后端按用户、会话及内容摘要缓存 PDF。转换失败时可下载原件。XLSX 表格提取仍由后端负责。

## 运行时与验证

[gVisor 的虚拟 cgroup](https://gvisor.dev/docs/user_guide/compatibility/) 不能证明宿主限额生效。runsc 模式下，容器启动器先等待 Worker 检查 Docker 实际运行时及宿主 CPU、内存、交换空间、PID 限额。支持本机 Docker 默认 systemd 或 cgroupfs 布局，Worker 须可读 `/sys/fs/cgroup/system.slice/docker-<id>.scope` 或 `/sys/fs/cgroup/docker/<id>`。缺少运行时或无法核验限额时拒绝执行。此模式不报告容器内的 CPU、峰值内存和 OOM 计数。

以下固定测试使用临时合成数据，主动触发一次容器内存超限。在空闲的双槽 Worker 上运行，保留 Python 断言。

```sh
cd backend
MOSAIC_SANDBOX_RUNTIME=runsc .venv/bin/python -m tests.check_sandbox
```

测试检查隔离、万行 CSV 汇总、中文 Office 生成、PDF 转换、错误格式、未声明文件、链接、并发、取消、超限和恢复。测试命令的运行时变量仅用于校验预期，实际运行时由 Worker 决定。

本地开发也可以在 backend 目录手动启动独立 Worker，不安装系统服务。在两个终端中都设置同一个 `MOSAIC_SANDBOX_SOCKET`，路径须在 Worker 自有且其他用户不可写的目录中。下面第一条命令只需在每个终端执行一次。仅 Worker 终端执行第二条命令。没有注册 gVisor 的受控开发机可显式选择 `runc`。

```sh
export MOSAIC_SANDBOX_SOCKET="$XDG_RUNTIME_DIR/mosaic-dev/worker.sock"
MOSAIC_SANDBOX_RUNTIME=runsc .venv/bin/python -m app.engine.assistant.sandbox.worker
```
