"""按候选文档原顺序返回精排分数。"""

import math

from app.engine.config import rerank_config

from .client import arequest_rows


async def arerank_scores(query: str, texts: list[str]) -> list[float]:
    if not query or not texts:
        raise ValueError("精排查询和候选不能为空")
    payload = {"model": rerank_config.model_name, "query": query, "documents": texts, "top_n": len(texts)}
    rows = await arequest_rows("rerank", payload)
    scores = [float(row["relevance_score"]) for row in rows]
    if not all(map(math.isfinite, scores)):
        raise ValueError("硅基流动返回的精排分数异常")
    return scores
