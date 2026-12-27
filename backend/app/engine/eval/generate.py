"""从已入库知识库采样 chunk，调用 LLM 生成评测题集（只出题）。

用法（backend/ 下）：``uv run python -m app.engine.eval.generate [--kb kb_key ...]``。
KB 与 collection 的映射来自一次性摄入脚本写的 ``.agent/kb_manifest.json``（不入库），
题集 JSON 落在本包 ``datasets/`` 下，随代码入库。
"""

from __future__ import annotations

import argparse
import asyncio
import json
import random
import re
from collections import defaultdict
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

from pydantic import BaseModel, Field

from app.engine.config import deepseek_config, llm_config
from app.engine.core import logger
from app.engine.core.load_prompt import load_prompt
from app.engine.infra import milvus_client
from app.engine.infra.llm import bind_structured_output, get_llm_client

from .schema import GOLD_POLICY, QUESTION_PREFIXES, SCHEMA_VERSION, text_sha1, validate_dataset

PACKAGE_DIR = Path(__file__).resolve().parent
PROMPTS_DIR = PACKAGE_DIR / "prompts"
DATASETS_DIR = PACKAGE_DIR / "datasets"
DEFAULT_MANIFEST = PACKAGE_DIR.parents[3] / ".agent" / "kb_manifest.json"
DATASET_REVISION = "2026-12-27.1"
QUERY_BATCH = 2048
MIN_VISIBLE_CHARS = 80

CATEGORY_GUIDES = {
    "lexical": "用口语化或与原文不同的措辞提问，考察词面/语义对齐。",
    "confusable": "围绕易混淆的型号、概念或参数设问，答案需依据片段准确区分。",
    "multi_hop": "综合给定的两段片段作答，问题必须同时依赖两段信息。",
    "reasoning": "需要理解、比较或解释原因，不能只靠关键词定位答案。",
    "procedure": "询问操作步骤、配置流程或排障方法。",
}
# 教材偏概念理解，手册偏操作流程；新四类按资料性质单独配比
CATEGORY_WEIGHTS = {
    "textbook": {"lexical": 0.20, "confusable": 0.15, "multi_hop": 0.20, "reasoning": 0.30, "procedure": 0.15},
    "device": {"lexical": 0.15, "confusable": 0.15, "multi_hop": 0.15, "reasoning": 0.20, "procedure": 0.35},
    "policy": {"lexical": 0.15, "confusable": 0.25, "multi_hop": 0.20, "reasoning": 0.25, "procedure": 0.15},
    "report": {"lexical": 0.15, "confusable": 0.20, "multi_hop": 0.25, "reasoning": 0.30, "procedure": 0.10},
    "postgres": {"lexical": 0.10, "confusable": 0.20, "multi_hop": 0.20, "reasoning": 0.25, "procedure": 0.25},
    "paper": {"lexical": 0.10, "confusable": 0.20, "multi_hop": 0.30, "reasoning": 0.30, "procedure": 0.10},
}
KB_WEIGHT_PRESET = {
    "policy_travel": "policy",
    "report_huawei": "report",
    "doc_postgresql": "postgres",
    "paper_multihop": "paper",
}
# 英文论文用英文出题，其余保持中文
QUESTION_LANGUAGES = {"paper_multihop": "英文"}
# 缺省出题指令；同主题多版本文库要求题面写明所问版本
DEFAULT_EXTRA_INSTRUCTION = "无额外要求。"
KB_EXTRA_INSTRUCTIONS = {
    "policy_travel": (
        "同一文件存在 2021 版与 2024 版：题目必须写明所问版本（如“2021 版”“2024 版”或对应文号），"
        "依据来源文件名中的版本信息即可；需要对比时明确写出两个版本。"
    ),
    "report_huawei": (
        "同一公司有 2023 年与 2024 年年度报告：题目必须写明所问年度（如“2023 年”“2024 年”），"
        "可依据来源文件名中的年份；跨年题要同时给出两个年度的口径或数据。"
    ),
    "doc_postgresql": (
        "同一手册有 PostgreSQL 16 与 PostgreSQL 17 两个版本：题目必须写明所问版本"
        "（如“PostgreSQL 16”“PostgreSQL 17”），可依据来源文件名中的版本号；跨版本题要明确要求比较 16 与 17。"
    ),
    "paper_multihop": (
        "两篇英文论文为 HotpotQA 与 MuSiQue：题目用英文；涉及论文比较时必须写出论文名"
        "（HotpotQA / MuSiQue），也可依据来源文件名。"
    ),
}
_PLACEHOLDER_RE = re.compile(r"【图[^】]*】")


