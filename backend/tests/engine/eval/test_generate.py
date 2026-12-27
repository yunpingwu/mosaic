"""评测题集生成测试：不连 Milvus / LLM，只用假数据钉采样与 schema 校验。

桩的是 ``generate`` 的纯函数与手写假 checker：配额分配、按章节取样、多跳配对、
题集校验必须失败于坏数据，不能让错误题集静默落盘。
"""

import asyncio
import json

import pytest

from app.engine.eval import generate
from app.engine.eval.schema import CATEGORIES, SCHEMA_VERSION, text_sha1, validate_dataset


def _rows() -> list[dict]:
    return [
        {
            "id": f"ch_{index:02d}",
            "doc_id": "d1",
            "text": f"数据库第 {index} 段正文内容，讲的是事务隔离级别与锁机制的基础知识，足够长可以出题。" * 4,
            "heading_path": f"第{index % 3 + 1}章 > 小节{index}",
            "chunk_index": index,
            "page_start": index,
        }
        for index in range(9)
    ]


def _dataset(question: dict, gold_meta: dict | None = None) -> dict:
    gold = gold_meta or {
        "doc_id": "d1",
        "doc_filename": "db.pdf",
        "heading_path": "第1章",
        "page_start": 1,
        "text_sha1": text_sha1("正文"),
    }
    return {
        "schema": SCHEMA_VERSION,
        "kb_key": "textbook_db",
        "questions": [question],
        "gold_chunks": {question["gold_chunk_ids"][0]: gold},
    }


def _valid_question() -> dict:
    return {
        "id": "DB-001",
        "question": "事务隔离级别有哪些？",
        "reference_answer": "四种隔离级别。",
        "answer_points": ["读未提交", "读已提交", "可重复读", "串行化"],
        "category": "reasoning",
        "gold_chunk_ids": ["ch_00"],
    }


def test_validate_dataset_accepts_valid_and_rejects_broken() -> None:
    validate_dataset(_dataset(_valid_question()))

    with pytest.raises(ValueError, match="schema"):
        validate_dataset({**_dataset(_valid_question()), "schema": 0})

    bad_category = {**_valid_question(), "category": "unknown"}
    with pytest.raises(ValueError, match="category"):
        validate_dataset(_dataset(bad_category))

    missing_gold = {**_valid_question(), "gold_chunk_ids": ["ch_missing"]}
    data = _dataset(missing_gold)
    data["gold_chunks"] = {"ch_other": data["gold_chunks"]["ch_missing"]}
    with pytest.raises(ValueError, match="gold chunk"):
        validate_dataset(data)

    duplicate = {**_valid_question()}
    data = _dataset(duplicate)
    data["questions"].append(dict(duplicate))
    with pytest.raises(ValueError, match="重复"):
        validate_dataset(data)


def test_allocate_doc_counts_respects_target_and_caps() -> None:
    chunks_by_doc = {"a": [1] * 10, "b": [2] * 3, "c": [3] * 1, "d": []}
    counts = generate.allocate_doc_counts(9, chunks_by_doc)
    assert sum(counts.values()) == 9
    assert set(counts) == {"a", "b", "c"}
    assert all(1 <= counts[doc] <= len(chunks_by_doc[doc]) for doc in counts)


def test_build_tasks_generates_valid_unique_questions() -> None:
    tasks, candidates = generate.build_tasks(
        "textbook_db",
        8,
        _rows(),
        [{"doc_id": "d1", "filename": "db.pdf"}],
    )
    assert len(candidates) == 9
    assert len(tasks) == 8
    assert len({task["id"] for task in tasks}) == 8
    assert all(task["category"] in CATEGORIES for task in tasks)
    assert tasks[0]["id"].startswith("DB-")
    for task in tasks:
        if task["category"] == "multi_hop":
            assert len(task["gold"]) == 2
            assert task["gold"][0]["heading_path"] != task["gold"][1]["heading_path"]
        else:
            assert len(task["gold"]) == 1


def test_generate_one_handles_skip_and_output() -> None:
    class _Checker:
        def __init__(self, result: generate.GeneratedQuestion) -> None:
            self.result = result

        async def ainvoke(self, prompt: str):
            assert "类别" in prompt and "片段" in prompt
            return self.result

    task = {
        "id": "DB-001",
        "category": "reasoning",
        "gold": [
            {
                "chunk_id": "ch_00",
                "text": "混入长文本内容，确保片段长度满足要求。" * 4,
                "doc_filename": "db.pdf",
                "heading_path": "第1章 > 1.1",
            }
        ],
    }
    template = "类别 {category} 片段 {kb_name}{doc_filename}{heading_path}{category_guide}{chunks}"
    output = generate.GeneratedQuestion(
        question="问题？", reference_answer="答案。", answer_points=["要点一"]
    )
    result = asyncio.run(
        generate.generate_one(_Checker(output), template, "教材", task)
    )
    assert result == {
        "id": "DB-001",
        "question": "问题？",
        "reference_answer": "答案。",
        "answer_points": ["要点一"],
        "category": "reasoning",
        "gold_chunk_ids": ["ch_00"],
    }

    skipped = asyncio.run(
        generate.generate_one(
            _Checker(generate.GeneratedQuestion(skip=True)),
            template,
            "教材",
            task,
        )
    )
    assert skipped is None


def test_dataset_json_roundtrip(tmp_path) -> None:
    data = _dataset(_valid_question())
    path = tmp_path / "db.json"
    path.write_text(json.dumps(data, ensure_ascii=False), encoding="utf-8")
    validate_dataset(json.loads(path.read_text(encoding="utf-8")))
