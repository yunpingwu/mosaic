"""工具可见性和执行资格共用的规则。只读状态与配置，不探测网络服务。"""

from dataclasses import dataclass

from app.engine.assistant.sandbox import runtime
from app.engine.assistant.state import AssistantState
from app.engine.assistant.tools.registry import TOOL_REGISTRY
from app.engine.config import deepseek_config, embedding_config, memory_config, milvus_config, web_search_config


def capabilities(state: AssistantState, *, has_store: bool) -> set[str]:
    caps = set()
    if state.get("workspace") and state.get("task_id"):
        caps.add("workspace")
        if state.get("user_id") and runtime.enabled():
            caps.add("sandbox")
    if has_store and state.get("user_id") and memory_config.enabled and state.get("memory_enabled", True):
        caps.add("memory")
    if state.get("web_search_enabled", True):
        caps.add("web_fetch")
        if web_search_config.enabled and deepseek_config.api_key.strip():
            caps.add("web_search")

    catalog = state.get("kb_catalog") or []
    if state.get("kb_catalog") is not None:
        caps.add("catalog")
    if any(entry.get("kb_id") for entry in catalog):
        if milvus_config.uri and any(entry.get("collection_name") and entry.get("document_count", 0) > 0 for entry in catalog):
            caps.add("collection")
            if embedding_config.api_key.strip():
                caps.add("searchable")

    for ref in state.get("attachments") or []:
        if not ref.get("attachment_id"):
            continue
        caps.add("attachments")
        if not ref.get("source_path") and (ref.get("status") != "ready" or not ref.get("ir_path")):
            continue
        caps.add("readable")
    return caps


@dataclass(frozen=True)
class ToolPolicy:
    has_store: bool

    def denials(self, state: AssistantState) -> dict[str, str]:
        caps = capabilities(state, has_store=self.has_store)
        denied = {}
        for name, spec in TOOL_REGISTRY.items():
            if not caps.issuperset(spec.requires):
                denied[name] = f"当前环境或会话缺少 {name} 所需资源，请使用可用工具或说明限制。"
        return denied
