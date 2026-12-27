"""知识库工具：目录、章节大纲与检索。

检索工具只认逻辑 ``kb_id`` / ``default_kb_id``，物理 collection 由 Web 注入的
``kb_catalog`` 解析；统一走「dense + sparse 混合召回 → 交叉编码精排」：
单库召回 20 条精排取 5 条；跨库（``kb_id=\"all\"``）每库召回 10 条，RRF 合并后
取前 20 条送精排取 5 条。模型永远看不到 collection 名。
"""

from __future__ import annotations

import json
import re
from typing import Annotated

from langgraph.prebuilt import InjectedState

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
from app.engine.assistant.search.store import (
    list_chapters as _list_chapters,
)
from app.engine.assistant.tools.receipts import receipt_tool
from app.engine.config import rerank_config
from app.engine.core import logger
from app.engine.core.safety import wrap_untrusted
from app.engine.infra.rag import agenerate_embeddings
from app.engine.trace import astage, mark_tool

# 跨库时每个库的混合召回条数；合并后仍按 candidate_pool 截断再精排
_CROSS_KB_PER_KB_LIMIT = 10

# 正文内嵌的图片标记：切块时图片行被替换为「【图: 简介】」，此处按简介回绑 url
_FIGURE_MARK_PATTERN = re.compile(r"【图: (.*?)】")
# 旧数据 metadata.images 只有 object_key：kb/{kb_id}/{doc_id}/images/{filename}
_KB_IMAGE_OBJECT_KEY = re.compile(r"^kb/([^/]+)/([^/]+)/images/([^/]+)$")


def _image_url(image: dict) -> str:
    """优先取新数据里的 url；旧数据从 object_key 反推同一受保护路由。"""
    url = str(image.get("url") or "")
    if url:
        return url
    match = _KB_IMAGE_OBJECT_KEY.match(str(image.get("object_key") or ""))
    if match is None:
        return ""
    kb_id, doc_id, filename = match.groups()
    return f"/kb-images/{kb_id}/{doc_id}/{filename}"


def _collect_hit_images(hit: dict) -> dict[str, str]:
    """提取片段附带的图片映射：正文图标记的简介 → MinIO url。"""
    entity = hit.get("entity") or hit
    meta_raw = entity.get("metadata_json")
    if not meta_raw:
        return {}
    try:
        meta = json.loads(meta_raw)
    except (json.JSONDecodeError, TypeError):
        return {}
    url_by_desc: dict[str, str] = {}
    for img in meta.get("images", []) or []:
        url = _image_url(img)
        desc = (img.get("description") or "").strip()
        if not url or not desc or desc in url_by_desc:
            continue
        url_by_desc[desc] = url
    return url_by_desc


def _render_text_entity(entity: dict, url_by_desc: dict[str, str]) -> str:
    """把图片 url 回绑到正文的「【图: 简介】」标记处，输出可直接引用的 Markdown 图片。

    模型看到的是 ``![简介](url)``，决定引用时原样抄进回答即可被前端渲染；
    未匹配到 url（旧数据/元数据缺失）时保留原图标记，不编造地址。
    """
    text = (entity.get("text") or "").strip()
    if url_by_desc:
        def _replace(m: re.Match) -> str:
            desc = m.group(1).strip()
            url = url_by_desc.get(desc)
            return f"![{desc}]({url})" if url else m.group(0)

        text = _FIGURE_MARK_PATTERN.sub(_replace, text)
    return text


def _location_of(entity: dict) -> str:
    """片段位置：KB 用 heading_path；旧教材测试数据回退 chapter > section。"""
    heading = (entity.get("heading_path") or "").strip()
    if heading:
        return heading
    chapter = (entity.get("chapter") or "").strip()
    section = (entity.get("section") or "").strip()
    return " > ".join(x for x in (chapter, section) if x)


def _kb_label(hit: dict) -> str:
    """取命中片段所属知识库名（多库合并时由 knowledge_search 标注）。"""
    entity = hit.get("entity") or hit
    return str(hit.get("_kb_name") or entity.get("_kb_name") or "").strip()


