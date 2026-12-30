"""仅检索侧评测。每题写入 JSONL，语义评分可离线重放。"""

import argparse
import asyncio
import json
import math
from collections import defaultdict
from pathlib import Path

from app.engine.assistant.search.dense import search_hybrid_in_collection
from app.engine.assistant.search.rerank import arerank_hits, rerank_texts, select_top_hits
from app.engine.assistant.search.sources import doc_key, order_sources
from app.engine.assistant.tools.knowledge import (
    _MAX_CROSS_KB,
    _enrich_hits_with_section_codes,
    _rrf_merge_multi,
)
from app.engine.config import embedding_config, rerank_config
from app.engine.infra import milvus_client
from app.engine.infra.rag import agenerate_embeddings

from .generate import DATASETS_DIR, DEFAULT_MANIFEST
from .schema import text_sha1, validate_dataset


def load_cases(keys, manifest):
    cases = {}
    expected = defaultdict(dict)
    for key in keys:
        data = json.loads((DATASETS_DIR / f"{key}.json").read_text())
        validate_dataset(data)
        if data["kb_key"] != key:
            raise ValueError(key)
        for q in data["questions"]:
            scopes = q.get("kb_keys", [key])
            gold = {cid: data["gold_chunks"][cid] for cid in q["gold_chunk_ids"]}
            if len(scopes) > _MAX_CROSS_KB or set(scopes) != {m.get("kb_key", key) for m in gold.values()}:
                raise ValueError(q["id"])
            if q["id"] in cases:
                raise ValueError(q["id"])
            cases[q["id"]] = (key, data["revision"], q, gold)
            for cid, m in gold.items():
                kb = m.get("kb_key", key)
                if expected[kb].setdefault(cid, m["text_sha1"]) != m["text_sha1"]:
                    raise ValueError(cid)
    for kb, checks in expected.items():
        rows = milvus_client.get_client().query(
            manifest[kb]["collection_name"], filter=f"id in {json.dumps(list(checks))}", output_fields=["id", "text"], limit=len(checks), timeout=15
        )
        found = {r["id"]: text_sha1(r["text"].strip()) for r in rows}
        bad = [cid for cid, h in checks.items() if found.get(cid) != h]
        if bad:
            raise ValueError(f"{kb} 证据缺失或漂移: {bad}")
    return list(cases.values())


class LocalModels:
    def __init__(self, root):
        import torch
        from sentence_transformers import CrossEncoder, SentenceTransformer

        kwargs = {"torch_dtype": "float16"} if torch.cuda.is_available() else {}
        self.encoder = SentenceTransformer(str(root / "bge-m3"), local_files_only=True, model_kwargs=kwargs)
        self.ranker = CrossEncoder(str(root / "bge-reranker-large"), local_files_only=True, model_kwargs=kwargs, max_length=512)

    def rank(self, query, candidates, k):
        texts = rerank_texts(candidates, heading=rerank_config.source_mode in ("heading", "source"))
        pairs = [(query, text) for text in texts]
        scores = self.ranker.predict(pairs, batch_size=10, show_progress_bar=False)
        if not all(map(math.isfinite, scores)):
            raise ValueError("精排分数异常")
        return select_top_hits(candidates, scores, k, rerank_config.keep_first)


