"""index 节点：JSONL 分批 embedding、按 doc_id 先删后插。"""

from __future__ import annotations

import asyncio
import json
from pathlib import Path

from app.engine.ingestion.nodes import index as index_module


class FakeMilvus:
    def __init__(self) -> None:
        self.calls: list[tuple] = []

    def ensure_knowledge_collection(self, name: str) -> None:
        self.calls.append(("ensure", name))

    def delete_by_expr(self, name: str, expr: str) -> None:
        self.calls.append(("delete", name, expr))

    def batch_insert(self, name: str, rows: list[dict], *, flush: bool = True) -> int:
        self.calls.append(("insert", name, rows, flush))
        return len(rows)

    def flush_collection(self, name: str) -> None:
        self.calls.append(("flush", name))


def _write_chunks(work_dir: Path, doc_id: str = "doc1", count: int = 2, raw: bool = False) -> Path:
    path = work_dir / doc_id / "chunks.jsonl"
    path.parent.mkdir(parents=True, exist_ok=True)
    chunks = [
        {
            "chunk_id": f"ch_{index}",
            "doc_id": doc_id,
            "text": f"正文 {index}",
            "embed_text": f"Ch\n正文 {index}",
            "heading_path": ["Ch"],
            "block_type": "text",
            "parent_chunk_id": None,
            "chunk_index": index,
            "total_chunks": count,
            "page_start": None,
            "page_end": None,
            "metadata": {
                "strategy": "heading",
                "source_type": "md",
                "parser": "md",
                "table": {"format": "markdown", "raw_html": "<table>raw</table>"},
            },
        }
        for index in range(count)
    ]
    path.write_text("\n".join(json.dumps(chunk, ensure_ascii=False) for chunk in chunks), encoding="utf-8")
    return path


def _setup(monkeypatch) -> FakeMilvus:
    fake = FakeMilvus()

    async def fake_embeddings(texts):
        return {"dense": [[0.1, 0.2] for _ in texts]}

    monkeypatch.setattr(index_module, "agenerate_embeddings", fake_embeddings)
    monkeypatch.setattr(index_module.knowledge_store, "ensure_knowledge_collection", fake.ensure_knowledge_collection)
    monkeypatch.setattr(index_module.milvus_client, "delete_by_expr", fake.delete_by_expr)
    monkeypatch.setattr(index_module.milvus_client, "batch_insert", fake.batch_insert)
    monkeypatch.setattr(index_module.milvus_client, "flush_collection", fake.flush_collection)
    return fake


def test_index_writes_rows_and_strips_raw_html(tmp_path, monkeypatch) -> None:
    fake = _setup(monkeypatch)
    chunk_path = _write_chunks(tmp_path, count=2)

    out = asyncio.run(
        index_module.index(
            {
                "chunk_paths": [str(chunk_path)],
                "chunk_results": [{"status": "ok"}],
                "results": [{"status": "ok"}],
                "knowledge_collection": "kb_test",
            }
        )
    )

    assert out["status"] == "ok"
    assert out["index_results"][0]["chunk_count"] == 2
    assert out["index_results"][0]["indexed_count"] == 2
    assert ("ensure", "kb_test") in fake.calls
    assert ("delete", "kb_test", 'doc_id == "doc1"') in fake.calls
    insert = next(call for call in fake.calls if call[0] == "insert")
    rows = insert[2]
    assert [row["id"] for row in rows] == ["ch_0", "ch_1"]
    assert rows[0]["heading_path"] == "Ch"
    assert "sparse_embedding" not in rows[0]
    assert rows[0]["page_start"] == -1
    assert "raw_html" not in rows[0]["metadata_json"]
    assert any(call[0] == "flush" for call in fake.calls)


def test_index_batches_inserts(tmp_path, monkeypatch) -> None:
    fake = _setup(monkeypatch)
    monkeypatch.setattr(index_module, "_INSERT_BATCH_SIZE", 2)
    chunk_path = _write_chunks(tmp_path, count=3)

    out = asyncio.run(
        index_module.index(
            {
                "chunk_paths": [str(chunk_path)],
                "chunk_results": [{"status": "ok"}],
                "results": [{"status": "ok"}],
                "knowledge_collection": "kb_test",
            }
        )
    )

    assert out["status"] == "ok"
    inserts = [call for call in fake.calls if call[0] == "insert"]
    assert len(inserts) == 2
    assert [len(call[2]) for call in inserts] == [2, 1]