def _short_citation_id(chunk_id: str) -> str:
    """回答里的引用标记用短 id：``ch_`` + sha1 前 8 位足够区分。

    真实 chunk id 是 ``ch_<sha1[:16]>``，整串抄进答案又长又容易抄错；测试/旧数据里的
    短 id（如 ``c1``）原样保留，不改变已有格式。
    """
    if chunk_id.startswith("ch_") and len(chunk_id) > 11:
        return chunk_id[:11]
    return chunk_id


def _snippet_of(entity: dict, limit: int = 240) -> str:
    """引用卡片的摘要：压平空白后截断，不把整段检索原文再复制一遍进 artifact。"""
    text = re.sub(r"\s+", " ", str(entity.get("text") or "")).strip()
    return text[:limit] + ("…" if len(text) > limit else "")


def _format_hits(chunks: list[dict]) -> str:
    """把 hit 列表格式化为编号片段；代码块拼回同一位置的正文片段末尾。

    多库检索时片段头带知识库名，模型与前端才能区分同名章节；单库检索也保留该字段，
    便于引用。物理 chunk id 仍在头里，供观测与 artifact 对齐。
    """
    parts: list[str] = []
    location_to_part: dict[tuple[str, str, str], int] = {}
    code_entities = []

    for hit in chunks:
        entity = hit.get("entity") or hit
        chunk_id = str(hit.get("id") or entity.get("id") or "")
        kb_label = _kb_label(hit)
        prefix = f"{kb_label}｜" if kb_label else ""
        # 代码块独立成段：先收集，待正文渲染完成后按其位置拼回
        position = (*doc_key(hit), _location_of(entity))
        if entity.get("block_type") == "code":
            code_entities.append((chunk_id, entity, prefix, position))
            continue
        location = _location_of(entity)
        citation_id = _short_citation_id(chunk_id)
        head = f"片段{len(parts) + 1}｜{prefix}{citation_id}｜" if chunk_id else f"片段{len(parts) + 1}｜{prefix}"
        text = _render_text_entity(entity, _collect_hit_images(hit))
        parts.append(f"[{head}{location or '未标注位置'}] {text}")
        # 记录该位置首个正文片段的索引，供后续代码块拼回定位
        location_to_part.setdefault(position, len(parts) - 1)

    for cid, entity, prefix, position in code_entities:
        location = _location_of(entity)
        code_text = (entity.get("text") or "").strip()
        if location and position in location_to_part:
            parts[location_to_part[position]] += "\n\n" + code_text
        else:
            citation_id = _short_citation_id(cid)
            head = f"代码｜{prefix}{citation_id}｜" if cid else f"代码｜{prefix}"
            parts.append(f"[{head}{location or '未标注位置'}] {code_text}")

    return "\n\n".join(parts)


def _build_artifact(
    kb_id: str | None,
    kb_name: str | None,
    query: str,
    chunks: list[dict],
    content: str,
    *,
    kb_ids: list[str] | None = None,
    kb_names: list[str] | None = None,
) -> dict:
    """组装 ToolMessage.artifact：原文与片段定位随消息落库，但不发给模型。

    发给模型的只有 ``content``（实测 ChatOpenAI 序列化请求时不带 artifact），历史降级把
    content 换成一行记录后，回显与审计仍能从这里的 ``content`` 取回原文。
    跨库检索时顶层带 ``kb_ids/kb_names``，每个 chunk 记录自己的来源。
    """
    records = []
    citations = []
    seen_citations: set[str] = set()
    for hit in chunks:
        entity = hit.get("entity") or hit
        chunk_id = str(hit.get("id") or entity.get("id") or "")
        citation_id = _short_citation_id(chunk_id)
        location = _location_of(entity)
        hit_kb_id = hit.get("_kb_id") or kb_id
        hit_kb_name = _kb_label(hit) or kb_name
        records.append(
            {
                "id": chunk_id,
                "citation_id": citation_id,
                "location": location,
                "block_type": entity.get("block_type") or "text",
                "kb_id": hit_kb_id,
                "kb_name": hit_kb_name,
            }
        )
        # 引用卡片随 artifact 落库：模型回答里的 [短 id] 由前端映射到这些条目；
        # 同一片段在多次检索/补拉中只保留一条，避免确认续跑后卡片重复
        if not citation_id or citation_id in seen_citations:
            continue
        seen_citations.add(citation_id)
        citations.append(
            {
                "id": citation_id,
                "chunk_id": chunk_id,
                "kind": "kb",
                **({"filename": hit["_filename"]} if hit.get("_filename") else {}),
                "kb_id": hit_kb_id,
                "kb_name": hit_kb_name,
                "doc_id": str(entity.get("doc_id") or ""),
                "location": location,
                "page_start": entity.get("page_start"),
                "page_end": entity.get("page_end"),
                "snippet": _snippet_of(entity),
            }
        )
    artifact = {
        "type": "knowledge_search",
        "count": len(records),
        "kb_id": kb_id,
        "kb_name": kb_name,
        "query": query,
        "chunks": records,
        "citations": citations,
        "content": content,
    }
    if kb_ids:
        artifact["kb_ids"] = kb_ids
    if kb_names:
        artifact["kb_names"] = kb_names
    return artifact


