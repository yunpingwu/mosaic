"""索引节点：按文档读取 chunks.jsonl，批量 embedding 后写入 Milvus。

不把 chunk 正文放进 LangGraph state；按 64 条一批写入，按 doc_id
先删后插，整个任务只 flush 一次。

图片在写入 Milvus 前上传 MinIO 并把 metadata 从本地 ``assets/...`` 改写成
``object_key/filename``（不拼直读 URL）。上传失败只降级该图，不阻断文本索引；
成功任务的临时目录随后会被 Web 侧删除，MinIO 是图片唯一持久化位置。

读取 chunks.jsonl 时校验字段、文档归属与重复 ID，单个文件失败不阻断同批其他文件。
"""

from __future__ import annotations

import asyncio
import json
from pathlib import Path
from typing import Any

from langchain_core.runnables.utils import gather_with_concurrency

from app.engine.config import knowledge_config
from app.engine.core import logger
from app.engine.infra import milvus_client
from app.engine.infra.rag import agenerate_embeddings
from app.engine.infra.rag.quota import ingestion_quota
from app.engine.ingestion.ir.chunks import read_chunks
from app.engine.ingestion.pipeline.state import IngestionState, overall_status
from app.engine.ingestion.utils import images, knowledge_store, table_assets

_INSERT_BATCH_SIZE = 64
_MAX_METADATA_BYTES = 65535


async def index(state: IngestionState) -> dict:
    chunk_paths = state.get("chunk_paths") or []
    collection = str(state.get("knowledge_collection") or "")
    results: list[dict[str, Any]] = []

    if not chunk_paths:
        return {
            "index_results": results,
            "status": overall_status(
                state.get("results") or [],
                state.get("chunk_results") or [],
            ),
        }

    if not collection:
        return {
            "index_results": [
                _failed(Path(path).parent.name, str(path), "", "未绑定知识库（kb_id 缺失）")
                for path in chunk_paths
            ],
            "status": "failed",
        }

    if not await _ensure_collection(collection):
        return {
            "index_results": [
                _failed(Path(path).parent.name, str(path), collection, "Milvus 集合初始化失败")
                for path in chunk_paths
            ],
            "status": "failed",
        }

    kb_id = str(state.get("kb_id") or "")
    pending: list[tuple[str, set[str], set[str]]] = []

    async def process(path: Path) -> dict:
        doc_id = path.parent.name
        try:
            count, image_keys, table_keys = await _index_file(path, collection, kb_id)
        except Exception as exc:
            logger.exception(f"索引失败: {path}: {exc}")
            return _failed(doc_id, str(path), collection, str(exc))
        pending.append((doc_id, image_keys, table_keys))
        return {
            "doc_id": doc_id,
            "status": "ok",
            "chunk_path": str(path),
            "collection": collection,
            "chunk_count": count,
            "indexed_count": count,
            "error": None,
        }

    results = await gather_with_concurrency(knowledge_config.concurrency, *(process(Path(path)) for path in chunk_paths))

    # 逐文档 flush 会反复等待同一集合。确认写入后才清理旧资产。
    if pending:
        try:
            await asyncio.to_thread(milvus_client.flush_collection, collection)
        except Exception as exc:
            logger.exception(f"Milvus 刷新失败: {collection}: {exc}")
            for result in results:
                if result["status"] == "ok":
                    result.update(status="failed", indexed_count=0, error=f"Milvus 刷新失败: {exc}")
            return {"index_results": results, "status": "failed"}
        for doc_id, image_keys, table_keys in pending:
            await _prune_assets(kb_id, doc_id, image_keys, table_keys)

    status = overall_status(
        state.get("results") or [],
        state.get("chunk_results") or [],
        results,
    )
    logger.info(f"index: {len(results)} 份文档, status={status}")
    return {"index_results": results, "status": status}


async def _ensure_collection(collection: str) -> bool:
    try:
        await asyncio.to_thread(knowledge_store.ensure_knowledge_collection, collection)
    except Exception as exc:
        logger.exception(f"Milvus 集合初始化失败: {collection}: {exc}")
        return False
    return True


async def _index_file(chunk_path: Path, collection: str, kb_id: str) -> tuple[int, set[str], set[str]]:
    chunks = await asyncio.to_thread(read_chunks, chunk_path)
    doc_id = chunk_path.parent.name
    # 表格是数据资产：先完整上传 MinIO，失败就让本文档索引失败，不写半套引用。
    table_keys = await _publish_tables(chunks, kb_id, doc_id)
    image_keys, images_ok = await _publish_images(chunks, chunk_path.parent, kb_id, doc_id)
    # 所有远程批次成功后再替换，避免限流或超时清空已有文档。
    texts = [str(chunk["embed_text"]) for chunk in chunks]
    with ingestion_quota():
        dense = (await agenerate_embeddings(texts))["dense"]
    rows = [_row(chunk, vector) for chunk, vector in zip(chunks, dense, strict=True)]
    indexed = await asyncio.to_thread(_replace_rows, collection, doc_id, rows)
    return indexed, image_keys if images_ok else set(), table_keys


