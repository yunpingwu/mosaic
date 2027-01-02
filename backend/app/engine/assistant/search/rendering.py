"""把已排序的知识库片段渲染为模型正文和可回放的引用。"""

import json
import re

from app.engine.assistant.search.sources import doc_key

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


def format_hits(chunks: list[dict]) -> str:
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


def build_artifact(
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
