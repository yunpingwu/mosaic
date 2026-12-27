"""独立使用 DeepSeek / Ragas 对已有线上检索结果打分。仅发送问题、参考答案及检索文本。"""

import argparse
import asyncio
import json
import math
import os
import time
from collections import Counter, deque
from pathlib import Path

from .report import fingerprint, read_rows


class Budget:
    """按 HTTP 请求记账，包括 SDK 和结构化输出重试。只在一个事件循环内共享。"""

    def __init__(self, tpm):
        self.tpm = tpm
        self.window = deque()
        self.blocked_until = 0
        self.stats = Counter()

    async def request(self, request):
        body = json.loads(request.content)
        # 预留输入 UTF-8 字节数及输出上限；成功后按 usage 退回多余预留。
        cost = len(request.content) + body["max_tokens"]
        if cost > self.tpm:
            raise ValueError("单次调用超过 TPM")
        while True:
            now = time.monotonic()
            while self.window and self.window[0][0] <= now - 60:
                self.window.popleft()
            delay = self.blocked_until - now
            if sum(x[1] for x in self.window) + cost > self.tpm:
                delay = max(delay, min(1, self.window[0][0] + 60 - now))
            if delay <= 0:
                break
            await asyncio.sleep(delay)
        entry = [now, cost]
        self.window.append(entry)
        request.extensions["budget"] = entry
        self.stats["requests"] += 1

    async def response(self, response):
        self.stats[str(response.status_code)] += 1
        if response.status_code == 429:
            retry = response.headers.get("Retry-After", "")
            self.blocked_until = max(self.blocked_until, time.monotonic() + (int(retry) if retry.isdecimal() else 60))
        if response.status_code == 200:
            await response.aread()
            usage = response.json().get("usage") or {}
            if usage.get("total_tokens"):
                response.request.extensions["budget"][1] = usage["total_tokens"]
                for key in ("prompt_tokens", "completion_tokens", "total_tokens"):
                    self.stats[key] += usage.get(key, 0)


async def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("input", type=Path)
    parser.add_argument("--out", type=Path, required=True)
    parser.add_argument("--tpm", type=int, default=450000)
    parser.add_argument("--concurrency", type=int, default=12)
    parser.add_argument("--limit", type=int)
    args = parser.parse_args()
    if min(args.tpm, args.concurrency, args.limit or 1) < 1 or args.limit == 0:
        parser.error("参数必须为正")
    os.environ["RAGAS_DO_NOT_TRACK"] = "true"
    import httpx
    from openai import AsyncOpenAI
    from ragas.llms import llm_factory
    from ragas.metrics.collections import ContextPrecisionWithReference, ContextRecall

    from app.engine.config import deepseek_config as cfg

    rows = read_rows(args.input)[: args.limit]
    done = {}
    if args.out.exists():
        for line in args.out.read_text().splitlines():
            item = json.loads(line)
            if item["model"] != cfg.model:
                parser.error("裁判模型已变更，请使用新输出文件")
            done[item["id"]] = item["fingerprint"]
    if any(r["id"] in done and done[r["id"]] != fingerprint(r) for r in rows):
        parser.error("已有评分与输入不符，请使用新输出文件")
    rows = [r for r in rows if r["id"] not in done]
    budget = Budget(args.tpm)
    http = httpx.AsyncClient(event_hooks={"request": [budget.request], "response": [budget.response]})
    errors = []
    args.out.parent.mkdir(parents=True, exist_ok=True)
    async with AsyncOpenAI(api_key=cfg.api_key, base_url=cfg.base_url, http_client=http, timeout=90, max_retries=2) as client:
        llm = llm_factory(cfg.model, client=client, temperature=0, max_tokens=1536, extra_body={"thinking": {"type": "disabled"}})
        metrics = {"context_precision": ContextPrecisionWithReference(llm=llm), "context_recall": ContextRecall(llm=llm)}
        sem = asyncio.Semaphore(args.concurrency)

        async def score(r):
            async with sem:
                item = {"id": r["id"], "model": cfg.model, "fingerprint": fingerprint(r)}
                try:
                    for name, metric in metrics.items():
                        contexts = r["retrieved_contexts"]
                        value = (
                            (await metric.ascore(user_input=r["question"], reference=r["reference_answer"], retrieved_contexts=contexts)).value
                            if contexts
                            else 0
                        )
                        if not math.isfinite(value) or not 0 <= value <= 1:
                            raise ValueError(name)
                        item[name] = float(value)
                except Exception as e:
                    print(r["id"], type(e).__name__, str(e)[:180], flush=True)
                    errors.append(r["id"])
                    return
                print(json.dumps(item), file=out, flush=True)
                if (len(done) + 1) % 10 == 0:
                    print(len(done) + 1, dict(budget.stats), flush=True)
                done[r["id"]] = item["fingerprint"]

        with args.out.open("a") as out:
            await asyncio.gather(*(score(r) for r in rows))
    print(len(done), dict(budget.stats))
    if errors:
        raise SystemExit(f"失败题目，请原命令重试: {errors}")


if __name__ == "__main__":
    asyncio.run(main())