async def _prune_assets(kb_id: str, doc_id: str, image_keys: set[str], table_keys: set[str]) -> None:
    if not kb_id:
        return
    for keys, prune in ((image_keys, images.prune_doc_images), (table_keys, table_assets.prune_doc_tables)):
        if not keys:
            continue
        try:
            await asyncio.to_thread(prune, kb_id, doc_id, keys)
        except Exception as exc:
            logger.warning(f"清理旧资产失败（不影响索引）: {doc_id}: {exc}")


def _replace_rows(collection: str, doc_id: str, rows: list[dict]) -> int:
    milvus_client.delete_by_expr(collection, f'doc_id == "{_escape_expr(doc_id)}"')
    indexed = 0
    for start in range(0, len(rows), _INSERT_BATCH_SIZE):
        batch = rows[start : start + _INSERT_BATCH_SIZE]
        count = milvus_client.batch_insert(collection, batch, flush=False)
        if count != len(batch):
            raise RuntimeError(f"Milvus 写入数量不匹配，预期 {len(batch)}，实际 {count}")
        indexed += count

    return indexed


async def _publish_tables(chunks: list[dict[str, Any]], kb_id: str, doc_id: str) -> set[str]:
    """把 table chunk 的完整内容上传 MinIO，并把 metadata.table 改成引用。

    表格正文不写 Milvus text（只写表注+table_id 引用），完整表在 MinIO JSON 里；
    这里任何一张表上传失败都抛出，避免 Milvus 出现指向不存在对象的引用。
    """
    table_chunks = [chunk for chunk in chunks if chunk.get("block_type") == "table"]
    if not table_chunks or not kb_id:
        return set()

    semaphore = asyncio.Semaphore(8)

    async def upload(chunk: dict[str, Any]) -> tuple[str, dict[str, str]]:
        async with semaphore:
            try:
                ref = await asyncio.to_thread(table_assets.upload_table, chunk, kb_id, doc_id)
            except Exception as exc:
                raise RuntimeError(f"表格上传失败: {chunk.get('chunk_id')}: {exc}") from exc
            return str(chunk["chunk_id"]), ref

    results = await asyncio.gather(*(upload(chunk) for chunk in table_chunks))
    refs = dict(results)
    keys: set[str] = set()
    for chunk in table_chunks:
        ref = refs[str(chunk["chunk_id"])]
        metadata = chunk.setdefault("metadata", {})
        table_meta = dict(metadata.get("table") or {})
        table_meta.pop("raw_html", None)
        table_meta.update(ref)
        metadata["table"] = table_meta
        keys.add(ref["object_key"])
    logger.info(f"表格发布完成: {doc_id} 上传 {len(keys)} 张")
    return keys


def _milvus_text(chunk: dict[str, Any]) -> str:
    """表格在 Milvus 的 text 只放表注与引用；完整表在 MinIO。"""
    if chunk.get("block_type") != "table":
        return str(chunk["text"])
    table = (chunk.get("metadata") or {}).get("table") or {}
    caption = str(table.get("caption") or "").strip()
    table_id = str(table.get("table_id") or "")
    marker = f"【表: {caption}】" if caption else "【表】"
    # 正常路径一定有 table_id；缺 kb_id 的异常路径回退完整表，避免静默丢数据。
    return f"{marker}\n[table_id: {table_id}]" if table_id else str(chunk["text"])