def _hit_chunk_ids(chunks: list[dict]) -> list[str]:
    """取本次检索最终返回的 chunk ID（保序、去重、跳过缺 ID 的条目）。

    写进本次工具步的 meta 后，请求级的 ``retrieved_chunk_ids`` 由它派生（去重保序），
    证据只落一处，不会出现「steps 里记了、请求级忘了记」的分家。
    """
    ids: dict[str, None] = {}
    for hit in chunks:
        entity = hit.get("entity") or hit
        chunk_id = hit.get("id") or entity.get("id")
        if chunk_id is not None:
            ids.setdefault(str(chunk_id), None)
    return list(ids)


# 召回后二次补拉代码块的上限（控制检索延迟与 prompt 体积）
_MAX_PULL_SECTIONS = 3        # 最多补拉前几个正文命中节
_MAX_CODES_PER_SECTION = 5   # 每节最多补拉的代码块条数
_MAX_CODE_CHARS = 2000        # 单个代码块超长时截断


def _enrich_hits_with_section_codes(collection_name: str, hits: list[dict]) -> list[dict]:
    """按命中片段所在 heading_path 补拉未出现的代码块；失败时原样返回 hits。"""
    if not hits:
        return hits

    # primary 召回已直接带出的代码块 id（补拉时跳过，避免重复拼接）
    seen_code_ids = {
        str(h.get("id"))
        for h in hits
        if (h.get("entity") or h).get("block_type") == "code"
    }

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
_MAX_CROSS_KB = 5


def _resolve_scope(
    kb_id: str | None,
    catalog: list[dict],
    default_kb_id: str | None,
) -> tuple[dict | None, str | None]:
    """把逻辑 kb_id 解析成目录项；缺省用默认库，单库目录时自动选中。

    返回 ``(entry, error_text)``；error_text 是给模型的可自愈提示，不抛异常。
    """
    if not catalog:
        return None, "（当前账号还没有知识库；请先在知识库页创建并上传资料）"
    target = kb_id or default_kb_id
    if target is None and len(catalog) == 1:
        target = catalog[0]["kb_id"]
    entry = next((item for item in catalog if item["kb_id"] == target), None)
    if entry is None:
        names = "、".join(f"《{item['name']}》" for item in catalog)
        return None, f"（未指定有效的知识库；可用：{names}。请传 kb_id，或用 \"all\" 跨库检索）"
    if (entry.get("document_count") or 0) == 0:
        return entry, f"（知识库《{entry['name']}》还没有已入库文档；请提示用户先在知识库详情里上传资料）"
    return entry, None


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


