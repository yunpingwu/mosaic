"""检索评测回归测试，不调用外部模型和 Milvus。"""

import asyncio
import json
import re

import httpx
import pytest

from app.engine.eval import judge, report, run
from app.engine.eval.schema import text_sha1, validate_dataset


def row():
    return {
        "id": "q",
        "kb": "dev_monitor",
        "category": "multi_hop",
        "gold_chunk_ids": ["a", "b"],
        "candidate_ids": ["x", "a", "a", "b"],
        "retrieved_ids": ["x", "b", "a"],
        "k": 2,
        "equivalent": {"x": "a"},
        "embedding": "e",
        "reranker": "r",
    }


def test_metrics_keep_rank_cutoff_and_distinct_gold():
    result = report.scores(row())
    assert result == dict(pool_recall=1, before_recall=0.5, before_rr=0.5, recall=0.5, rr=0.5, complete=0, same_text_recall=1)
    missing = {**row(), "id": "q2", "candidate_ids": [], "retrieved_ids": [], "gold_chunk_ids": ["a"]}
    assert not any(report.scores(missing).values())
    groups = report.summarize([row(), missing])
    assert groups["all"]["recall"] == 0.25
    assert groups["gold_2"]["n"] == 1
    assert groups["dev"]["n"] == 2


def test_judgments_bound_to_rows(tmp_path):
    path = tmp_path / "scores"
    item = {"id": "q", "model": "judge", "fingerprint": report.fingerprint(row()), "context_precision": 0.8, "context_recall": 1}
    path.write_text(json.dumps(item))
    rows = [row()]
    assert report.join_judgments(rows, path) == "judge"
    assert report.summarize(rows)["all"]["context_precision"] == 0.8
    with pytest.raises(ValueError, match="不匹配"):
        report.join_judgments([{**row(), "retrieved_ids": []}], path)
    path.write_text(json.dumps(item) + "\n" + json.dumps(item))
    with pytest.raises(ValueError, match="重复"):
        report.join_judgments([row()], path)


def test_load_cases_checks_gold(tmp_path, monkeypatch):
    data = {
        "kb_key": "demo",
        "revision": "1",
        "schema": 1,
        "questions": [{**row(), "category": "lexical", "gold_chunk_ids": ["a"], "question": "q", "reference_answer": "r", "answer_points": ["r"]}],
        "gold_chunks": {"a": {"text_sha1": text_sha1("text")}},
    }
    (tmp_path / "demo.json").write_text(json.dumps(data))
    monkeypatch.setattr(run, "DATASETS_DIR", tmp_path)

    class Client:
        def query(self, *args, **kwargs):
            return [{"id": "a", "text": "changed"}]

    monkeypatch.setattr(run.milvus_client, "get_client", Client)
    with pytest.raises(ValueError, match="漂移"):
        run.load_cases(["demo"], {"demo": {"collection_name": "demo"}})


def test_cross_kb_ranking(monkeypatch):
    calls = []

    async def search(collection, vec, query, limit):
        calls.append((collection, query, limit))
        return [{"id": collection + str(i), "entity": {"text": str(i)}} for i in range(2)]

    async def rank(query, hits, k):
        return hits[::-1][:k]

    monkeypatch.setattr(run, "search_hybrid_in_collection", search)
    monkeypatch.setattr(run, "_enrich_hits_with_section_codes", lambda _, hits: hits)
    monkeypatch.setattr(run, "arerank_hits", rank)
    manifest = {key: dict(kb_id=key, kb_name=key, collection_name=key) for key in ("a", "b")}
    q = dict(question="query", kb_keys=list(manifest), gold_chunk_ids=["a0", "b1"])
    gold = {cid: dict(kb_key=cid[0], text_sha1=text_sha1(cid[1])) for cid in q["gold_chunk_ids"]}
    result = asyncio.run(run.retrieve(("cross_kb", "rev", q, gold), [1.0], manifest, None))
    assert calls == [("a", "query", 10), ("b", "query", 10)]
    assert result["candidate_ids"] == ["a0", "b0", "a1", "b1"]
    assert result["retrieved_ids"][0] == "b1"
    assert result["equivalent"] == {"a0": "a0", "b1": "b1"}