async def retrieve(case, vec, manifest, local):
    key, revision, q, gold = case
    scopes = q.get("kb_keys", [key])
    query = q["question"]
    cross = len(scopes) > 1
    depth, pool, k = rerank_config.limits(len(scopes))
    groups = []
    for kb in scopes:
        entry = manifest[kb]
        collection = entry["collection_name"]
        hits = await search_hybrid_in_collection(collection, vec, query, depth)
        if cross:
            hits = _enrich_hits_with_section_codes(collection, hits)
        groups.append(({"kb_id": entry["kb_id"], "name": entry["kb_name"]}, [dict(h, _scope=kb, _kb_id=entry["kb_id"]) for h in hits]))
    recalled = [x["hit"] for x in _rrf_merge_multi(groups)] if cross else groups[0][1]
    recalled = recalled[: rerank_config.retrieval_pool]
    candidates = recalled[:pool]
    ranked = []
    if candidates:
        ranked = local.rank(query, candidates, k) if local else await arerank_hits(query, candidates, k)
    before_source = [h["id"] for h in ranked]
    if rerank_config.source_mode in ("local", "source"):
        names = {
            (manifest[kb]["kb_id"], f["doc_id"]): f["filename"]
            for kb in scopes for f in manifest[kb].get("files", [])
        }
        ranked = order_sources(query, ranked, names)
    equivalent = {}
    for h in candidates:
        digest = text_sha1(h["entity"]["text"].strip())
        for cid, m in gold.items():
            if h["_scope"] == m.get("kb_key", key) and digest == m["text_sha1"]:
                equivalent[h["id"]] = cid
    return {
        **q,
        "kb": key,
        "revision": revision,
        "k": k,
        "limits": {
            "retrieval": rerank_config.retrieval_pool,
            "rerank": pool,
            "single": rerank_config.limits(1)[2],
            "cross": rerank_config.limits(2)[2],
        },
        "recalled_ids": [h["id"] for h in recalled],
        "keep_first": rerank_config.keep_first,
        "source_mode": rerank_config.source_mode,
        "before_source_ids": before_source,
        "gold_doc_ids": sorted({m["doc_id"] for m in gold.values() if m.get("doc_id")}),
        "retrieved_doc_ids": [doc_key(h)[1] for h in ranked],
        "embedding": "local/bge-m3" if local else embedding_config.model_name,
        "reranker": "local/bge-reranker-large" if local else rerank_config.model_name,
        "candidate_ids": [h["id"] for h in candidates],
        "retrieved_ids": [h["id"] for h in ranked],
        "equivalent": equivalent,
        "retrieved_contexts": [h["entity"]["text"] for h in ranked],
    }


async def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--manifest", type=Path, default=DEFAULT_MANIFEST)
    parser.add_argument("--kb", nargs="+", choices=sorted(p.stem for p in DATASETS_DIR.glob("*.json")))
    parser.add_argument("--limit", type=int)
    parser.add_argument("--ids", nargs="+", help="仅重跑指定题号")
    parser.add_argument("--out", type=Path, required=True)
    parser.add_argument("--concurrency", type=int, default=6)
    parser.add_argument("--remote", action="store_true", help="将问题、候选正文及启用的章节路径发给项目配置的硅基流动服务")
    parser.add_argument("--models", type=Path, default=Path("models/BAAI"))
    args = parser.parse_args()
    if args.concurrency < 1 or (args.limit is not None and args.limit < 1):
        parser.error("limit 和 concurrency 必须为正")
    manifest = json.loads(args.manifest.read_text())["kbs"]
    keys = args.kb or sorted(p.stem for p in DATASETS_DIR.glob("*.json"))
    cases = load_cases(keys, manifest)
    if args.ids:
        wanted = set(args.ids)
        cases = [c for c in cases if c[2]["id"] in wanted]
        if len(cases) != len(wanted):
            parser.error("指定题号不在所选题集内")
    cases = cases[: args.limit]
    args.out.parent.mkdir(parents=True, exist_ok=True)
    local = None if args.remote else LocalModels(args.models)
    errors = 0
    with args.out.open("x") as out:
        for offset in range(0, len(cases), args.concurrency):
            batch = cases[offset : offset + args.concurrency]
            queries = [c[2]["question"] for c in batch]
            vecs = (
                local.encoder.encode(queries, normalize_embeddings=True, show_progress_bar=False).tolist()
                if local
                else (await agenerate_embeddings(queries))["dense"]
            )
            results = await asyncio.gather(*(retrieve(c, v, manifest, local) for c, v in zip(batch, vecs, strict=True)), return_exceptions=True)
            for case, result in zip(batch, results, strict=True):
                if isinstance(result, Exception):
                    errors += 1
                    result = {"id": case[2]["id"], "error": str(result)}
                print(json.dumps(result, ensure_ascii=False), file=out, flush=True)
            print(offset + len(batch), len(cases), errors, flush=True)
    if errors:
        raise SystemExit(f"{errors} 题检索失败")


if __name__ == "__main__":
    asyncio.run(main())
