"""将本轮回执投影为有长度上限的完成检查输入，不修改原消息。"""

import json

from langchain_core.messages import ToolMessage

from app.engine.assistant.turns.results import artifact_refs_from_tool
from app.engine.core.tool_outcome import tool_outcome


def _evidence(artifact: dict) -> dict:
    data = artifact.get("verification")
    if not isinstance(data, dict):
        return {}
    return {k: data[k] for k in ("checks", "issues", "summary", "python_output", "truncated") if k in data}


def _project(tool: ToolMessage, latest: dict, answer: str) -> dict:
    artifact = tool.artifact if isinstance(tool.artifact, dict) else {}
    files = [ref["rel_path"] for ref in artifact_refs_from_tool(tool)]
    batch = artifact.get("type") == "artifacts"
    items = artifact.get("items") if batch else [artifact]
    stale = set()
    per_file = {}
    for item in items if isinstance(items, list) else []:
        if not isinstance(item, dict) or not (path := item.get("rel_path")):
            continue
        # 倒序读取，同路径只比较可比的版本标识。旧版本不补写另一种标识。
        versions = {(path, k): item[k] for k in ("sha256", "revision") if item.get(k)}
        if any(key in latest and latest[key] != value for key, value in versions.items()):
            stale.add(path)
            continue
        latest.update(versions)
        if batch and path in files and (evidence := _evidence(item)):
            per_file[path] = evidence

    entry = {
        "tool": tool.name,
        "status": tool.status,
        "outcome": tool_outcome(tool),
        "files": [path for path in files if path not in stale],
        "result": tool.text[:500],
        "truncated": len(tool.text) > 500 or bool(artifact.get("truncated") or artifact.get("offloaded")),
    }
    # 片段正文常被截断，仍需保留该次实际返回的引用 ID 以核对出处。
    if tool.name == "knowledge_search":
        ids = [c["id"] for c in artifact.get("citations") or [] if isinstance(c, dict) and c.get("id")]
        if ids:
            entry["citation_ids"] = ids
            evidence = {ref["id"]: str(ref["snippet"])[:200] for ref in artifact["citations"]
                        if isinstance(ref, dict) and ref.get("id") and ref.get("snippet") and f"[{ref['id']}]" in answer}
            if evidence:
                entry["cited_excerpts"] = evidence
    if stale:
        # 原始正文和 Python 日志属于整次执行，不能归因给未变化的文件。
        entry["superseded_files"] = [path for path in files if path in stale]
        entry["result"] = "部分文件版本已更新" if entry["files"] else "文件版本已更新"
        entry["truncated"] = True
    elif evidence := _evidence(artifact):
        entry["verification"] = evidence
    if per_file:
        entry["file_verification"] = per_file
    return entry


def build_completion_receipts(tools: list[ToolMessage], max_chars: int, *, answer: str = "") -> list[dict]:
    """max_chars 是除 JSON 外层和空列表外的可用字符数。优先保留问题和核对证据。"""
    if max_chars <= 0:
        return []
    latest = {}
    entries = [_project(tool, latest, answer) for tool in reversed(tools)]

    def priority(index):
        entry = entries[index]
        evidence = [entry.get("verification", {}), *entry.get("file_verification", {}).values()]
        return (
            any(v.get("issues") for v in evidence),
            entry["outcome"] in {"partial", "unknown", "rejected", "cancelled"},
            bool(entry.get("cited_excerpts")) or any(evidence),
            bool(entry["files"]),
        )

    selected = []
    for index in sorted(range(len(entries)), key=priority, reverse=True):
        size = len(json.dumps(entries[index], ensure_ascii=False)) + (2 if selected else 0)
        if size <= max_chars:
            selected.append(index)
            max_chars -= size
    return [entries[i] for i in sorted(selected, reverse=True)]