def test_index_isolates_bad_file(tmp_path, monkeypatch) -> None:
    _setup(monkeypatch)
    good = _write_chunks(tmp_path, doc_id="good", count=1)
    bad = tmp_path / "bad" / "chunks.jsonl"
    bad.parent.mkdir(parents=True)
    bad.write_text("{broken", encoding="utf-8")

    out = asyncio.run(
        index_module.index(
            {
                "chunk_paths": [str(good), str(bad)],
                "chunk_results": [{"status": "ok"}, {"status": "ok"}],
                "results": [{"status": "ok"}],
                "knowledge_collection": "kb_test",
            }
        )
    )

    assert out["status"] == "partial"
    assert [result["status"] for result in out["index_results"]] == ["ok", "failed"]


def test_index_skips_invalid_chunks(tmp_path, monkeypatch) -> None:
    fake = _setup(monkeypatch)
    good = _write_chunks(tmp_path, doc_id="good", count=1)
    bad = _write_chunks(tmp_path, doc_id="bad", count=1)
    bad.write_text(bad.read_text().replace("embed_text", "missing"))

    out = asyncio.run(
        index_module.index(
            {
                "chunk_paths": [str(good), str(bad)],
                "chunk_results": [{"status": "ok"}, {"status": "ok"}],
                "results": [{"status": "ok"}, {"status": "ok"}],
                "knowledge_collection": "kb_test",
            }
        )
    )

    assert out["status"] == "partial"
    assert [result["status"] for result in out["index_results"]] == ["ok", "failed"]
    assert "embed_text" in out["index_results"][1]["error"]
    assert not any(call[0] == "insert" and call[2][0]["doc_id"] == "bad" for call in fake.calls)


def _write_chunks_with_images(work_dir: Path, doc_id: str = "doc1") -> Path:
    doc_dir = work_dir / doc_id
    assets = doc_dir / "assets"
    assets.mkdir(parents=True)
    (assets / "a.jpg").write_bytes(b"jpeg-bytes")
    chunk = {
        "chunk_id": "ch_img",
        "doc_id": doc_id,
        "text": "正文【图: 图 1】",
        "embed_text": "Ch\n正文【图: 图 1】",
        "heading_path": ["Ch"],
        "block_type": "text",
        "parent_chunk_id": None,
        "chunk_index": 0,
        "total_chunks": 1,
        "page_start": None,
        "page_end": None,
        "metadata": {
            "strategy": "heading",
            "source_type": "md",
            "parser": "md",
            "images": [
                {"url": "assets/a.jpg", "description": "图 1"},
                {"url": "assets/missing.jpg", "description": "图 2"},
            ],
        },
    }
    path = doc_dir / "chunks.jsonl"
    path.write_text(json.dumps(chunk, ensure_ascii=False) + "\n", encoding="utf-8")
    return path