class GeneratedQuestion(BaseModel):
    skip: bool = Field(default=False, description="片段无可靠出题价值时置 true")
    question: str = Field(default="")
    reference_answer: str = Field(default="")
    answer_points: list[str] = Field(default_factory=list)


def _visible_len(text: str) -> int:
    return len(re.sub(r"\s+", "", _PLACEHOLDER_RE.sub("", text)))


def _looks_like_toc(text: str) -> bool:
    return text.count("....") >= 3 or text.count("……") >= 3


def load_chunks(collection_name: str) -> list[dict[str, Any]]:
    """用 iterator 读取 collection 的 text 块（表格在 Milvus 只存表注引用，不参与出题）。

    整本手册级集合超过 16384 行，普通 query 的 offset 窗口会报错，改用 iterator。
    """
    client = milvus_client.get_client()
    rows: list[dict[str, Any]] = []
    iterator = client.query_iterator(
        collection_name,
        filter='block_type == "text"',
        batch_size=QUERY_BATCH,
        output_fields=["id", "text", "doc_id", "heading_path", "chunk_index", "page_start"],
    )
    try:
        while True:
            try:
                batch = iterator.next()
            except StopIteration:
                break
            if not batch:
                break
            rows.extend(batch)
    finally:
        iterator.close()
    return rows


def _candidate(row: dict[str, Any], doc_names: dict[str, str]) -> dict[str, Any] | None:
    text = str(row.get("text") or "").strip()
    if _visible_len(text) < MIN_VISIBLE_CHARS or _looks_like_toc(text):
        return None
    doc_id = str(row.get("doc_id") or "")
    return {
        "chunk_id": str(row["id"]),
        "text": text,
        "doc_id": doc_id,
        "doc_filename": doc_names.get(doc_id, doc_id),
        "heading_path": str(row.get("heading_path") or ""),
        "chunk_index": int(row.get("chunk_index") or 0),
        "page_start": row.get("page_start"),
    }


def _largest_remainder(total: int, weights: dict[str, float]) -> dict[str, int]:
    raw = {key: total * weight for key, weight in weights.items()}
    counts = {key: int(value) for key, value in raw.items()}
    remainder = total - sum(counts.values())
    order = sorted(raw, key=lambda key: (raw[key] - counts[key], key), reverse=True)
    for key in order[:remainder]:
        counts[key] += 1
    return counts


def allocate_doc_counts(total: int, chunks_by_doc: dict[str, list[dict]]) -> dict[str, int]:
    """按候选 chunk 数把目标题量摊到各文档；每份文档至少 1 题（总量够时）。"""
    docs = {doc: chunks for doc, chunks in chunks_by_doc.items() if chunks}
    if not docs:
        return {}
    if total < len(docs):
        return {doc: 1 for doc in sorted(docs)[:total]}
    weights = {doc: float(len(chunks)) for doc, chunks in docs.items()}
    counts = _largest_remainder(total, weights)
    for doc, chunks in docs.items():
        counts[doc] = max(1, min(counts[doc], len(chunks)))
    # 截断到候选数后可能多出/少出几题，按候选余量回补或扣减
    diff = total - sum(counts.values())
    ordered = sorted(docs, key=lambda doc: (len(docs[doc]) - counts[doc], doc), reverse=True)
    while diff > 0:
        progressed = False
        for doc in ordered:
            if diff == 0:
                break
            if counts[doc] < len(docs[doc]):
                counts[doc] += 1
                diff -= 1
                progressed = True
        if not progressed:
            break
    while diff < 0:
        for doc in reversed(ordered):
            if diff == 0:
                break
            if counts[doc] > 1:
                counts[doc] -= 1
                diff += 1
    return counts


