"""精排后保留部分首轮候选。历史加权融合仅用于复现。"""

from __future__ import annotations

from app.engine.config import rerank_config
from app.engine.core import logger
from app.engine.infra.rag import arerank_scores


def rerank_texts(chunks: list[dict], *, heading: bool = False) -> list[str]:
    """提取片段文本（Milvus hit 的 entity.text）。"""
    texts = []
    for hit in chunks:
        entity = hit.get("entity") or hit
        body = (entity.get("text") or "").strip()
        path = (entity.get("heading_path") or "").strip() if heading else ""
        texts.append(f"{path[:256]}\n{body}" if path and not body.startswith(path) else body)
    return texts


def select_top_hits(chunks: list[dict], scores: list[float], top_k: int, keep: int) -> list[dict]:
    """保留首轮前 keep 条，精排补齐。原精排 Top K 内的入选项保持相对顺序，其余按首轮顺序追加。"""
    if top_k <= 0:
        return []
    unique = {}
    for hit, score in zip(chunks, scores, strict=True):
        key = (hit.get("_kb_id", hit.get("_scope")), hit["id"])
        if key not in unique:
            unique[key] = {**hit, "rerank_score": float(score)}
    candidates = list(unique)
    ranked = sorted(candidates, key=lambda key: unique[key]["rerank_score"], reverse=True)[:top_k]
    # 小窗口至少给精排第一名保留一个位置。
    reserved = candidates[: max(0, min(keep, top_k - 1))]
    selected = set(reserved)
    for key in ranked:
        if len(selected) >= top_k:
            break
        selected.add(key)
    ordered = [key for key in ranked if key in selected]
    ordered.extend(key for key in reserved if key not in ranked)
    return [unique[key] for key in ordered]


async def arerank_hits(query: str, hits: list[dict], top_k: int) -> list[dict]:
    """精排并按配置保留首阶段候选。"""
    if not hits:
        raise ValueError("无候选片段可精排")
    if not query:
        raise ValueError("精排查询为空")
    texts = rerank_texts(hits, heading=rerank_config.source_mode in ("heading", "source"))
    rerank_scores = await arerank_scores(query, texts)
    logger.info(
        f"精排完成：{len(hits)} 条候选 → TOP{top_k}，"
        f"rerank {min(rerank_scores):.3f}~{max(rerank_scores):.3f}"
    )
    return select_top_hits(hits, rerank_scores, top_k, rerank_config.keep_first)


def _fuse_and_truncate(
    chunks: list[dict],
    rerank_scores: list[float],
    rrf_scores: list[float],
    top_k: int,
    alpha: float,
) -> list[dict]:
    """精排分数与 RRF 分数加权融合 → 降序 → 截取 TOP-K。

    final = alpha * rerank(已 sigmoid 归一化) + (1-alpha) * minmax(rrf)
    alpha 越大越信任精排，越小越信任 RRF 融合序。
    """
    lo, hi = min(rrf_scores), max(rrf_scores)
    if hi == lo:  # 全等时用 0/1 占位，避免除零
        lo, hi = 0.0, 1.0
    fused = []
    for hit, rs, rr in zip(chunks, rerank_scores, rrf_scores, strict=True):
        item = dict(hit)  # 浅拷贝
        item["rerank_score"] = float(rs)
        item["rrf_score"] = float(rr)
        norm_rrf = (rr - lo) / (hi - lo)
        item["fusion_score"] = alpha * float(rs) + (1.0 - alpha) * norm_rrf
        fused.append(item)
    fused.sort(key=lambda h: h["fusion_score"], reverse=True)
    return fused[:top_k]


async def arerank_chunks_weighted(
    query: str,
    merged: list[dict],
    top_k: int,
    alpha: float,
) -> list[dict]:
    """异步加权融合精排：打分走硅基流动，再与 RRF 分数融合；merged 须为 ``rrf_merge`` 的产物。"""
    if not merged:
        raise ValueError("无候选片段可精排")
    if not query:
        raise ValueError("精排查询为空")

    hits = [entry["hit"] for entry in merged]
    rrf_scores = [float(entry["rrf_score"]) for entry in merged]
    texts = rerank_texts(hits)
    rerank_scores = await arerank_scores(query, texts)
    logger.info(
        f"Rerank+RRF 融合完成：{len(merged)} 条候选 → TOP{top_k}，"
        f"rerank {min(rerank_scores):.3f}~{max(rerank_scores):.3f}"
    )
    return _fuse_and_truncate(hits, rerank_scores, rrf_scores, top_k, alpha)
