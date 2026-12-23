"""按单次模型调用估算输入构成。只保存计数，不保存第二份提示词、工具定义或代码。"""

import json
from collections import Counter
from typing import Any

from app.engine.core.message_sources import SUMMARY_SOURCE, TURN_INSTRUCTION_SOURCE
from app.engine.trace.payload import _content_text


def _json(value: Any) -> str:
    return json.dumps(value, ensure_ascii=False, separators=(",", ":"), default=str)


def _estimate(text: str) -> int:
    # 离线粗估：约 3.5 个 UTF-8 字节/token。避免下载词表或在同步回调中调用外部服务。
    return (2 * len(text.encode("utf-8", errors="replace")) + 6) // 7


def _source(message: Any) -> str | None:
    return (getattr(message, "additional_kwargs", None) or {}).get("lc_source")


def measure(messages: list, params: dict, prompts: list[str] | None = None) -> dict:
    """以模型回调的最终消息和已绑定工具为准。按工具的明细是分项的子集，不重复累加。"""
    parts = Counter()
    by_tool: dict[str, Counter] = {}

    def add_tool(section: str, name: str, text: str):
        tokens = _estimate(text)
        parts[section] += tokens
        by_tool.setdefault(name, Counter())[section] += tokens

    schemas = params.get("tools") or params.get("functions") or []
    for schema in schemas:
        function = schema.get("function", schema) if isinstance(schema, dict) else {}
        name = function.get("name") or "unknown"
        add_tool("schemas", name, _json(schema))

    last_user = next(
        (i for i in reversed(range(len(messages))) if getattr(messages[i], "type", "") == "human" and _source(messages[i]) != SUMMARY_SOURCE),
        -1,
    )
    for i, msg in enumerate(messages):
        role = getattr(msg, "type", "")
        source = _source(msg)
        text = _content_text(getattr(msg, "content", ""))
        prefix = "history" if i < last_user else "current"
        if source == SUMMARY_SOURCE:
            parts["summary"] += _estimate(text)
        elif source == TURN_INSTRUCTION_SOURCE:
            parts["instruction"] += _estimate(text)
        elif role == "system":
            base, sep, index = text.partition("\n\n# 可用技能\n")
            parts["system"] += _estimate(base)
            if sep:
                parts["skill_index"] += _estimate(sep + index)
        elif role == "tool":
            name = getattr(msg, "name", None) or "unknown"
            add_tool("skill_body" if name == "load_skill" else f"{prefix}_results", name, text)
        elif role == "ai":
            parts[f"{prefix}_ai"] += _estimate(text)
            calls = getattr(msg, "tool_calls", None) or (getattr(msg, "additional_kwargs", {}) or {}).get("tool_calls", [])
            for call in calls:
                function = call.get("function", call)
                add_tool(f"{prefix}_calls", function.get("name") or "unknown", _json(call))
        elif role == "human":
            parts[f"{prefix}_user"] += _estimate(text)
        else:
            parts["other"] += _estimate(text)
    if messages:
        parts["framing"] = 3 * len(messages) + 3
    if prompts:
        parts["prompt"] = sum(_estimate(prompt) for prompt in prompts)
    return {
        "method": "utf8_3.5_v1",
        "message_count": len(messages),
        "tool_count": len(schemas),
        "estimated_tokens": sum(parts.values()),
        "parts": dict(parts),
        "by_tool": {name: dict(counts) for name, counts in by_tool.items()},
    }
