"""知识库评测题集契约：字段校验与类别词表（纯函数，不依赖 Milvus/LLM/ragas）。

题集字段对齐 ragas ``SingleTurnSample`` 的检索侧口径：``question`` → ``user_input``，
``reference_answer`` → ``reference``，``gold_chunk_ids`` → ``reference_context_ids``。
gold chunk 不存正文，只存 id 与正文 sha1，评测时按 id 从 Milvus 取回并校验没漂移。
"""

from __future__ import annotations

import hashlib
from typing import Any

SCHEMA_VERSION = 1
CATEGORIES = ("lexical", "confusable", "multi_hop", "reasoning", "procedure", "multi_intent")
GOLD_POLICY = "直接证据集合；每题保留支撑参考答案的主 chunk，未做全库穷举相关性标注。"
QUESTION_PREFIXES = {
    "textbook_co_wangdao": "COW",
    "textbook_clang": "CL",
    "textbook_itpm": "PM",
    "textbook_os": "OS",
    "textbook_db": "DB",
    "textbook_ds": "DS",
    "textbook_ml": "ML",
    "textbook_co_bai": "COB",
    "textbook_cn": "CN",
    "dev_laptop": "LAP",
    "dev_desktop": "DSK",
    "dev_tablet": "TAB",
    "dev_monitor": "MON",
    "dev_printer": "PRN",
    "dev_network": "NET",
    "dev_other": "OTH",
    "policy_travel": "TRV",
    "report_huawei": "HW",
    "doc_postgresql": "PG",
    "paper_multihop": "MH",
}


def text_sha1(text: str) -> str:
    return hashlib.sha1(text.encode("utf-8")).hexdigest()


def validate_dataset(data: dict[str, Any]) -> None:
    """校验题集结构；任何不合法项直接抛 ValueError，避免坏数据静默进入评测。"""
    if data.get("schema") != SCHEMA_VERSION:
        raise ValueError(f"题集 schema 必须是 {SCHEMA_VERSION}，实际 {data.get('schema')!r}")
    if not str(data.get("kb_key") or "").strip():
        raise ValueError("题集缺少 kb_key")
    questions = data.get("questions")
    if not isinstance(questions, list) or not questions:
        raise ValueError("题集 questions 必须是非空列表")
    gold_chunks = data.get("gold_chunks")
    if not isinstance(gold_chunks, dict) or not gold_chunks:
        raise ValueError("题集 gold_chunks 必须是非空字典")

    seen_ids: set[str] = set()
    for index, question in enumerate(questions):
        qid = str(question.get("id") or "").strip()
        if not qid or qid in seen_ids:
            raise ValueError(f"第 {index} 题 id 缺失或重复: {qid!r}")
        seen_ids.add(qid)
        for field in ("question", "reference_answer"):
            if not str(question.get(field) or "").strip():
                raise ValueError(f"{qid}: {field} 不能为空")
        points = question.get("answer_points")
        if not isinstance(points, list) or not points or not all(str(p).strip() for p in points):
            raise ValueError(f"{qid}: answer_points 必须是非空字符串列表")
        category = question.get("category")
        if category not in CATEGORIES:
            raise ValueError(f"{qid}: category 非法: {category!r}")
        gold_ids = question.get("gold_chunk_ids")
        if not isinstance(gold_ids, list) or not gold_ids:
            raise ValueError(f"{qid}: gold_chunk_ids 不能为空")
        if len(set(gold_ids)) != len(gold_ids):
            raise ValueError(f"{qid}: 重复的 gold_chunk_ids")
        if category in ("multi_hop", "multi_intent") and len(gold_ids) < 2:
            raise ValueError(f"{qid}: 双证据题缺少证据")
        if data["kb_key"] == "cross_kb":
            keys = question.get("kb_keys")
            if not isinstance(keys, list) or len(set(keys)) < 2 or len(set(keys)) != len(keys):
                raise ValueError(f"{qid}: 跨库 kb_keys 非法")
            if set(keys) != {gold_chunks.get(cid, {}).get("kb_key") for cid in gold_ids}:
                raise ValueError(f"{qid}: 跨库证据与 kb_keys 不匹配")
        elif "kb_keys" in question:
            raise ValueError(f"{qid}: 单库题不能指定 kb_keys")
        for chunk_id in gold_ids:
            if chunk_id not in gold_chunks:
                raise ValueError(f"{qid}: gold chunk {chunk_id!r} 不在 gold_chunks 索引里")
    referenced = {cid for question in questions for cid in question["gold_chunk_ids"]}
    stale = set(gold_chunks) - referenced
    if stale:
        raise ValueError(f"gold_chunks 存在未被任何题目引用的条目: {sorted(stale)[:3]}")
