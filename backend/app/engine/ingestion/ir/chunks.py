"""读取并校验单份文档的 chunks.jsonl。"""

import json
from pathlib import Path
from typing import Any

_REQUIRED_FIELDS = ("chunk_id", "doc_id", "text", "embed_text")


def read_chunks(path: Path) -> list[dict[str, Any]]:
    with path.open(encoding="utf-8") as fh:
        chunks = [json.loads(line) for line in fh if line.strip()]
    if not chunks:
        raise ValueError("chunks.jsonl 为空")
    seen: set[str] = set()
    for index, chunk in enumerate(chunks):
        if not isinstance(chunk, dict) or not isinstance(chunk.get("metadata", {}), dict):
            raise ValueError(f"第 {index} 个 chunk 或 metadata 不是对象")
        missing = [field for field in _REQUIRED_FIELDS if not str(chunk.get(field) or "").strip()]
        if missing:
            raise ValueError(f"第 {index} 个 chunk 缺少字段: {', '.join(missing)}")
        if chunk["doc_id"] != path.parent.name:
            raise ValueError(f"第 {index} 个 chunk 的 doc_id 与文档目录不一致")
        chunk_id = str(chunk["chunk_id"])
        if chunk_id in seen:
            raise ValueError(f"chunk_id 重复: {chunk_id}")
        seen.add(chunk_id)
    return chunks
