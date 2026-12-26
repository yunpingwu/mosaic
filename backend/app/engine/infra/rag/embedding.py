"""批量生成稠密向量并校验维度。"""

import math
from itertools import batched

from app.engine.config import embedding_config
from app.engine.trace import astage

from .client import arequest_rows, request_rows


def _batches(texts: list[str]):
    if not isinstance(texts, list) or not texts:
        raise ValueError("texts 必须是非空列表")
    for batch in batched(texts, 32, strict=False):
        yield {"model": embedding_config.model_name, "input": batch}


def _vectors(rows: list[dict]) -> list[list[float]]:
    vectors = [row["embedding"] for row in rows]
    if any(len(v) != embedding_config.dim or not all(map(math.isfinite, v)) for v in vectors):
        raise ValueError("硅基流动返回的向量维度或数值异常")
    return vectors


def generate_embeddings(texts: list[str]) -> dict:
    dense = []
    for payload in _batches(texts):
        dense.extend(_vectors(request_rows("embeddings", payload)))
    return {"dense": dense}


async def agenerate_embeddings(texts: list[str]) -> dict:
    async with astage("embedding_ms"):
        dense = []
        for payload in _batches(texts):
            dense.extend(_vectors(await arequest_rows("embeddings", payload)))
        return {"dense": dense}