def test_budget_refunds_usage_and_handles_429():
    async def simulate():
        b = judge.Budget(2000)
        req = httpx.Request("POST", "https://example.invalid", json={"max_tokens": 100})
        await b.request(req)
        await b.response(httpx.Response(200, request=req, json={"usage": {"total_tokens": 12}}))
        assert b.window[0][1] == 12
        await b.response(httpx.Response(429, request=req, headers={"retry-after": "10"}))
        assert b.blocked_until > judge.time.monotonic()
        with pytest.raises(ValueError, match="TPM"):
            await judge.Budget(1).request(req)

    asyncio.run(simulate())


def test_datasets():
    seen = set()
    for file in run.DATASETS_DIR.glob("*.json"):
        data = json.loads(file.read_text())
        validate_dataset(data)
        for q in data["questions"]:
            assert q["id"] not in seen
            seen.add(q["id"])
    assert seen


def test_budget_sliding_window(monkeypatch):
    now = [100.0]

    async def wait(seconds):
        now[0] += seconds

    async def simulate():
        b = judge.Budget(200)
        for _ in range(2):
            req = httpx.Request("POST", "https://example.invalid", json={"max_tokens": 100})
            await b.request(req)
        assert now[0] == 160
        assert len(b.window) == 1
        assert b.stats["requests"] == 2

    from types import SimpleNamespace

    monkeypatch.setattr(judge, "time", SimpleNamespace(monotonic=lambda: now[0]))
    monkeypatch.setattr(judge, "asyncio", SimpleNamespace(sleep=wait))
    asyncio.run(simulate())


def test_schema_rejects_mixed_scopes_and_duplicate_evidence():
    data = json.loads((run.DATASETS_DIR / "cross_kb.json").read_text())
    q = data["questions"][0]
    q["kb_keys"] = ["wrong", "kb"]
    with pytest.raises(ValueError, match="不匹配"):
        validate_dataset(data)
    q["gold_chunk_ids"] *= 2
    with pytest.raises(ValueError, match="重复"):
        validate_dataset(data)


def test_curated_questions_have_unique_text_and_consistent_sources():
    texts = set()
    for path in run.DATASETS_DIR.glob("*.json"):
        dataset = json.loads(path.read_text())
        assert dataset["kb_key"] == path.stem
        questions = dataset["questions"]
        assert set(dataset.get("review", {}).get("changed_ids", [])) <= {q["id"] for q in questions}
        for question in questions:
            text = "".join(question["question"].split())
            assert text not in texts, question["id"]
            texts.add(text)
            evidence = [dataset["gold_chunks"][cid] for cid in question["gold_chunk_ids"]]
            assert len({m["text_sha1"] for m in evidence}) == len(evidence), question["id"]
            assert all(m["doc_filename"] and m["doc_id"] for m in evidence)
            if path.stem != "cross_kb":
                assert all(m.get("kb_key", path.stem) == path.stem for m in evidence)


@pytest.mark.parametrize(
    ("kb", "pattern"),
    [("doc_postgresql", r"postgresql-(\d+)"), ("policy_travel", r"(20\d\d)版"), ("report_huawei", r"(20\d\d)年")],
)
def test_versioned_evidence_matches_question(kb, pattern):
    dataset = json.loads((run.DATASETS_DIR / f"{kb}.json").read_text())
    for question in dataset["questions"]:
        for cid in question["gold_chunk_ids"]:
            filename = dataset["gold_chunks"][cid]["doc_filename"]
            match = re.search(pattern, filename)
            assert match, filename
            version = match.group(1)
            prefix = r"PostgreSQL\s*" if kb == "doc_postgresql" else ""
            assert re.search(rf"{prefix}{version}(?!\d)", question["question"]), question["id"]


def test_report_rejects_mixed_first_stage_reservations(tmp_path):
    path = tmp_path / "hits.jsonl"
    path.write_text(json.dumps(row()) + "\n" + json.dumps({**row(), "id": "q2", "keep_first": 2}))
    with pytest.raises(ValueError, match="不同配置"):
        report.read_rows(path)


def test_source_diagnostics_separate_document_and_chunk():
    sample = {
        **row(), "kb": "doc_postgresql", "before_source_ids": ["b", "x", "a"],
        "retrieved_doc_ids": ["doc", "old", "doc"], "gold_doc_ids": ["doc"],
    }
    summary = report.summarize([sample])["single_version"]
    assert summary["source_reordered"] == summary["first_doc_hit"] == 1
    assert summary["first_hit"] == 0
    assert summary["before_source_rr"] == 1
    assert summary["rr"] == 0.5
