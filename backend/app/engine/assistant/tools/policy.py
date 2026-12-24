"""工具可见性和执行资格共用的规则。只读状态与配置，不探测网络服务。"""

from dataclasses import dataclass
from importlib.util import find_spec
from pathlib import Path

from langchain_core.messages import AIMessage, ToolMessage

from app.engine.assistant.sandbox import runtime
from app.engine.assistant.state import AssistantState
from app.engine.assistant.tools import files
from app.engine.assistant.tools.exporters import CREATION_DEFAULTS, creation_name
from app.engine.assistant.tools.receipts import rejected, turn_receipts
from app.engine.assistant.tools.registry import TOOL_REGISTRY
from app.engine.assistant.tools.templates import exported_name, filled_name
from app.engine.assistant.turn_artifacts import current_turn_messages
from app.engine.config import embedding_config, llm_config, memory_config, milvus_config, minio_config, web_search_config
from app.engine.core.paths import WORD_SOURCES


def active_skills(messages: list) -> frozenset[str]:
    """只有本轮由 load_skill 成功返回的元数据才能激活工具。"""
    names = set()
    for msg in current_turn_messages(messages):
        if not isinstance(msg, ToolMessage) or msg.name != "load_skill" or msg.status != "success":
            continue
        data = msg.artifact
        if isinstance(data, dict) and data.get("type") == "skill" and isinstance(data.get("name"), str):
            names.add(data["name"])
    return frozenset(names)


def capabilities(state: AssistantState, *, has_store: bool) -> set[str]:
    caps = set()
    if state.get("workspace") and state.get("task_id"):
        caps.add("workspace")
        if state.get("user_id") and runtime.enabled():
            caps.add("sandbox")
        try:
            store = files._sandbox_root(state["workspace"], state["task_id"]) / WORD_SOURCES
            if not store.is_symlink() and store.is_dir() and any(store.rglob("*.json")):
                caps.add("word_source")
        except (ValueError, OSError):
            pass
    if has_store and state.get("user_id") and memory_config.enabled and state.get("memory_enabled", True):
        caps.add("memory")
    if llm_config.api_key.strip() and web_search_config.mcp_url.strip() and web_search_config.tool_name.strip():
        caps.add("web_search")

    catalog = state.get("kb_catalog") or []
    if state.get("kb_catalog") is not None:
        caps.add("catalog")
    if any(entry.get("kb_id") for entry in catalog):
        if minio_config.endpoint and minio_config.access_key and minio_config.secret_key:
            caps.add("image_source")
        if milvus_config.uri and any(entry.get("collection_name") and entry.get("document_count", 0) > 0 for entry in catalog):
            caps.add("collection")
            if embedding_config.model_path and Path(embedding_config.model_path).is_dir() and find_spec("FlagEmbedding"):
                caps.add("searchable")

    for ref in state.get("attachments") or []:
        if not ref.get("attachment_id"):
            continue
        caps.add("attachments")
        if ref.get("status") != "ready" or not ref.get("ir_path"):
            continue
        caps.update(("readable", "image_source"))
        if ref.get("source_path") and Path(ref["source_path"]).suffix.lower() in {".pptx", ".docx", ".xlsx"}:
            caps.add("template")
    return caps


def write_target(call: dict, state: AssistantState) -> Path | None:
    """与执行器共用默认名及后缀规则；无效参数交回原工具校验。"""
    name, args = call["name"], call.get("args") or {}
    output = args.get("output_name") or ""
    try:
        if name in {"write_file", "append_file", "edit_file", "artifact_edit"}:
            target = args.get("filename")
        elif name in CREATION_DEFAULTS:
            target = creation_name(name, output)
        elif name == "artifact_export":
            target = exported_name(args["source"], args["format"].lower().strip().lstrip("."), output)
        elif name == "template_fill":
            source = next((a.get("source_path") for a in state.get("attachments") or [] if a["attachment_id"] == args["attachment_id"]), None)
            target = filled_name(source, output) if source else output
        else:
            return None
        return Path(target) if target else None
    except (KeyError, ValueError, TypeError, AttributeError):
        return None


@dataclass(frozen=True)
class ToolPolicy:
    bindings: dict[str, frozenset[str]]
    has_store: bool

    def denials(self, state: AssistantState) -> dict[str, str]:
        caps = capabilities(state, has_store=self.has_store)
        active = active_skills(state.get("messages") or [])
        denied = {}
        for name, spec in TOOL_REGISTRY.items():
            if not caps.issuperset(spec.requires):
                denied[name] = f"当前环境或会话缺少 {name} 所需资源，请使用可用工具或说明限制。"
            elif spec.skill_only and active.isdisjoint(self.bindings[name]):
                choices = " 或 ".join(sorted(self.bindings[name]))
                denied[name] = f"使用 {name} 前需先单独调用 load_skill 加载 {choices}，等待成功后再调用。"
        for msg in current_turn_messages(state.get("messages") or []):
            if isinstance(msg, ToolMessage) and msg.name == "run_python" and rejected(msg):
                denied[msg.name] = f"用户已拒绝 {msg.name}，本轮停止该操作。"
        return denied

    def denial_reason(self, state: AssistantState, call: dict) -> str | None:
        reason = self.denials(state).get(call["name"])
        if reason:
            return reason
        target = write_target(call, state)
        if target is None:
            return None
        messages = state.get("messages") or []
        for previous, msg in turn_receipts(messages):
            if rejected(msg) and write_target(previous, state) == target:
                return f"用户已拒绝修改 {target}，本轮不要再次申请写入或换工具重试。"
        if call["name"] == "append_file":
            batch = next((m for m in reversed(messages) if isinstance(m, AIMessage)), None)
            if batch:
                return batch.response_metadata.get("duplicate_appends", {}).get(call.get("id"))
        return None
