"""问答助手的状态定义：create_agent 输入输出 + 任务信息与收尾产物字段。"""

from typing import Annotated, Literal, NotRequired, TypedDict

from langchain.agents.middleware.types import PrivateStateAttr
from langchain_core.messages import AnyMessage
from langgraph.graph import add_messages


class KBCatalogEntry(TypedDict):
    """用户可访问的知识库检索范围；物理 collection 只在这里出现，不进模型可见参数。"""

    kb_id: str
    name: str
    collection_name: str
    document_count: int


class AttachmentRef(TypedDict):
    """会话附件的轻量快照；正文在 IR 落盘，state 只放引用与状态。"""

    attachment_id: str
    filename: str
    kind: str
    status: str
    pages: NotRequired[int | None]
    ir_path: NotRequired[str | None]
    source_path: NotRequired[str | None]
    error: NotRequired[str | None]
    size: NotRequired[int]


class Todo(TypedDict):
    """计划条目；status 只认三种，前端按它渲染进度。"""

    content: str
    status: Literal["pending", "in_progress", "completed"]


class AssistantState(TypedDict):
    """问答助手各轮之间传递的状态。"""

    # 账号 ID（auth.users.id），用于多用户任务隔离
    user_id: NotRequired[str]
    # 任务 ID（thread 后缀，断点续跑用）
    task_id: str
    # 用户可访问的知识库目录（Web 每轮注入，engine 不查业务表）
    kb_catalog: NotRequired[list[KBCatalogEntry]]
    # 本轮默认知识库；为空表示简单对话，但 agent 仍可 knowledge_list 后显式选择
    default_kb_id: NotRequired[str | None]
    # 默认库的展示快照（兼容侧栏/历史回显；检索事实源仍是 kb_catalog）
    kb_id: NotRequired[str | None]
    kb_name: NotRequired[str | None]
    # 默认库已入库文档数（0 表示空库，检索工具直接给上传提示，不去打 Milvus）
    kb_document_count: NotRequired[int]
    # 会话附件快照（Web 注入；正文在 IR 落盘）
    attachments: NotRequired[list[AttachmentRef]]
    # 文件沙箱工作区（u{user_id}），与 task_id 组成产物目录
    workspace: NotRequired[str]
    # 用户本轮的要求（原话，渲染进尾部「本轮指令」）
    requirement: str
    # 本轮深度检索档（前端「深度检索」开关传入，per-turn 覆盖）；knowledge_search 经 InjectedState 读取
    deep: NotRequired[bool]
    # 用户画像/长期记忆注入文本（Web 每轮按 DB 刷新，≤1k 字符）
    user_profile: NotRequired[str]
    # 记忆快照（recall_memory 工具读）与本轮新增写（Web 在流结束后落库）
    user_memories: NotRequired[list[dict]]
    memory_writes: NotRequired[list[dict]]
    # 多轮对话（create_agent 依赖；add_messages 每轮追加而非覆盖）
    messages: Annotated[list[AnyMessage], add_messages]

    # —— 计划（Phase 1：write_todos + PlanRecitationMiddleware）——
    todos: NotRequired[list[Todo]]
    # 计划版本号每次更新递增；recited 记录已重述到的版本，避免重复追加
    plan_version: NotRequired[int]
    plan_recited_version: NotRequired[Annotated[int, PrivateStateAttr]]

    # —— 会话成本预算（per-session；由 SessionBudgetMiddleware 读写，口径见 app/engine/trace/llm_usage.weighted_cost）——
    # 已折叠的会话累计加权成本（PrivateStateAttr：不许 API 输入侧写入，只随 checkpoint 持久化）
    session_cost: NotRequired[Annotated[float, PrivateStateAttr]]
    # 上次折叠时当轮 trace 读数 / 所属请求 id（trace 计数器请求级，跨请求按 request_id 重新基线）
    cost_fold_mark: NotRequired[Annotated[float, PrivateStateAttr]]
    cost_fold_req: NotRequired[Annotated[str, PrivateStateAttr]]
    # 已触发成本降级（禁 deep / 停追问 / 收尾说明），会话内持续生效
    budget_exhausted: NotRequired[bool]

    # —— 会话压缩（视图层，见 assistant/middleware/compaction.py）——
    # 水位线：该 id（含）之前的消息已被一份回顾取代，不再进模型视图。**state 原文一条不删**，
    # 回显/审计照旧读得到；只裁发给模型的请求视图（与往轮检索回收同一条设计线）
    compacted_upto: NotRequired[Annotated[str, PrivateStateAttr]]