async def _publish_images(
    chunks: list[dict[str, Any]],
    doc_dir: Path,
    kb_id: str,
    doc_id: str,
) -> tuple[set[str], bool]:
    """把 chunk 引用的本地图片上传 MinIO，原地改写 metadata.images。

    返回 (保留的 object_key 集合, 是否全部成功)。未配置 kb_id 或没有图片时返回
    (set(), True)，不触发任何 MinIO 调用；单图失败标记 ``available: False``，
    保留 description 供检索侧只展示图注、不拼图片路径。
    """
    images_by_chunk = [
        (chunk, (chunk.get("metadata") or {}).get("images") or []) for chunk in chunks
    ]
    urls: dict[str, None] = {}
    for _, chunk_images in images_by_chunk:
        for image in chunk_images:
            url = str(image.get("url") or "")
            if url and not image.get("object_key"):
                urls.setdefault(url, None)
    if not urls or not kb_id:
        return set(), True

    semaphore = asyncio.Semaphore(8)

    async def upload(url: str) -> tuple[str, dict[str, str] | None, Exception | None]:
        async with semaphore:
            try:
                local_path = _resolve_asset(doc_dir, url)
                metadata = await asyncio.to_thread(
                    images.upload_kb_image, local_path, kb_id, doc_id
                )
                return url, metadata, None
            except Exception as exc:
                return url, None, exc

    results = await asyncio.gather(*(upload(url) for url in urls))
    uploaded = {url: (metadata, error) for url, metadata, error in results}
    keys: set[str] = set()
    all_ok = True

    for chunk, chunk_images in images_by_chunk:
        published: list[dict[str, Any]] = []
        for image in chunk_images:
            description = str(image.get("description") or "")
            if image.get("object_key"):
                # 已发布过的旧图：补上检索侧真正读取的 url（旧数据可能只有 object_key）
                object_key = str(image["object_key"])
                filename = str(image.get("filename") or Path(object_key).name)
                published.append(
                    {
                        **image,
                        "url": str(image.get("url") or images.build_kb_image_url(kb_id, doc_id, filename)),
                    }
                )
                keys.add(object_key)
                continue
            url = str(image.get("url") or "")
            metadata, error = uploaded.get(url, (None, None))
            if metadata is not None:
                filename = str(metadata.get("filename") or "")
                published_image = {**metadata, "description": description}
                if filename:
                    published_image.setdefault(
                        "url", images.build_kb_image_url(kb_id, doc_id, filename)
                    )
                published.append(published_image)
                keys.add(metadata["object_key"])
            else:
                all_ok = False
                published.append({"description": description, "available": False})
                if error is not None:
                    logger.warning(f"图片上传失败，已降级: {doc_id}/{url}: {error}")
        if chunk_images:
            chunk.setdefault("metadata", {})["images"] = published

    if all_ok:
        logger.info(f"图片发布完成: {doc_id} 上传 {len(keys)} 张")
    return keys, all_ok


def _resolve_asset(doc_dir: Path, url: str) -> Path:
    """把 metadata 里的本地相对路径限制在 doc 目录内，防止路径逃逸。"""
    root = doc_dir.resolve()
    candidate = (doc_dir / url).resolve()
    if candidate != root and root not in candidate.parents:
        raise ValueError(f"图片路径越界: {url}")
    if not candidate.is_file():
        raise FileNotFoundError(f"图片不存在: {url}")
    return candidate


def _row(chunk: dict[str, Any], dense: list[float]) -> dict[str, Any]:
    metadata = chunk.get("metadata") or {}
    page_start = chunk.get("page_start")
    page_end = chunk.get("page_end")
    return {
        "id": str(chunk["chunk_id"]),
        "text": _milvus_text(chunk),
        "embedding": dense,
        "doc_id": str(chunk.get("doc_id", "")),
        "source_type": str(metadata.get("source_type", ""))[:32],
        "block_type": str(chunk.get("block_type", ""))[:20],
        "heading_path": " > ".join(chunk.get("heading_path") or [])[:1024],
        "chunk_index": int(chunk.get("chunk_index", 0)),
        "total_chunks": int(chunk.get("total_chunks", 0)),
        "page_start": int(page_start) if page_start is not None else -1,
        "page_end": int(page_end) if page_end is not None else -1,
        "parent_chunk_id": str(chunk.get("parent_chunk_id") or ""),
        "metadata_json": _metadata_json(metadata),
    }


def _metadata_json(metadata: dict[str, Any]) -> str:
    slim = dict(metadata)
    table = slim.get("table")
    if isinstance(table, dict):
        slim["table"] = {key: value for key, value in table.items() if key != "raw_html"}
    encoded = json.dumps(slim, ensure_ascii=False)
    if len(encoded.encode()) > _MAX_METADATA_BYTES:
        slim = {
            key: value
            for key, value in slim.items()
            if key in {"strategy", "source_type", "parser", "images", "code", "merged_sections", "table"}
        }
        encoded = json.dumps(slim, ensure_ascii=False)
        if len(encoded.encode()) > _MAX_METADATA_BYTES:
            raise ValueError("图片或表格等元数据超过 Milvus 字段字节上限")
    return encoded


def _escape_expr(value: str) -> str:
    return value.replace("\\", "\\\\").replace('"', '\\"')


def _failed(doc_id: str, chunk_path: str, collection: str, error: str) -> dict[str, Any]:
    return {
        "doc_id": doc_id,
        "status": "failed",
        "chunk_path": chunk_path,
        "collection": collection,
        "chunk_count": 0,
        "indexed_count": 0,
        "error": error,
    }