@receipt_tool
async def knowledge_list(
    kb_catalog: Annotated[list[dict] | None, InjectedState("kb_catalog")] = None,
    default_kb_id: Annotated[str | None, InjectedState("default_kb_id")] = None,
) -> tuple[str, dict]:
    """列出当前用户可访问的知识库；需要选库或确认范围时先调用它。

    返回每个库的名称、kb_id、已入库文档数与默认标记。检索时把 kb_id 传给
    ``knowledge_search``；不传则用默认库，传 "all" 跨库检索。
    """
    catalog = [entry for entry in (kb_catalog or []) if entry.get("kb_id")]
    if not catalog:
        return "（当前账号还没有知识库；请先在知识库页创建并上传资料）", {"type": "knowledge_list", "empty": True, "count": 0}
    lines: list[str] = []
    for index, entry in enumerate(catalog, start=1):
        mark = "【默认】" if entry["kb_id"] == default_kb_id else ""
        lines.append(
            f"{index}. 《{entry['name']}》{mark}："
            f"{entry.get('document_count') or 0} 份文档，kb_id={entry['kb_id']}"
        )
    return wrap_untrusted("\n".join(lines), "知识库目录"), {"type": "knowledge_list", "count": len(catalog)}


@receipt_tool
async def knowledge_search(
    query: str | None = None,
    kb_id: str | None = None,
    chapter: str | None = None,
    kb_catalog: Annotated[list[dict] | None, InjectedState("kb_catalog")] = None,
    default_kb_id: Annotated[str | None, InjectedState("default_kb_id")] = None,
    requirement: Annotated[str | None, InjectedState("requirement")] = None,
) -> tuple[str, dict]:
    """检索当前用户的知识库，取回答/整理资料所需的片段。

    query 必须自包含（把「它」「这一章」结合上文补全），缺省回退本轮原问题。
    kb_id 缺省用默认库；传 "all" 跨库检索（最多 5 个库，先各自召回再 RRF 合并）。
    chapter 传 knowledge_outline 返回的章名，按 heading_path 前缀过滤。
    返回带知识库名、章节位置与 chunk id 的片段；没有结果时换更具体的问法，不要原样重投。
    """
    catalog = [dict(entry) for entry in (kb_catalog or []) if entry.get("collection_name")]
    search_query = (query or requirement or "").strip()
    if not search_query:
        return "（未提供检索问句，请重试）", {}

    if kb_id == "all":
        scopes = [
            entry for entry in catalog if (entry.get("document_count") or 0) > 0
        ][:_MAX_CROSS_KB]
        if not scopes:
            return "（所有知识库都还没有已入库文档；请提示用户先上传资料）", {}
    else:
        entry, error = _resolve_scope(kb_id, catalog, default_kb_id)
        if error:
            return error, {}
        scopes = [entry]  # type: ignore[list-item]

    kb_ids = [entry["kb_id"] for entry in scopes]
    kb_names = [entry["name"] for entry in scopes]
    cross_kb = len(scopes) > 1
    mark_tool(kb_ids=kb_ids, query=search_query, cross_kb=cross_kb)
    logger.info(f"knowledge_search({','.join(kb_names)}, {search_query!r}, cross={cross_kb})")

    try:
        if cross_kb:
            # 跨库：每库混合召回 10 条 → 节内代码补拉 → RRF 合并 → 截断到候选池送精排
            scope_hits: list[tuple[dict, list[dict]]] = []
            dense = (await agenerate_embeddings([search_query]))["dense"][0]
            for entry in scopes:
                collection_name = entry["collection_name"]
                chunks = await search_hybrid_in_collection(
                    collection_name,
                    dense,
                    search_query,
                    limit=_CROSS_KB_PER_KB_LIMIT,
                    expr=heading_path_expr(chapter),
                    output_fields=KB_SEARCH_OUTPUT_FIELDS,
                )
                chunks = _enrich_hits_with_section_codes(collection_name, chunks)
                scope_hits.append(
                    (entry, [{**hit, "_kb_id": entry["kb_id"], "_kb_name": entry["name"]} for hit in chunks])
                )
            merged = _rrf_merge_multi(scope_hits)
            candidates = [item["hit"] for item in merged[: rerank_config.candidate_pool]]
        else:
            # 单库：dense + sparse 混合召回候选池（20 条）→ 精排取 top_k（5 条）→ 节内代码补拉
            entry = scopes[0]
            collection_name = entry["collection_name"]
            chunks = await search_by_query_in_collection(
                collection_name,
                search_query,
                limit=rerank_config.candidate_pool,
                expr=heading_path_expr(chapter),
                output_fields=KB_SEARCH_OUTPUT_FIELDS,
            )
            candidates = [
                {**hit, "_kb_id": entry["kb_id"], "_kb_name": entry["name"]} for hit in chunks
            ]

        mark_tool(recall=len(candidates))
        if candidates:
            try:
                async with astage("rerank_ms"):
                    hits = await arerank_hits(search_query, candidates, rerank_config.top_k)
            except Exception as exc:  # 精排降级：回退首阶段顺序，不阻断检索
                logger.warning(f"检索精排失败，回退首阶段 TOP{rerank_config.top_k}：{exc}")
                hits = candidates[: rerank_config.top_k]
        else:
            hits = []
        sources = await lookup_sources(hits)
        if rerank_config.source_mode in ("local", "source"):
            hits = order_sources(search_query, hits, sources)
        if not cross_kb:
            hits = _enrich_hits_with_section_codes(collection_name, hits)
            hits = [{**hit, "_kb_id": entry["kb_id"], "_kb_name": entry["name"]} for hit in hits]
    except Exception as exc:
        logger.warning(f"knowledge_search({query!r}, cross={cross_kb}) 失败: {exc}")
        # 交给图上的官方 ToolRetryMiddleware：先原地重试一次，耗尽后由它把说明文本回给模型
        raise RuntimeError(f"知识库检索失败: {type(exc).__name__}: {exc}") from exc

    # 送入模型前截断后的条数（补拉的代码块不计入，另由 meta.chunk_ids 体现）
    mark_tool(kept=len(hits))
    if not hits:
        return "（未检索到相关片段，请把 query 补全为自包含问句或去掉章节限定）", {
            "type": "knowledge_search", "count": 0, "empty": True, "kb_ids": kb_ids,
        }

    mark_tool(chunk_ids=_hit_chunk_ids(hits))
    hits = [{**hit, "_filename": sources.get(doc_key(hit))} for hit in hits]
    content = _format_hits(hits)
    single = not cross_kb
    return wrap_untrusted(content, "知识库"), _build_artifact(
        scopes[0]["kb_id"] if single else None,
        scopes[0]["name"] if single else None,
        search_query,
        hits,
        content,
        kb_ids=kb_ids,
        kb_names=kb_names,
    )


