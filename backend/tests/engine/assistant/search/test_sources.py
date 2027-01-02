import asyncio

import pytest

from app.engine.assistant.search import rendering, retrieval
from app.engine.assistant.search.rerank import rerank_texts
from app.engine.assistant.search.sources import document_lookup, lookup_sources, order_sources
from app.engine.assistant.search.store import query_heading_codes


def hit(doc, kb="kb", body="body"):
    return {"_kb_id": kb, "id": doc, "entity": {"doc_id": doc, "text": body, "heading_path": "SQL"}}


def test_stable_source_order_preserves_kb_positions_and_original_hits():
    hits = [hit("a"), hit("other", "kb2"), hit("b"), hit("b", body="two")]
    names = {("kb", "a"): "postgresql-16-A4.pdf", ("kb", "b"): "postgresql-17-A4.pdf"}
    assert order_sources("PostgreSQL 17 中建表", hits, names) == [hits[2], hits[1], hits[3], hits[0]]
    assert hits[0]["id"] == "a"
    assert rerank_texts(hits, heading=True)[0] == "SQL\nbody"
    assert rerank_texts(hits)[0] == "body"


@pytest.mark.parametrize(
    ("query", "first", "second", "prefer"),
    [
        ("按2024版差旅办法", "差旅2021版.pdf", "差旅2024版.pdf", True),
        ("华为2024年年度报告", "2023年报.pdf", "2024年报.pdf", True),
        ("华为在2024年发生了什么", "2023年报.pdf", "2024年报.pdf", False),
        ("2023与2024年报对比", "2023年报.pdf", "2024年报.pdf", False),
        ("PostgreSQL 16 和 17 比较", "PostgreSQL-17.pdf", "PostgreSQL-16.pdf", False),
        ("PostgreSQL 17", "PostgreSQL-16.pdf", "PostgreSQL-17.pdf", True),
        ("PostgreSQL 17", "PostgreSQL-16.pdf", "PostgreSQL-170.pdf", False),
        ("PostgreSQL 17", "历史文档 b3cdd12a", "PostgreSQL-17.pdf", False),
        ("PostgreSQL 17", "", "PostgreSQL-17.pdf", False),
        ("2024版", "2024版-1.pdf", "2024版-2.pdf", False),
        ("B3-410 如何恢复", "B3-420.pdf", "MateBook B3-410 用户手册.pdf", True),
        ("按项目约定.pdf查找", "附件.pdf", "项目约定.pdf", True),
    ],
)
def test_match(query, first, second, prefer):
    hits = [hit("a"), hit("b")]
    names = {("kb", "a"): first, ("kb", "b"): second}
    assert order_sources(query, hits, names) == (hits[::-1] if prefer else hits)


def test_directory_failure_is_optional_and_batched():
    async def fail(keys):
        assert keys == {("kb", "a")}
        raise RuntimeError("offline")

    token = document_lookup.set(fail)
    try:
        assert asyncio.run(lookup_sources([hit("a"), hit("a")])) == {}
    finally:
        document_lookup.reset(token)


def test_code_is_bound_to_document_at_lookup_and_render(monkeypatch):
    def codes(collection, heading, doc_id, limit):
        return [{"id": "code-" + d, "heading_path": "SQL", "doc_id": d, "text": "code " + d} for d in ["b", "a", "wrong"]]

    monkeypatch.setattr(retrieval, "query_heading_codes", codes)
    enriched = retrieval._enrich_hits_with_section_codes("kb", [hit("a", body="A"), hit("b", body="B")])
    assert [h["id"] for h in enriched] == ["a", "b", "code-a", "code-b"]
    content = rendering.format_hits(enriched)
    assert "A\n\ncode a" in content and "B\n\ncode b" in content
    assert query_heading_codes("kb", "SQL", "") == []
