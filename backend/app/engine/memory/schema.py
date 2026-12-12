"""长期记忆的记录契约：Store JSONB 字段、默认值与旧数据兼容。

Store 是唯一事实源；这里只定义「value 里应该有什么」以及跨层共用的默认值，
不负责读写。``normalize_memory`` 必须容忍 M1 的旧记录（只有 kind/content/source/
updated_at），否则索引与面板会把老用户的数据读坏。
"""

from __future__ import annotations

from datetime import UTC, datetime
from typing import Any

MEMORY_NAMESPACE = "memories"
EPISODE_NAMESPACE = "episodes"
SETTINGS_NAMESPACE = "memory_settings"
JOBS_NAMESPACE = "memory_jobs"

# 语义/程序/项目/进度记忆的 kind；progress 暂由 Web 确定性写入预留
MEMORY_KINDS = ("fact", "preference", "goal", "project", "procedure", "progress")
# 模型能显式写入的 kind：进度属于业务事实，不由模型自由编造
MODEL_WRITABLE_KINDS = ("fact", "preference", "goal", "project", "procedure")
MEMORY_STATUSES = ("active", "candidate", "superseded", "archived")
VISIBLE_STATUSES = frozenset({"active", "candidate"})
MAX_CONTENT_CHARS = 1000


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
    """把 M1/M2 记录统一成当前 schema；缺字段补默认值，不改 content。"""
    raw = dict(value or {})
    updated = _iso(raw.get("updated_at") or updated_at)
    created = _iso(raw.get("created_at") or updated)
    try:
        confidence = float(raw.get("confidence", 1.0))
    except (TypeError, ValueError):
        confidence = 1.0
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
        "schema_version": int(raw.get("schema_version") or 1),
        "kind": str(raw.get("kind") or "fact"),
        "content": str(raw.get("content") or ""),
        "source": str(raw.get("source") or "explicit"),
        "confidence": confidence,
        "status": str(raw.get("status") or "active"),
        "importance": importance,
        "project_id": raw.get("project_id"),
        "tags": list(raw.get("tags") or []),
        "session_id": raw.get("session_id"),
        "created_at": created,
        "updated_at": updated,
        "last_used_at": raw.get("last_used_at"),
        "expires_at": raw.get("expires_at"),
        "supersedes": raw.get("supersedes"),
        "version": version,
    }


def normalize_episode(value: dict[str, Any] | None, *, key: str = "", updated_at: Any = None) -> dict[str, Any]:
    """情节记忆与语义记忆共用 ``content`` 索引字段，其余字段单独归一。"""
    raw = dict(value or {})
    updated = _iso(raw.get("updated_at") or updated_at)
    return {
        "memory_id": key,
        "schema_version": int(raw.get("schema_version") or 1),
        "content": str(raw.get("content") or raw.get("summary") or ""),
        "summary": str(raw.get("summary") or raw.get("content") or ""),
        "session_id": raw.get("session_id"),
        "project_id": raw.get("project_id"),
        "topics": list(raw.get("topics") or []),
        "decisions": list(raw.get("decisions") or []),
        "artifacts": list(raw.get("artifacts") or []),
        "open_threads": list(raw.get("open_threads") or []),
        "up_to_message_id": raw.get("up_to_message_id"),
        "confidence": float(raw.get("confidence", 1.0) or 0.0),
        "status": str(raw.get("status") or "active"),
        "created_at": _iso(raw.get("created_at") or updated),
        "updated_at": updated,
        "expires_at": raw.get("expires_at"),
    }


def build_memory_record(
    *,
    content: str,
    kind: str,
    source: str = "explicit",
    confidence: float = 1.0,
    status: str = "active",
    importance: int = 3,
    project_id: str | None = None,
    tags: list[str] | None = None,
    session_id: str | None = None,
    supersedes: str | None = None,
    version: int = 1,
) -> dict[str, Any]:
    """构造一条新格式记录；调用方负责校验 content/kind。"""
    timestamp = now_iso()
    return {
        "schema_version": 2,
        "kind": kind,
        "content": content,
        "source": source,
        "confidence": max(0.0, min(float(confidence), 1.0)),
        "status": status,
        "importance": max(1, min(int(importance), 5)),
        "project_id": project_id,
        "tags": list(tags or []),
        "session_id": session_id,
        "created_at": timestamp,
        "updated_at": timestamp,
        "last_used_at": None,
        "expires_at": None,
        "supersedes": supersedes,
        "version": max(1, int(version)),
    }


__all__ = [
    "EPISODE_NAMESPACE",
    "JOBS_NAMESPACE",
    "MAX_CONTENT_CHARS",
    "MEMORY_KINDS",
    "MEMORY_NAMESPACE",
    "MEMORY_STATUSES",
    "MODEL_WRITABLE_KINDS",
    "SETTINGS_NAMESPACE",
    "VISIBLE_STATUSES",
    "build_memory_record",
    "normalize_episode",
    "normalize_memory",
    "now_iso",
]
