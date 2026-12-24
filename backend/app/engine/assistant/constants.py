"""助手公开常量：供流水线内部与 web 编排层共用，避免 web import 具体工具模块。"""

# 兼容旧客户端显式取消澄清的 resume 标记。新问题取代旧任务时直接结束挂起轮次。
CANCEL_MARKER = "cancelled"
