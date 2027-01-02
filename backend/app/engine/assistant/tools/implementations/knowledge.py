"""知识库工具：目录、章节大纲与检索。

检索工具只认逻辑 ``kb_id`` / ``default_kb_id``，物理 collection 由 Web 注入的
``kb_catalog`` 解析；统一走「dense + sparse 混合召回 → 交叉编码精排」：
默认召回 40 条，跨库均分深度并按 RRF 合并，前 20 条精排，单库返回 5 条、跨库 10 条。模型永远看不到 collection 名。
"""

from __future__ import annotations

import asyncio
from typing import Annotated

from langgraph.prebuilt import InjectedState

from app.engine.assistant.search.rendering import build_artifact, format_hits
from app.engine.assistant.search.retrieval import MAX_CROSS_KB, retrieve
from app.engine.assistant.search.store import list_chapters as _list_chapters
from app.engine.assistant.tools.receipts import receipt_tool
from app.engine.core import logger
from app.engine.core.safety import wrap_untrusted
from app.engine.trace import mark_tool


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
        return None, f'（未指定有效的知识库；可用：{names}。请传 kb_id，或用 "all" 跨库检索）'
    if (entry.get("document_count") or 0) == 0:
        return entry, f"（知识库《{entry['name']}》还没有已入库文档；请提示用户先在知识库详情里上传资料）"
    return entry, None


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
        lines.append(f"{index}. 《{entry['name']}》{mark}：{entry.get('document_count') or 0} 份文档，kb_id={entry['kb_id']}")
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
    kb_id 缺省用默认库。目标覆盖全部库时先用 "all" 合并检索一次（最多 5 库），query 保留所有对象和指标。仅指定部分库时分别传对应 ID。
    一次调用已覆盖的库和问题无需并行重复搜索。
    chapter 传 knowledge_outline 返回的章名，按 heading_path 前缀过滤。
    返回带知识库名、章节位置与 chunk id 的片段；没有结果时换更具体的问法，不要原样重投。
    """
    catalog = [dict(entry) for entry in (kb_catalog or []) if entry.get("collection_name")]
    search_query = (query or requirement or "").strip()
    if not search_query:
        return "（未提供检索问句，请重试）", {}

    notice = ""
    if kb_id == "all":
        scopes = [entry for entry in catalog if (entry.get("document_count") or 0) > 0]
        if len(scopes) > MAX_CROSS_KB:
            scopes = scopes[:MAX_CROSS_KB]
            ids = "、".join(entry["kb_id"] for entry in scopes)
            notice = f"仅检索了 {ids}，未覆盖其余知识库。可通过 knowledge_list 确认目标库后单独查询。\n"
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
        hits = await retrieve(scopes, search_query, chapter)
    except Exception as exc:
        logger.warning(f"knowledge_search({query!r}, cross={cross_kb}) 失败: {exc}")
        # 交给图上的官方 ToolRetryMiddleware：先原地重试一次，耗尽后由它把说明文本回给模型
        raise RuntimeError(f"知识库检索失败: {type(exc).__name__}: {exc}") from exc

    # 送入模型前截断后的条数（补拉的代码块不计入，另由 meta.chunk_ids 体现）
    mark_tool(kept=len(hits))
    if not hits:
        return notice + "（未检索到相关片段，请把 query 补全为自包含问句或去掉章节限定）", {
            "type": "knowledge_search",
            "count": 0,
            "empty": True,
            "kb_ids": kb_ids,
        }

    mark_tool(chunk_ids=_hit_chunk_ids(hits))
    content = notice + format_hits(hits)
    single = not cross_kb
    return wrap_untrusted(content, "知识库"), build_artifact(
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
        chapters = await asyncio.to_thread(_list_chapters, entry["collection_name"])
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
