"""长期记忆的记录契约：Store JSONB 字段、默认值与旧记录兼容。

Store 是唯一事实源；这里只定义「value 里应该有什么」、内容校验以及跨层共用的
默认值，不负责读写。``normalize_memory`` 容忍早期只有 kind/content/source/
updated_at 的旧记录，避免索引与面板把老数据读坏。
"""

from __future__ import annotations

from datetime import UTC, datetime
from typing import Any

MEMORY_NAMESPACE = "memories"
MEMORY_KINDS = ("fact", "preference", "goal", "project", "procedure")
# 面板删除走软删除（archived），检索/注入只看 active
MEMORY_STATUSES = ("active", "archived")
MAX_CONTENT_CHARS = 1000


class MemoryValidationError(ValueError):
    """记忆内容/类型/状态不合法（调用方可按提示修正）。"""


def validate_memory(content: str, kind: str) -> tuple[str, str]:
    """校验并归一正文与类型；运行时写入与面板编辑共用同一口径。"""
    content = (content or "").strip()
    if not content:
        raise MemoryValidationError("记忆内容不能为空")
    if len(content) > MAX_CONTENT_CHARS:
        raise MemoryValidationError(f"单条记忆不能超过 {MAX_CONTENT_CHARS} 字符")
    if kind not in MEMORY_KINDS:
        raise MemoryValidationError(f"未知记忆类型: {kind!r}（可用 {', '.join(MEMORY_KINDS)}）")
    return content, kind


def now_iso() -> str:
    """统一带时区的 ISO 时间字符串；Store 的 JSONB 里只存这种格式。"""
    return datetime.now(UTC).isoformat(timespec="seconds")


def _iso(value: Any) -> str:
    if value is None:
        return ""
    if isinstance(value, datetime):
        return value.astimezone(UTC).isoformat(timespec="seconds")
    return str(value)


def normalize_memory(value: dict[str, Any] | None, *, key: str = "", updated_at: Any = None) -> dict[str, Any]:
    """把任意历史记录统一成当前 schema；缺字段补默认值，不改 content。"""
    raw = dict(value or {})
    updated = _iso(raw.get("updated_at") or updated_at)
    created = _iso(raw.get("created_at") or updated)
    kind = str(raw.get("kind") or "fact")
    if kind not in MEMORY_KINDS:
        kind = "fact"
    status = str(raw.get("status") or "active")
    # 旧版本曾预留 candidate/superseded 等状态，当前只有 active/archived
    if status not in MEMORY_STATUSES:
        status = "archived"
    try:
        importance = int(raw.get("importance", 3))
    except (TypeError, ValueError):
        importance = 3
    try:
        version = int(raw.get("version", 1))
    except (TypeError, ValueError):
        version = 1
    return {
        "memory_id": key,
        "kind": kind,
        "content": str(raw.get("content") or ""),
        "source": str(raw.get("source") or "explicit"),
        "status": status,
        "importance": max(1, min(importance, 5)),
        "project_id": raw.get("project_id"),
        "tags": list(raw.get("tags") or []),
        "created_at": created,
        "updated_at": updated,
        "version": max(1, version),
    }


def build_memory_record(
    *,
    content: str,
    kind: str,
    source: str = "explicit",
    status: str = "active",
    importance: int = 3,
    project_id: str | None = None,
    tags: list[str] | None = None,
    version: int = 1,
) -> dict[str, Any]:
    """构造一条新格式记录；调用方负责校验 content/kind。"""
    timestamp = now_iso()
    return {
        "kind": kind,
        "content": content,
        "source": source,
        "status": status,
        "importance": max(1, min(int(importance), 5)),
        "project_id": project_id,
        "tags": list(tags or []),
        "created_at": timestamp,
        "updated_at": timestamp,
        "version": max(1, int(version)),
    }


__all__ = [
    "MAX_CONTENT_CHARS",
    "MEMORY_KINDS",
    "MEMORY_NAMESPACE",
    "MEMORY_STATUSES",
    "MemoryValidationError",
    "build_memory_record",
    "normalize_memory",
    "now_iso",
    "validate_memory",
]
