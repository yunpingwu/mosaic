"""硅基流动嵌入与精排。按响应 index 还原输入顺序。"""

import asyncio
import os

import httpx
from tenacity import retry, retry_if_exception_type, stop_after_attempt, wait_exponential_jitter

from app.engine.config import embedding_config
from app.engine.core import logger

from .quota import reserve, token_cost, wait_for_quota

_client = httpx.Client(
    base_url="https://api.siliconflow.cn/v1/",
    timeout=30,
    proxy=os.getenv("https_proxy") or os.getenv("HTTPS_PROXY"),
    trust_env=False,
)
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
_reserve = wait_for_quota(reserve)


@wait_for_quota
async def _areserve(tokens: int) -> float:
    return reserve(tokens)


def _request_rows(endpoint: str, payload: dict) -> list[dict]:
    key = embedding_config.api_key.strip()
    if not key:
        raise ValueError("未配置 SILICONFLOW_API_KEY")
    response = _client.post(endpoint, json=payload, headers={"Authorization": f"Bearer {key}"})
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
def request_rows(endpoint: str, payload: dict) -> list[dict]:
    _reserve(token_cost(payload))
    return _request_rows(endpoint, payload)


@_retry_http
async def arequest_rows(endpoint: str, payload: dict) -> list[dict]:
    tokens = await asyncio.to_thread(token_cost, payload)
    await _areserve(tokens)
    return await asyncio.to_thread(_request_rows, endpoint, payload)