def test_index_publishes_images_and_rewrites_metadata(tmp_path, monkeypatch) -> None:
    fake = _setup(monkeypatch)
    chunk_path = _write_chunks_with_images(tmp_path)
    uploaded: list[tuple] = []
    pruned: list[tuple] = []

    def fake_upload(local_path, kb_id, doc_id):
        uploaded.append((Path(local_path).name, kb_id, doc_id))
        return {
            "image_id": "img_x",
            "object_key": "kb/kb_test/doc1/images/aaaaaaaaaaaaaaaa.jpg",
            "filename": "aaaaaaaaaaaaaaaa.jpg",
            "mime": "image/jpeg",
        }

    monkeypatch.setattr(index_module.images, "upload_kb_image", fake_upload)
    monkeypatch.setattr(
        index_module.images,
        "prune_doc_images",
        lambda kb_id, doc_id, keep: pruned.append((kb_id, doc_id, keep)) or 0,
    )

    out = asyncio.run(
        index_module.index(
            {
                "chunk_paths": [str(chunk_path)],
                "chunk_results": [{"status": "ok"}],
                "results": [{"status": "ok"}],
                "knowledge_collection": "kb_test",
                "kb_id": "kb_test",
            }
        )
    )

    assert out["status"] == "ok"
    rows = next(call[2] for call in fake.calls if call[0] == "insert")
    images = json.loads(rows[0]["metadata_json"])["images"]
    assert images[0]["object_key"] == "kb/kb_test/doc1/images/aaaaaaaaaaaaaaaa.jpg"
    assert images[0]["description"] == "图 1"
    # 检索侧只认 url；发布时必须写入受保护路由（本轮修的就是这条断链）
    assert images[0]["url"] == "/kb-images/kb_test/doc1/aaaaaaaaaaaaaaaa.jpg"
    assert images[1] == {"description": "图 2", "available": False}
    assert uploaded == [("a.jpg", "kb_test", "doc1")]
    # 有一张失败时不 prune，避免误删旧图
    assert pruned == []


def test_index_prunes_old_images_when_all_uploads_succeed(tmp_path, monkeypatch) -> None:
    _setup(monkeypatch)
    chunk_path = _write_chunks_with_images(tmp_path)
    # 只保留存在的那张图，覆盖失败分支
    chunk = json.loads(chunk_path.read_text(encoding="utf-8"))
    chunk["metadata"]["images"] = [{"url": "assets/a.jpg", "description": "图 1"}]
    chunk_path.write_text(json.dumps(chunk, ensure_ascii=False) + "\n", encoding="utf-8")
    removed: list[tuple] = []

    monkeypatch.setattr(
        index_module.images,
        "upload_kb_image",
        lambda local_path, kb_id, doc_id: {
            "image_id": "img_x",
            "object_key": "kb/kb_test/doc1/images/aaaaaaaaaaaaaaaa.jpg",
            "filename": "aaaaaaaaaaaaaaaa.jpg",
            "mime": "image/jpeg",
        },
    )
    monkeypatch.setattr(
        index_module.images,
        "prune_doc_images",
        lambda kb_id, doc_id, keep: removed.append((kb_id, doc_id, keep)) or 1,
    )

    out = asyncio.run(
        index_module.index(
            {
                "chunk_paths": [str(chunk_path)],
                "chunk_results": [{"status": "ok"}],
                "results": [{"status": "ok"}],
                "knowledge_collection": "kb_test",
                "kb_id": "kb_test",
            }
        )
    )

    assert out["status"] == "ok"
    assert removed == [
        ("kb_test", "doc1", {"kb/kb_test/doc1/images/aaaaaaaaaaaaaaaa.jpg"})
    ]


def _write_table_chunk(work_dir: Path, doc_id: str = "doc1") -> Path:
    chunk = {
        "chunk_id": "ch_table",
        "doc_id": doc_id,
        "text": "【表: 表1.1】\n| a | b |\n|---|---|\n| 1 | 2 |",
        "embed_text": "Ch\n【表: 表1.1】\n| a | b |\n|---|---|\n| 1 | 2 |",
        "heading_path": ["Ch"],
        "block_type": "table",
        "parent_chunk_id": None,
        "chunk_index": 0,
        "total_chunks": 1,
        "page_start": 1,
        "page_end": 1,
        "metadata": {
            "strategy": "heading",
            "source_type": "pdf",
            "parser": "mineru",
            "table": {
                "format": "html",
                "caption": "表1.1",
                "raw_html": "<table><tr><td>1</td></tr></table>",
                "n_rows": 2,
                "n_cols": 2,
            },
        },
    }
    path = work_dir / doc_id / "chunks.jsonl"
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(chunk, ensure_ascii=False) + "\n", encoding="utf-8")
    return path


