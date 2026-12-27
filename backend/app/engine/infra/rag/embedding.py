"""批量生成稠密向量并校验维度。"""

import math

from app.engine.config import embedding_config
from app.engine.trace import astage

from .client import arequest_rows, request_rows
from .tokens import EMBEDDING_MAX_BATCH_TOKENS, EMBEDDING_MAX_INPUT_TOKENS, get_token_counter

_MAX_BATCH_SIZE = 32


def _batches(texts: list[str]):
    """按「最多 32 条且总 token 不超预算」组批；超长输入（如完整表格块）按模型上限截断。

    仅影响向量输入，不改库内正文。按 token 组批避免单个超大块把整批 TPM 预留拉满。
    """
    if not isinstance(texts, list) or not texts:
        raise ValueError("texts 必须是非空列表")
    counter = get_token_counter()
    limit = EMBEDDING_MAX_INPUT_TOKENS - 64
    batch: list[str] = []
    batch_tokens = 0
    for raw in texts:
        if not isinstance(raw, str):
            raise ValueError("texts 必须是非空字符串列表")
        text = raw
        tokens = counter.count(text) + 2
        if tokens > limit:
            text = counter.truncate(text, limit)
            tokens = counter.count(text) + 2
        if batch and (len(batch) >= _MAX_BATCH_SIZE or batch_tokens + tokens > EMBEDDING_MAX_BATCH_TOKENS):
            yield {"model": embedding_config.model_name, "input": batch}
            batch = []
            batch_tokens = 0
        batch.append(text)
        batch_tokens += tokens
    if batch:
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