def _sample_doc_chunks(
    kb_key: str,
    doc: str,
    chunks: list[dict[str, Any]],
    count: int,
) -> list[dict[str, Any]]:
    """在同一文档内按一级标题轮转取样，尽量覆盖不同章节。"""
    buckets: dict[str, list[dict[str, Any]]] = defaultdict(list)
    for chunk in chunks:
        bucket = (chunk["heading_path"].split(" > ")[0] if chunk["heading_path"] else "__root__").strip()
        buckets[bucket or "__root__"].append(chunk)
    rng = random.Random(f"{kb_key}:{doc}")
    names = sorted(buckets)
    for name in names:
        buckets[name].sort(key=lambda item: item["chunk_index"])
        rng.shuffle(buckets[name])
    picked: list[dict[str, Any]] = []
    while len(picked) < count:
        progressed = False
        for name in names:
            if len(picked) >= count:
                break
            if buckets[name]:
                picked.append(buckets[name].pop())
                progressed = True
        if not progressed:
            break
    return picked


def build_tasks(
    kb_key: str,
    target: int,
    rows: list[dict[str, Any]],
    files: list[dict[str, Any]],
) -> tuple[list[dict[str, Any]], list[dict[str, Any]]]:
    """按类别配比与文档配额为每道题确定主 chunk（multi_hop 额外配第二块）。"""
    doc_names = {str(f["doc_id"]): str(f["filename"]) for f in files}
    candidates = [item for row in rows if (item := _candidate(row, doc_names)) is not None]
    if not candidates:
        raise ValueError(f"{kb_key}: 没有可用于出题的 text chunk")

    chunks_by_doc: dict[str, list[dict[str, Any]]] = defaultdict(list)
    for chunk in candidates:
        chunks_by_doc[chunk["doc_filename"]].append(chunk)

    doc_counts = allocate_doc_counts(target, chunks_by_doc)
    selected: list[dict[str, Any]] = []
    for doc in sorted(doc_counts):
        selected.extend(_sample_doc_chunks(kb_key, doc, chunks_by_doc[doc], doc_counts[doc]))
    rng = random.Random(f"{kb_key}:order")
    rng.shuffle(selected)

    preset = "device" if kb_key.startswith("dev_") else KB_WEIGHT_PRESET.get(kb_key, "textbook")
    weights = CATEGORY_WEIGHTS[preset]
    category_counts = _largest_remainder(len(selected), weights)
    categories: list[str] = []
    for category in weights:
        categories.extend([category] * category_counts[category])
    rng.shuffle(categories)

    prefix = QUESTION_PREFIXES.get(kb_key, "Q")
    tasks: list[dict[str, Any]] = []
    secondary_pool = [chunk for doc in sorted(chunks_by_doc) for chunk in chunks_by_doc[doc]]
    secondary_cursor = 0
    for index, (primary, category) in enumerate(zip(selected, categories, strict=True)):
        gold = [primary]
        if category == "multi_hop":
            # 多跳优先跨文档；先找标题最相近的段落（版本/论文同主题对照），否则轮转
            secondary = None
            other_doc_pool = [
                item for item in secondary_pool
                if item["doc_filename"] != primary["doc_filename"] and item["chunk_id"] != primary["chunk_id"]
            ]
            if other_doc_pool:
                scores = [_heading_overlap(primary["heading_path"], item["heading_path"]) for item in other_doc_pool]
                size = len(other_doc_pool)
                best = max(scores)
                pick = None
                if best > 0:
                    for step in range(size):
                        idx = (secondary_cursor + step) % size
                        if scores[idx] == best:
                            pick = idx
                            break
                if pick is None:
                    pick = secondary_cursor % size
                secondary = other_doc_pool[pick]
                secondary_cursor = (pick + 1) % size
            else:
                same_doc_pool = [
                    item for item in secondary_pool
                    if item["chunk_id"] != primary["chunk_id"]
                    and item["heading_path"] != primary["heading_path"]
                ]
                if same_doc_pool:
                    secondary = same_doc_pool[secondary_cursor % len(same_doc_pool)]
                    secondary_cursor = (secondary_cursor + 1) % len(same_doc_pool)
            if secondary is None:
                category = "reasoning"
            else:
                gold.append(secondary)
        tasks.append(
            {
                "id": f"{prefix}-{index + 1:03d}",
                "category": category,
                "gold": gold,
            }
        )
    return tasks, candidates


