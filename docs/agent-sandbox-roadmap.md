# 文件输出与沙箱后续验证

文件制作统一走[脚本执行与发布](sandbox-agent-cli.md)。固定测试和资源上限见[工作区验证](workspace-sandbox.md)。技能负责说明操作与核对方法，工具负责文件访问、执行和审批。

## 下一批样本

- Word 模板跨段落样式、页眉页脚和图片，核对变更范围与未修改区域。
- 工作簿多表、日期、公式缓存与图表，分别验证公式、数值和样式。
- 中文幻灯片与 PDF，检查缺字、溢出和分页。结构验证外增加渲染后的抽样复核。
- 记录每项的执行审批次数、失败原因、发布结果、耗时与模型用量。测试只针对当前脚本方案。

## 部署边界

单机受控试用保留显式开启。普通容器共享宿主内核，控制 Docker 守护进程的权限也需要隔离。部署前在独立执行节点验证 [Rootless Docker](https://docs.docker.com/engine/security/rootless/)、只读挂载与 cgroup v2 限额。面向互不信任的用户时评估 [gVisor](https://gvisor.dev/docs/architecture_guide/security/) 或微虚拟机，并验证 Office 转换兼容性。负载测试另行安排。
