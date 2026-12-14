"""精排：对首阶段混合召回候选做交叉编码打分并取 TOP-K。

当前线上链路是「单路 hybrid 召回 20 条 → 纯精排 → 5 条」：首阶段只负责找全候选，
精排分独立决定最终顺序（不再与 RRF/首阶段分数加权）。``arerank_chunks_weighted``
保留给 eval/rag 历史配置复现旧结果。
"""

from __future__ import annotations

from app.engine.core import logger
from app.engine.ml.reranker import arerank_scores


def _extract_texts(chunks: list[dict]) -> list[str]:
    """提取片段文本（Milvus hit 的 entity.text）。"""
    texts = []
    for hit in chunks:
        entity = hit.get("entity") or hit
        texts.append((entity.get("text") or "").strip())
    return texts


def _rank_and_truncate(chunks: list[dict], rerank_scores: list[float], top_k: int) -> list[dict]:
    """按精排分降序（稳定排序）截取 TOP-K，并挂上 rerank_score。"""
    ranked = []
    for hit, score in zip(chunks, rerank_scores, strict=True):
        item = dict(hit)
        item["rerank_score"] = float(score)
        ranked.append(item)
    ranked.sort(key=lambda h: h["rerank_score"], reverse=True)
    return ranked[:top_k]


async def arerank_hits(query: str, hits: list[dict], top_k: int) -> list[dict]:
    """纯精排：对首阶段召回候选打分并返回 TOP-K（首阶段分数只用于候选截断）。"""
    if not hits:
        raise ValueError("无候选片段可精排")
    if not query:
        raise ValueError("精排查询为空")
    texts = _extract_texts(hits)
    rerank_scores = await arerank_scores(query, texts)
    logger.info(
        f"精排完成：{len(hits)} 条候选 → TOP{top_k}，"
        f"rerank {min(rerank_scores):.3f}~{max(rerank_scores):.3f}"
    )
    return _rank_and_truncate(hits, rerank_scores, top_k)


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
    """异步加权融合精排：打分走动态攒批器，再与 RRF 分数融合；merged 须为 ``rrf_merge`` 的产物。"""
    if not merged:
        raise ValueError("无候选片段可精排")
    if not query:
        raise ValueError("精排查询为空")

    hits = [entry["hit"] for entry in merged]
    rrf_scores = [float(entry["rrf_score"]) for entry in merged]
    texts = _extract_texts(hits)
    rerank_scores = await arerank_scores(query, texts)
    logger.info(
        f"Rerank+RRF 融合完成：{len(merged)} 条候选 → TOP{top_k}，"
        f"rerank {min(rerank_scores):.3f}~{max(rerank_scores):.3f}"
    )
    return _fuse_and_truncate(hits, rerank_scores, rrf_scores, top_k, alpha)