def _heading_overlap(left: str, right: str) -> int:
    def tokens(text: str) -> set[str]:
        return {tok for tok in re.split(r"[>\s/|:：,，（）()\[\]]+", text.lower()) if len(tok) >= 2}

    return len(tokens(left) & tokens(right))


def format_chunks(gold: list[dict[str, Any]]) -> str:
    parts = []
    for index, chunk in enumerate(gold, start=1):
        heading = chunk["heading_path"] or "未标注章节"
        parts.append(f"[片段{index}｜{chunk['doc_filename']}｜{heading}]\n{chunk['text']}")
    return "\n\n".join(parts)


async def generate_one(
    checker: Any,
    prompt_template: str,
    kb_name: str,
    task: dict[str, Any],
    language: str = "中文",
    extra_instruction: str = DEFAULT_EXTRA_INSTRUCTION,
) -> dict[str, Any] | None:
    gold = task["gold"]
    prompt = prompt_template.format(
        kb_name=kb_name,
        doc_filename=gold[0]["doc_filename"],
        heading_path=gold[0]["heading_path"] or "未标注章节",
        category=task["category"],
        category_guide=CATEGORY_GUIDES[task["category"]],
        language=language,
        extra_instruction=extra_instruction,
        chunks=format_chunks(gold),
    )
    for attempt in range(1, 4):
        try:
            result: GeneratedQuestion = await checker.ainvoke(prompt)
            break
        except Exception as exc:
            if attempt == 3:
                logger.warning(f"{task['id']} 生成失败（已重试 3 次）: {type(exc).__name__}: {exc}")
                return None
            await asyncio.sleep(2 * attempt)
    else:
        return None
    if result.skip or not result.question.strip() or not result.reference_answer.strip():
        logger.info(f"{task['id']} 被模型跳过（片段信息不足）")
        return None
    return {
        "id": task["id"],
        "question": result.question.strip(),
        "reference_answer": result.reference_answer.strip(),
        "answer_points": [point.strip() for point in result.answer_points if point.strip()],
        "category": task["category"],
        "gold_chunk_ids": [chunk["chunk_id"] for chunk in gold],
    }


