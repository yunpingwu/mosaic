"""硅基流动进程内共享分钟额度，按 64 token 向上取整以缩小滑动窗口日志。"""

import math
import threading
import time

from limits import RateLimitItemPerMinute
from limits.storage import MemoryStorage
from limits.strategies import MovingWindowRateLimiter
from tenacity import retry, retry_if_result, stop_after_delay

from app.engine.config import embedding_config
from app.engine.core import logger

from .tokens import get_token_counter

_UNIT = 64
_rpm = RateLimitItemPerMinute(embedding_config.rpm)
_tpm = RateLimitItemPerMinute(embedding_config.tpm // _UNIT)
_window = MovingWindowRateLimiter(MemoryStorage())
_lock = threading.Lock()


def token_cost(payload: dict) -> int:
    counter = get_token_counter()

    def count(text: str) -> int:
        # 切分的近似系数可能低估代码和数字。没有 tokenizer 时用 UTF-8 字节保守预留。
        return (counter.count(text) if counter.name == "bge-m3" else len(text.encode())) + 2

    if "input" in payload:
        return sum(map(count, payload["input"]))
    return sum(map(count, payload["documents"])) + count(payload["query"]) * len(payload["documents"])


def reserve(tokens: int) -> float:
    """一次性预留两项额度。未获额度时返回等待秒数，不扣另一项。"""
    units = math.ceil(tokens / _UNIT)
    if units > _tpm.amount:
        raise ValueError("单个请求超过 SILICONFLOW_TPM 预算")
    with _lock:
        for item, key, cost in ((_rpm, "rpm", 1), (_tpm, "tpm", units)):
            stats = _window.get_window_stats(item, key)
            if stats.remaining < cost:
                delay = max(0.05, stats.reset_time - time.time() + 0.01)
                if delay >= 1:
                    logger.info(f"硅基流动 {key.upper()} 额度不足，等待 {delay:.1f}s 后重新检查")
                return delay
        _window.hit(_rpm, "rpm")
        _window.hit(_tpm, "tpm", cost=units)
    return 0.0


# 本地排队与 HTTP 重试分开计数，等待额度不消耗请求重试次数。
wait_for_quota = retry(
    retry=retry_if_result(bool),
    wait=lambda state: state.outcome.result(),
    stop=stop_after_delay(300),
)
