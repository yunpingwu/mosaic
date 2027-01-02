"""固定查询顺序，检查同步数据库调用不会占用事件循环线程。"""

import asyncio
import threading

from app.engine.assistant.search import dense, retrieval


def test_bounded_fanout_and_order(monkeypatch):
    main = threading.get_ident()
    active = peak = 0
    threads = []

    def hybrid(vec, query, collection, **kwargs):
        threads.append(threading.get_ident())
        return [{"id": collection, "entity": {"text": "ok"}}]

    def enrich(collection, hits):
        threads.append(threading.get_ident())
        return hits

    async def search(*args, **kwargs):
        nonlocal active, peak
        active += 1
        peak = max(peak, active)
        await asyncio.sleep(0)
        try:
            return await dense.search_hybrid_in_collection(*args, **kwargs)
        finally:
            active -= 1

    monkeypatch.setattr(dense, "hybrid_search", hybrid)
    monkeypatch.setattr(retrieval, "_enrich_hits_with_section_codes", enrich)
    monkeypatch.setattr(retrieval, "search_hybrid_in_collection", search)
    scopes = [dict(kb_id=k, name=k, collection_name=k) for k in "abcde"]
    hits = asyncio.run(retrieval.recall(scopes, "q", dense=[1.0]))
    assert peak == 2 and len(threads) == 10 and main not in threads
    assert [hit["id"] for hit in hits] == list("abcde")
