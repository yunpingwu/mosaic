"""每次请求向标准输出发送一行汇总指标，不写会话日志文件。"""

import json

from app.engine.core.logger import logger
from app.engine.trace.context import get_metrics
from app.engine.trace.llm_usage import get_handler


def flush_metrics() -> None:
    metrics = get_metrics()
    if metrics is None:
        return

    handler = get_handler()
    if handler is not None:
        metrics.llm_calls = handler.llm_calls
        metrics.prompt_tokens = handler.input_tokens
        metrics.cached_tokens = handler.cached_tokens
        metrics.completion_tokens = handler.output_tokens

    try:
        print(json.dumps({"agent_metrics": metrics.to_record()}, allow_nan=False), flush=True)
    except (OSError, TypeError, ValueError):
        logger.warning("请求统计输出失败")