@receipt_tool
async def knowledge_outline(
    kb_id: str | None = None,
    kb_catalog: Annotated[list[dict] | None, InjectedState("kb_catalog")] = None,
    default_kb_id: Annotated[str | None, InjectedState("default_kb_id")] = None,
) -> tuple[str, dict]:
    """列出知识库「章 → 节」结构，供目录查询或按章规划检索范围。

    单个知识点问答应直接调用 knowledge_search；chapter 过滤参数必须使用本工具返回的原文。
    """
    catalog = [dict(entry) for entry in (kb_catalog or []) if entry.get("collection_name")]
    entry, error = _resolve_scope(kb_id, catalog, default_kb_id)
    if error:
        return error, {}
    try:
        chapters = _list_chapters(entry["collection_name"])
    except Exception as exc:
        # 章节聚合依赖 Milvus：不可用时交给图上的官方 ToolRetryMiddleware 出说明文本
        logger.warning(f"knowledge_outline({entry['name']}) 失败: {exc}")
        raise RuntimeError(f"章节结构查询失败: {type(exc).__name__}: {exc}") from exc
    if not chapters:
        return f"（《{entry['name']}》未查到章节结构，可能知识库尚未解析入库）", {"type": "knowledge_outline", "empty": True, "count": 0}

    lines: list[str] = [f"《{entry['name']}》"]
    for item in chapters:
        chapter = item["chapter"]
        sections = item.get("sections") or []
        lines.append(f"- {chapter}" + (f"（{'、'.join(sections)}）" if sections else ""))
    logger.info(f"knowledge_outline({entry['name']}): 共 {len(chapters)} 章")
    # 章节名来自 PDF 解析产物（不可信文本），与检索片段同规格包边界
    return wrap_untrusted("\n".join(lines), "章节"), {"type": "knowledge_outline", "count": len(chapters), "kb_id": entry["kb_id"]}