def test_index_moves_full_table_to_minio_and_keeps_reference(tmp_path, monkeypatch) -> None:
    fake = _setup(monkeypatch)
    chunk_path = _write_table_chunk(tmp_path)
    uploaded: list[str] = []
    pruned: list[tuple] = []

    def fake_upload(chunk, kb_id, doc_id):
        uploaded.append(chunk["chunk_id"])
        return {"table_id": "tbl_x", "object_key": "kb/kb_test/doc1/tables/tbl_x.json"}

    monkeypatch.setattr(index_module.table_assets, "upload_table", fake_upload)
    monkeypatch.setattr(
        index_module.table_assets,
        "prune_doc_tables",
        lambda kb_id, doc_id, keep: pruned.append((kb_id, doc_id, keep)) or 1,
    )

    out = asyncio.run(
        index_module.index(
            {
                "chunk_paths": [str(chunk_path)],
                "chunk_results": [{"status": "ok"}],
                "results": [{"status": "ok"}],
                "knowledge_collection": "kb_test",
                "kb_id": "kb_test",
            }
        )
    )

    assert out["status"] == "ok"
    assert uploaded == ["ch_table"]
    row = next(call[2][0] for call in fake.calls if call[0] == "insert")
    assert row["text"].startswith("【表: 表1.1】")
    assert "[table_id: tbl_x]" in row["text"]
    assert "| a | b |" not in row["text"], "完整表格不应再写进 Milvus text"
    metadata = json.loads(row["metadata_json"])
    assert metadata["table"]["table_id"] == "tbl_x"
    assert metadata["table"]["object_key"] == "kb/kb_test/doc1/tables/tbl_x.json"
    assert "raw_html" not in metadata["table"]
    assert pruned == [("kb_test", "doc1", {"kb/kb_test/doc1/tables/tbl_x.json"})]


def test_index_fails_document_when_table_upload_fails(tmp_path, monkeypatch) -> None:
    fake = _setup(monkeypatch)
    chunk_path = _write_table_chunk(tmp_path)

    def fail(*args, **kwargs):
        raise RuntimeError("minio down")

    monkeypatch.setattr(index_module.table_assets, "upload_table", fail)

    out = asyncio.run(
        index_module.index(
            {
                "chunk_paths": [str(chunk_path)],
                "chunk_results": [{"status": "ok"}],
                "results": [{"status": "ok"}],
                "knowledge_collection": "kb_test",
                "kb_id": "kb_test",
            }
        )
    )

    # 解析/切分是 ok 的，只有索引失败，因此整体是 partial（任务级计数看 index_results）
    assert out["status"] == "partial"
    assert out["index_results"][0]["status"] == "failed"
    assert "表格上传失败" in out["index_results"][0]["error"]
    assert not any(call[0] == "insert" for call in fake.calls)
    assert not any(call[0] == "delete" for call in fake.calls)


def test_index_without_collection_fails(tmp_path, monkeypatch) -> None:
    fake = _setup(monkeypatch)
    chunk_path = _write_chunks(tmp_path, count=1)

    out = asyncio.run(
        index_module.index(
            {
                "chunk_paths": [str(chunk_path)],
                "chunk_results": [{"status": "ok"}],
                "results": [{"status": "ok"}],
            }
        )
    )

    assert out["status"] == "failed"
    assert out["index_results"][0]["status"] == "failed"
    assert "kb_id" in out["index_results"][0]["error"]
    assert not any(call[0] == "insert" for call in fake.calls)


def test_index_collection_init_failure_marks_all_failed(tmp_path, monkeypatch) -> None:
    _setup(monkeypatch)
    chunk_path = _write_chunks(tmp_path, count=1)

    def fail(_name: str) -> None:
        raise RuntimeError("milvus down")

    monkeypatch.setattr(index_module.knowledge_store, "ensure_knowledge_collection", fail)

    out = asyncio.run(
        index_module.index(
            {
                "chunk_paths": [str(chunk_path)],
                "chunk_results": [{"status": "ok"}],
                "results": [{"status": "ok"}],
                "knowledge_collection": "kb_test",
            }
        )
    )

    assert out["status"] == "failed"
    assert out["index_results"][0]["status"] == "failed"
    assert "Milvus 集合初始化失败" in out["index_results"][0]["error"]


