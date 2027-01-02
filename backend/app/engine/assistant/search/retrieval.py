"""线上和评测共享候选召回。线上允许精排降级，离线保留严格失败语义。"""

import asyncio
from itertools import batched

from app.engine.assistant.search.dense import (
    heading_path_expr,
    search_by_query_in_collection,
    search_hybrid_in_collection,
)
from app.engine.assistant.search.rerank import arerank_hits
from app.engine.assistant.search.sources import doc_key, lookup_sources, order_sources
from app.engine.assistant.search.store import (
    KB_SEARCH_OUTPUT_FIELDS,
    query_heading_codes,
)
from app.engine.config import rerank_config
from app.engine.core import logger
from app.engine.infra.rag import agenerate_embeddings
from app.engine.trace import astage, mark_tool

# 召回后二次补拉代码块的上限（控制检索延迟与 prompt 体积）
_MAX_PULL_SECTIONS = 3  # 最多补拉前几个正文命中节
_MAX_CODES_PER_SECTION = 5  # 每节最多补拉的代码块条数
_MAX_CODE_CHARS = 2000  # 单个代码块超长时截断


def _enrich_hits_with_section_codes(collection_name: str, hits: list[dict]) -> list[dict]:
    """按命中片段所在 heading_path 补拉未出现的代码块；失败时原样返回 hits。"""
    if not hits:
        return hits

    # primary 召回已直接带出的代码块 id（补拉时跳过，避免重复拼接）
    seen_code_ids = {str(h.get("id")) for h in hits if (h.get("entity") or h).get("block_type") == "code"}

    headings = {}
    for hit in hits:
        entity = hit.get("entity") or hit
        doc = doc_key(hit)[1]
        heading = (entity.get("heading_path") or "").strip()
        if entity.get("block_type") != "code" and doc and heading:
            headings[doc, heading] = hit.get("_kb_id")
            if len(headings) == _MAX_PULL_SECTIONS:
                break

    extra: list[dict] = []
    for (doc, heading), kb_id in headings.items():
        try:
            rows = query_heading_codes(collection_name, heading, doc, _MAX_CODES_PER_SECTION)
        except Exception as exc:
            logger.warning(f"二次补拉代码块失败({heading})，跳过: {exc}")
            continue
        for row in rows:
            if row.get("doc_id") != doc or row.get("heading_path") != heading:
                continue
            row_id = str(row.get("id") or "")
            if not row_id or row_id in seen_code_ids:
                continue
            text = (row.get("text") or "").strip()
            if not text:
                continue
            if len(text) > _MAX_CODE_CHARS:
                text = text[:_MAX_CODE_CHARS] + "\n# …（代码过长，已截断）"
            seen_code_ids.add(row_id)
            extra.append(
                {
                    "id": row_id,
                    "_kb_id": kb_id,
                    "entity": {
                        "text": text,
                        "doc_id": doc,
                        "page_start": row.get("page_start"),
                        "page_end": row.get("page_end"),
                        "heading_path": heading,
                        "block_type": "code",
                    },
                }
            )

    if extra:
        logger.info(f"二次补拉代码块: {len(headings)} 节 → 补 {len(extra)} 个代码块")
    return hits + extra


# 跨库检索最多 fan-out 的库数：超过时让模型先缩小范围，避免一次打爆 Milvus 与上下文
MAX_CROSS_KB = 5


def _rrf_merge_multi(scope_hits: list[tuple[dict, list[dict]]], k: int = 10) -> list[dict]:
    """跨库 RRF：按「kb_id + chunk id」去重，保留每条的来源知识库。"""
    scores: dict[str, dict] = {}
    for entry, hits in scope_hits:
        for rank, hit in enumerate(hits, start=1):
            tagged = {**hit, "_kb_id": entry["kb_id"], "_kb_name": entry["name"]}
            key = f"{entry['kb_id']}:{hit.get('id')}"
            item = scores.setdefault(key, {"rrf_score": 0.0, "hit": tagged})
            item["rrf_score"] += 1.0 / (k + rank)
    return sorted(scores.values(), key=lambda item: item["rrf_score"], reverse=True)


async def recall(scopes: list[dict], query: str, *, chapter: str | None = None, dense=None) -> list[dict]:
    """按目录顺序合并，同次查询只编码一次，评测可直接传入已批量编码的向量。"""
    depth, _, _ = rerank_config.limits(len(scopes))
    options = dict(limit=depth, expr=heading_path_expr(chapter), output_fields=KB_SEARCH_OUTPUT_FIELDS)
    if len(scopes) == 1:
        entry = scopes[0]
        collection = entry["collection_name"]
        if dense is None:
            hits = await search_by_query_in_collection(collection, query, **options)
        else:
            hits = await search_hybrid_in_collection(collection, dense, query, **options)
        return [dict(hit, _kb_id=entry["kb_id"], _kb_name=entry["name"]) for hit in hits[: rerank_config.retrieval_pool]]

    if dense is None:
        dense = (await agenerate_embeddings([query]))["dense"][0]

    async def per_library(entry):
        collection = entry["collection_name"]
        hits = await search_hybrid_in_collection(collection, dense, query, **options)
        return entry, await asyncio.to_thread(_enrich_hits_with_section_codes, collection, hits)

    groups = []
    # 控制单次调用的并行度，失败时等同批查询结束再交给外层重试。
    for batch in batched(scopes, 2, strict=False):
        results = await asyncio.gather(*(per_library(entry) for entry in batch), return_exceptions=True)
        for result in results:
            if isinstance(result, BaseException):
                raise result
            groups.append(result)
    merged = _rrf_merge_multi(groups)
    return [item["hit"] for item in merged[: rerank_config.retrieval_pool]]


async def retrieve(scopes: list[dict], query: str, chapter: str | None) -> list[dict]:
    recalled = await recall(scopes, query, chapter=chapter)
    _, pool, top_k = rerank_config.limits(len(scopes))
    candidates = recalled[:pool]
    mark_tool(recall=len(recalled), rerank_candidates=len(candidates))
    if not candidates:
        return []
    try:
        async with astage("rerank_ms"):
            hits = await arerank_hits(query, candidates, top_k)
    except Exception as exc:
        logger.warning(f"检索精排失败，回退首阶段 TOP{top_k}：{exc}")
        hits = candidates[:top_k]
    sources = await lookup_sources(hits)
    if rerank_config.source_mode in ("local", "source"):
        hits = order_sources(query, hits, sources)
    if len(scopes) == 1:
        entry = scopes[0]
        hits = await asyncio.to_thread(_enrich_hits_with_section_codes, entry["collection_name"], hits)
        hits = [dict(hit, _kb_id=entry["kb_id"], _kb_name=entry["name"]) for hit in hits]
    return [dict(hit, _filename=sources.get(doc_key(hit))) for hit in hits]
