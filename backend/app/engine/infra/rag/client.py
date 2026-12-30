"""硅基流动嵌入与精排。按响应 index 还原输入顺序。

仅在开启 SILICONFLOW_PRO_FALLBACK 后允许自动切换 Pro 模型。
"""

from __future__ import annotations

import asyncio

import httpx
from tenacity import retry, retry_if_exception_type, stop_after_attempt, wait_exponential_jitter

from app.engine.config import embedding_config
from app.engine.core import logger

from .quota import QuotaExceededError, reserve, token_cost, wait_for_quota

_client = httpx.Client(base_url="https://api.siliconflow.cn/v1/", timeout=30)
_backoff = wait_exponential_jitter(max=30)


def _wait(state):
    exc = state.outcome.exception()
    if isinstance(exc, httpx.HTTPStatusError):
        delay = exc.response.headers.get("Retry-After", "").strip()
        if delay.isdecimal():
            return int(delay)
        if exc.response.status_code == 429:
            return 60
    return _backoff(state)


def _log_retry(state):
    exc = state.outcome.exception()
    reason = exc.response.status_code if isinstance(exc, httpx.HTTPStatusError) else type(exc).__name__
    logger.warning(f"硅基流动 {state.args[0]} 第 {state.attempt_number} 次请求失败 ({reason})，等待 {state.next_action.sleep:.1f}s")


_retry_http = retry(
    retry=retry_if_exception_type((httpx.TransportError, httpx.HTTPStatusError)),
    wait=_wait,
    stop=stop_after_attempt(4),
    before_sleep=_log_retry,
    reraise=True,
)

# 普通模型重试或额度等待耗尽时，按开关决定是否切换 Pro。
_FALLBACK_ERRORS = (httpx.TransportError, httpx.HTTPStatusError, QuotaExceededError)


@wait_for_quota
def _reserve_sync(tokens: int, tier: str = "free") -> float:
    return reserve(tokens, tier=tier)


@wait_for_quota
async def _areserve(tokens: int, tier: str = "free") -> float:
    return await asyncio.to_thread(reserve, tokens, tier=tier)


def _request_rows(endpoint: str, payload: dict) -> list[dict]:
    key = embedding_config.api_key.strip()
    if not key:
        raise ValueError("未配置 SILICONFLOW_API_KEY")
    response = _client.post(endpoint, json=payload, headers={"Authorization": f"Bearer {key}"})
    # 嵌入偶发 400（输入已在上层按 token 上限截断），按 HTTPStatusError 交给 tenacity 重试
    if endpoint == "embeddings" and response.status_code == 400:
        response.raise_for_status()
    if not response.is_server_error and not response.is_success and response.status_code not in (408, 429):
        raise ValueError(f"硅基流动 {endpoint} 请求失败，HTTP {response.status_code}，模型 {payload['model']}")
    response.raise_for_status()
    rows = response.json()["data" if endpoint == "embeddings" else "results"]
    rows.sort(key=lambda row: row["index"])
    count = len(payload["input" if endpoint == "embeddings" else "documents"])
    if [row["index"] for row in rows] != list(range(count)):
        raise ValueError(f"硅基流动 {endpoint} 返回的索引与输入不匹配")
    return rows


@_retry_http
def _request_tier_sync(endpoint: str, payload: dict, tier: str) -> list[dict]:
    _reserve_sync(token_cost(payload), tier)
    return _request_rows(endpoint, payload)


@_retry_http
async def _request_tier_async(endpoint: str, payload: dict, tier: str) -> list[dict]:
    tokens = await asyncio.to_thread(token_cost, payload)
    await _areserve(tokens, tier)
    return await asyncio.to_thread(_request_rows, endpoint, payload)


def _tier(payload: dict) -> str:
    return "pro" if str(payload.get("model")).startswith("Pro/") else "free"


def _pro_payload(payload: dict, exc: Exception) -> dict | None:
    if not embedding_config.pro_fallback:
        return None
    if isinstance(exc, httpx.HTTPStatusError) and exc.response.status_code == 400:
        return None
    model = str(payload.get("model") or "")
    if not model or _tier(payload) == "pro":
        return None
    return {**payload, "model": f"Pro/{model}"}


def request_rows(endpoint: str, payload: dict) -> list[dict]:
    try:
        return _request_tier_sync(endpoint, payload, _tier(payload))
    except _FALLBACK_ERRORS as exc:
        pro = _pro_payload(payload, exc)
        if pro is None:
            raise
        logger.warning(f"硅基流动 {endpoint} 免费通道重试耗尽 ({type(exc).__name__})，切 Pro 模型兜底")
        return _request_tier_sync(endpoint, pro, "pro")


async def arequest_rows(endpoint: str, payload: dict) -> list[dict]:
    try:
        return await _request_tier_async(endpoint, payload, _tier(payload))
    except _FALLBACK_ERRORS as exc:
        pro = _pro_payload(payload, exc)
        if pro is None:
            raise
        logger.warning(f"硅基流动 {endpoint} 免费通道重试耗尽 ({type(exc).__name__})，切 Pro 模型兜底")
        return await _request_tier_async(endpoint, pro, "pro")