def test_embedding_failure_keeps_previous_document(tmp_path, monkeypatch):
    fake = _setup(monkeypatch)

    async def fail(texts):
        raise TimeoutError("embedding timeout")

    monkeypatch.setattr(index_module, "agenerate_embeddings", fail)
    out = asyncio.run(index_module.index({
        "chunk_paths": [str(_write_chunks(tmp_path))],
        "knowledge_collection": "kb_test",
    }))
    assert out["status"] == "failed"
    assert fake.calls == [("ensure", "kb_test")]


def test_mixed_document_ids_do_not_replace_existing_rows(tmp_path, monkeypatch):
    fake = _setup(monkeypatch)
    path = _write_chunks(tmp_path)
    path.write_text(path.read_text().replace('"doc1"', '"other"', 1))
    out = asyncio.run(index_module.index({"chunk_paths": [str(path)], "knowledge_collection": "kb_test"}))
    assert "doc_id" in out["index_results"][0]["error"]
    assert fake.calls == [("ensure", "kb_test")]


def test_large_metadata_preserves_valid_json_and_table_reference():
    table = {"table_id": "tbl_test", "object_key": "ref"}
    metadata = {"source_type": "md", "optional": "中" * 23000, "table": table}
    row = index_module._row({"chunk_id": "a", "text": "正文", "metadata": metadata}, [0.1])
    assert len(row["metadata_json"].encode()) <= 65535
    assert json.loads(row["metadata_json"])["table"] == table
    assert row["source_type"] == "md"


def test_short_insert_is_not_reported_as_success(tmp_path, monkeypatch):
    _setup(monkeypatch)
    monkeypatch.setattr(index_module.milvus_client, "batch_insert", lambda *a, **kw: 1)
    out = asyncio.run(index_module.index({"chunk_paths": [str(_write_chunks(tmp_path))], "knowledge_collection": "kb_test"}))
    assert out["index_results"][0]["status"] == "failed"
    assert "写入数量" in out["index_results"][0]["error"]


def test_flush_once_per_task(tmp_path, monkeypatch):
    fake = _setup(monkeypatch)
    paths = [str(_write_chunks(tmp_path, name)) for name in ("a", "b")]
    out = asyncio.run(index_module.index({"chunk_paths": paths, "knowledge_collection": "kb_test"}))
    assert out["status"] == "ok"
    actions = [call[0] for call in fake.calls]
    assert actions[-1] == "flush" and actions.count("flush") == 1
    assert actions.count("insert") == actions.count("delete") == 2


def test_flush_failure_keeps_old_assets(tmp_path, monkeypatch):
    _setup(monkeypatch)
    pruned = []

    def fail(collection):
        raise TimeoutError("flush timeout")

    monkeypatch.setattr(index_module.milvus_client, "flush_collection", fail)
    monkeypatch.setattr(index_module.table_assets, "upload_table", lambda *args: {"table_id": "tbl", "object_key": "ref"})
    monkeypatch.setattr(index_module.table_assets, "prune_doc_tables", lambda *args: pruned.append(args))
    paths = [str(_write_table_chunk(tmp_path))]
    out = asyncio.run(index_module.index({"chunk_paths": paths, "knowledge_collection": "kb_test", "kb_id": "kb_test"}))
    assert out["status"] == "failed"
    assert "flush timeout" in out["index_results"][0]["error"]
    assert not pruned


def test_index_limits_parallel_documents_and_preserves_result_order(tmp_path, monkeypatch):
    _setup(monkeypatch)
    active = peak = 0

    async def embed(texts):
        nonlocal active, peak
        active += 1
        peak = max(peak, active)
        await asyncio.sleep(0.02)
        active -= 1
        return {"dense": [[0.1] for _ in texts]}

    monkeypatch.setattr(index_module.knowledge_config, "concurrency", 2)
    monkeypatch.setattr(index_module, "agenerate_embeddings", embed)
    names = ["a", "b", "c", "d"]
    paths = [str(_write_chunks(tmp_path, name)) for name in names]
    out = asyncio.run(index_module.index({"chunk_paths": paths, "knowledge_collection": "kb_test"}))
    assert peak == 2
    assert [r["doc_id"] for r in out["index_results"]] == names
