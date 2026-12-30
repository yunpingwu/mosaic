"""以题为单位汇总检索结果，无须连接知识库或模型。"""

import argparse
import csv
import json
import math
from collections import defaultdict
from pathlib import Path
from statistics import fmean

from .schema import text_sha1


def fingerprint(row):
    return text_sha1(json.dumps(row, ensure_ascii=False, sort_keys=True))


def join_judgments(rows, path):
    items = [json.loads(line) for line in path.read_text().splitlines()]
    by_id = {item["id"]: item for item in items}
    if len(items) != len(by_id) or set(by_id) != {row["id"] for row in rows}:
        raise ValueError("语义评分题号不完整或重复")
    if len({item["model"] for item in items}) != 1:
        raise ValueError("裁判模型不一致")
    for row in rows:
        item = by_id[row["id"]]
        if item["fingerprint"] != fingerprint(row):
            raise ValueError(f"{row['id']} 评分与检索结果不匹配")
        for name in ("context_precision", "context_recall"):
            value = item[name]
            if not math.isfinite(value) or not 0 <= value <= 1:
                raise ValueError(name)
            row[name] = value
    return items[0]["model"]


def scores(row):
    gold = set(row["gold_chunk_ids"])
    candidates = row["candidate_ids"]
    before = candidates[: row["k"]]
    after = row["retrieved_ids"][: row["k"]]

    def recall(ids):
        return len(gold.intersection(ids)) / len(gold)

    def rr(ids):
        return next((1 / r for r, cid in enumerate(ids, 1) if cid in gold), 0.0)

    equivalent = row["equivalent"]
    return {
        "pool_recall": recall(candidates),
        "before_recall": recall(before),
        "before_rr": rr(before),
        "recall": recall(after),
        "rr": rr(after),
        "complete": int(gold.issubset(after)),
        "same_text_recall": recall([equivalent.get(cid, cid) for cid in after]),
    }


def read_rows(path):
    rows = [json.loads(line) for line in path.read_text().splitlines()]
    errors = [r["id"] for r in rows if "error" in r]
    if errors:
        raise ValueError(f"有失败记录，不能作为完整结果: {errors}")
    if not rows or len({r["id"] for r in rows}) != len(rows):
        raise ValueError("输入为空或题号重复")
    configs = set()
    for r in rows:
        limits = r.get("limits")
        if limits is not None:
            expected_k = limits["cross" if len(r.get("kb_keys", [])) > 1 else "single"]
            if r["k"] != expected_k or len(r["retrieved_ids"]) > expected_k:
                raise ValueError(f"{r['id']} 返回条数与检索范围不匹配")
            if len(r["recalled_ids"]) > limits["retrieval"] or r["candidate_ids"] != r["recalled_ids"][: limits["rerank"]]:
                raise ValueError(f"{r['id']} 候选池不匹配")
        policy = tuple(sorted(limits.items())) if limits is not None else r["k"]
        configs.add((r["embedding"], r["reranker"], policy, r.get("keep_first", 0), r.get("source_mode", "text")))
    if len(configs) != 1:
        raise ValueError("不同配置不能混合汇总")
    return rows


def diagnostics(row):
    metrics = scores(row)
    if "limits" in row:
        gold = set(row["gold_chunk_ids"])
        metrics["retrieval_recall"] = len(gold.intersection(row["recalled_ids"])) / len(gold)
        metrics["recall_at_5"] = len(gold.intersection(row["retrieved_ids"][:5])) / len(gold)
        metrics["complete_at_5"] = int(gold.issubset(row["retrieved_ids"][:5]))
    if "before_source_ids" in row:
        first = row["retrieved_ids"][:1]
        metrics["first_hit"] = int(bool(set(first).intersection(row["gold_chunk_ids"])))
        metrics["first_doc_hit"] = int(bool(set(row["retrieved_doc_ids"][:1]).intersection(row["gold_doc_ids"])))
        metrics["source_reordered"] = int(row["before_source_ids"] != row["retrieved_ids"])
        metrics["before_source_rr"] = scores({**row, "retrieved_ids": row["before_source_ids"]})["rr"]
    if "retrieved_contexts" in row:
        contexts = row["retrieved_contexts"][: row["k"]]
        metrics["duplicate_slots"] = len(contexts) - len(set(contexts))
    if "context_precision" in row:
        metrics.update(context_precision=row["context_precision"], context_recall=row["context_recall"])
    return metrics


def write_details(rows, path):
    """只输出题号与分数，便于筛查错误，避免在报告复制原始文段。"""
    with path.open("x", newline="", encoding="utf-8-sig") as f:
        writer = csv.DictWriter(f, fieldnames=["id", "kb", "category", *diagnostics(rows[0])])
        writer.writeheader()
        for row in rows:
            writer.writerow({"id": row["id"], "kb": row["kb"], "category": row["category"], **diagnostics(row)})


def summarize(rows):
    groups = defaultdict(list)
    for r in rows:
        metrics = diagnostics(r)
        keys = ["all", r["kb"], r["category"], f"gold_{len(r['gold_chunk_ids'])}"]
        if len(r.get("gold_doc_ids", [])) == 1 and r["kb"] in {"policy_travel", "doc_postgresql", "report_huawei"}:
            keys.append("single_version")
        if r["kb"] != "cross_kb":
            keys.append(r["kb"].split("_")[0])
        for key in dict.fromkeys(keys):
            groups[key].append(metrics)
    result = {}
    for key, items in groups.items():
        means = {name: round(fmean(m[name] for m in items), 6) for name in items[0]}
        result[key] = {"n": len(items), **means}
    return result


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("input", type=Path)
    parser.add_argument("--expected", type=int)
    parser.add_argument("--judgments", type=Path)
    parser.add_argument("--details", type=Path, help="输出逐题 CSV（不含文段）")
    args = parser.parse_args()
    rows = read_rows(args.input)
    if args.expected is not None and len(rows) != args.expected:
        parser.error(f"预期 {args.expected} 题，实有 {len(rows)} 题")
    config = {key: rows[0][key] for key in ("embedding", "reranker", "k")}
    if "limits" in rows[0]:
        config.pop("k")
        config["limits"] = rows[0]["limits"]
    config["keep_first"] = rows[0].get("keep_first", 0)
    config["source_mode"] = rows[0].get("source_mode", "text")
    if args.judgments:
        config["judge"] = join_judgments(rows, args.judgments)
    if args.details:
        write_details(rows, args.details)
    print(json.dumps({**config, "groups": summarize(rows)}, indent=2))


if __name__ == "__main__":
    main()
