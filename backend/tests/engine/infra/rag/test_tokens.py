"""TokenCounter 无模型时的确定性近似。"""

from __future__ import annotations

from app.engine.infra.rag.tokens import ApproxTokenCounter


def test_approx_counter() -> None:
    counter = ApproxTokenCounter()
    assert counter.count("") == 0
    assert counter.count("字" * 10) == 7
    assert counter.count("字" * 10) == counter.count("字" * 10)
    clipped = counter.truncate("字" * 1000, 100)
    assert counter.count(clipped) <= 100