async def generate_kb(
    kb_key: str,
    entry: dict[str, Any],
    *,
    out_dir: Path,
    concurrency: int,
    limit: int | None,
) -> dict[str, Any]:
    kb_name = entry["kb_name"]
    collection = entry["collection_name"]
    target = int(entry.get("question_target") or 30)
    if limit is not None:
        target = min(target, limit)
    logger.info(f"[{kb_key}] 读取 {collection} 的 chunks...")
    rows = await asyncio.to_thread(load_chunks, collection)
    # 部分 chunk 会被模型判定信息不足而跳过，多抽一些任务再截断到目标题数
    requested = target + max(10, target // 2)
    tasks, candidates = build_tasks(kb_key, requested, rows, entry.get("files") or [])
    gold_chunks = {
        chunk["chunk_id"]: {
            "doc_id": chunk["doc_id"],
            "doc_filename": chunk["doc_filename"],
            "heading_path": chunk["heading_path"],
            "page_start": chunk["page_start"],
            "text_sha1": text_sha1(chunk["text"]),
        }
        for chunk in candidates
    }
    # 只保留实际被选题引用的 gold_chunks，避免条目膨胀
    used_ids = {chunk_id for task in tasks for chunk_id in (c["chunk_id"] for c in task["gold"])}
    gold_chunks = {key: value for key, value in gold_chunks.items() if key in used_ids}

    prompt_template = load_prompt("generate_question", PROMPTS_DIR)
    client = get_llm_client(enable_thinking=False, max_retries=2, timeout=120)
    checker = bind_structured_output(client, GeneratedQuestion)
    sem = asyncio.Semaphore(concurrency)
    logger.info(f"[{kb_key}] 开始生成 {len(tasks)} 题（并发 {concurrency}）")

    language = QUESTION_LANGUAGES.get(kb_key, "中文")
    extra_instruction = KB_EXTRA_INSTRUCTIONS.get(kb_key, DEFAULT_EXTRA_INSTRUCTION)

    async def run(task: dict[str, Any]) -> dict[str, Any] | None:
        async with sem:
            return await generate_one(checker, prompt_template, kb_name, task, language, extra_instruction)

    results = await asyncio.gather(*(run(task) for task in tasks))
    questions = [item for item in results if item is not None]
    skipped = len(tasks) - len(questions)
    if len(questions) > target:
        questions = questions[:target]
    prefix = QUESTION_PREFIXES.get(kb_key, "Q")
    for index, question in enumerate(sorted(questions, key=lambda item: item["id"]), start=1):
        question["id"] = f"{prefix}-{index:03d}"
    # 被跳过/截断的题不保留其 gold 引用
    referenced = {cid for question in questions for cid in question["gold_chunk_ids"]}
    gold_chunks = {key: value for key, value in gold_chunks.items() if key in referenced}
    model_name = deepseek_config.model if llm_config.provider == "deepseek" else llm_config.model
    dataset = {
        "schema": SCHEMA_VERSION,
        "kb_key": kb_key,
        "kb_name": kb_name,
        "revision": DATASET_REVISION,
        "gold_policy": GOLD_POLICY,
        "generated_by": {"provider": llm_config.provider, "model": model_name},
        "generated_at": datetime.now(UTC).isoformat(timespec="seconds"),
        "questions": sorted(questions, key=lambda item: item["id"]),
        "gold_chunks": gold_chunks,
    }
    validate_dataset(dataset)
    out_dir.mkdir(parents=True, exist_ok=True)
    path = out_dir / f"{kb_key}.json"
    path.write_text(json.dumps(dataset, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    logger.info(f"[{kb_key}] 已生成 {len(questions)}/{len(tasks)} 题 → {path}")
    return {"kb_key": kb_key, "target": target, "attempted": len(tasks), "generated": len(questions), "skipped": skipped}


async def main() -> None:
    parser = argparse.ArgumentParser(description="从知识库 chunk 生成 ragas 兼容评测题集")
    parser.add_argument("--manifest", default=str(DEFAULT_MANIFEST))
    parser.add_argument("--out", default=str(DATASETS_DIR))
    parser.add_argument("--kb", nargs="*", default=None, help="只生成指定 kb_key")
    parser.add_argument("--concurrency", type=int, default=8)
    parser.add_argument("--limit", type=int, default=None, help="每个 KB 最多生成 N 题（小样本试跑）")
    args = parser.parse_args()

    manifest = json.loads(Path(args.manifest).read_text(encoding="utf-8"))
    entries = manifest.get("kbs") or {}
    keys = args.kb or [key for key in entries if entries[key].get("question_target")]
    missing = [key for key in keys if key not in entries]
    if missing:
        raise SystemExit(f"manifest 里没有这些 kb_key: {missing}")
    out_dir = Path(args.out)
    stats = []
    for key in keys:
        entry = entries[key]
        if not entry.get("kb_id") or not entry.get("collection_name"):
            logger.warning(f"[{key}] manifest 缺少 kb_id/collection_name，跳过")
            continue
        stats.append(
            await generate_kb(
                key,
                entry,
                out_dir=out_dir,
                concurrency=args.concurrency,
                limit=args.limit,
            )
        )
    total = sum(item["generated"] for item in stats)
    print(json.dumps({"generated": total, "per_kb": stats}, ensure_ascii=False, indent=2))


if __name__ == "__main__":
    asyncio.run(main())
