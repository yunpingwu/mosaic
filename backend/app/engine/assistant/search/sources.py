"""请求内文档来源解析。目录只供本地调序和私有引用卡片使用。"""

import asyncio
import re
import unicodedata
from collections import defaultdict
from collections.abc import Awaitable, Callable
from contextvars import ContextVar

from app.engine.core import logger

DocKey = tuple[str, str]
Directory = dict[DocKey, str]
Lookup = Callable[[set[DocKey]], Awaitable[Directory]]
document_lookup: ContextVar[Lookup | None] = ContextVar("document_lookup", default=None)


def doc_key(hit: dict) -> DocKey:
    return str(hit.get("_kb_id") or ""), str((hit.get("entity") or hit).get("doc_id") or "")


async def lookup_sources(hits: list[dict]) -> Directory:
    lookup = document_lookup.get()
    keys = {doc_key(hit) for hit in hits}
    keys = {key for key in keys if all(key)}
    if not lookup or not keys:
        return {}
    try:
        names = await asyncio.wait_for(lookup(keys), timeout=1.0)
        return {key: name.replace("\\", "/").rsplit("/", 1)[-1] for key, name in names.items() if key in keys and name}
    except Exception as exc:
        logger.warning(f"文档目录不可用，保留原排序: {type(exc).__name__}")
        return {}


def _normalize(value: str) -> str:
    return unicodedata.normalize("NFKC", value).casefold()


# 避免从页码、年份、日期或任意孤立数字推断版本。
_YEAR = re.compile(r"(?<!\d)((?:19|20)\d{2})(?!\d)")
_EDITION = re.compile(r"(?<!\d)((?:19|20)\d{2})\s*年?\s*(?:版|修订|年度报告|年报|报告)")
_PRODUCT = re.compile(r"(?<![a-z0-9])([a-z]{3,})[ _-]*v?(\d{1,3}(?:\.\d+)*)(?![\d.a-z])")
_MODEL = re.compile(r"(?<![a-z0-9])(?=[a-z0-9-]*\d)[a-z][a-z0-9]*(?:-[a-z0-9]+)*(?![a-z0-9])")
_COMPARE = re.compile(r"(?:(?<![a-z0-9])\d+|版)\s*(?:和|与|及|、|至|到|对比|相比|vs\.?|and|[/~–-])\s*v?\d")


def _target(query: str, names: dict[str, str]) -> str | None:
    """只接受可唯一定位的文件、版次、产品版本或型号。多目标不调序。"""
    q = _normalize(query)
    if _COMPARE.search(q) or len(set(_YEAR.findall(q))) > 1:
        return None
    years = set(_EDITION.findall(q))
    versions = set(_PRODUCT.findall(q))
    models = {m for m in _MODEL.findall(q) if len(m) >= 4}
    if len({product for product, _ in versions}) < len(versions):
        return None
    matches = set()
    for doc, name in names.items():
        name = _normalize(name)
        if not name or name.startswith("历史文档 ") or name == doc or re.fullmatch(r"[0-9a-f]{16,}(?:\.\w+)?", name):
            return None
        stem = re.sub(r"\.[a-z0-9]{1,6}$", "", name)
        if (
            (len(name) >= 5 and name in q)
            or years.intersection(_EDITION.findall(name))
            or versions.intersection(_PRODUCT.findall(stem))
            or models.intersection(_MODEL.findall(name))
        ):
            matches.add(doc)
    return next(iter(matches)) if len(matches) == 1 else None


def order_sources(query: str, hits: list[dict], directory: Directory) -> list[dict]:
    """在同一库的既有位置内稳定调序，不增删证据，不跨库挤占名额。"""
    groups = defaultdict(list)
    result = list(hits)
    for index, hit in enumerate(hits):
        groups[doc_key(hit)[0]].append(index)
    for kb, slots in groups.items():
        docs = {doc_key(hits[i])[1] for i in slots}
        if not kb or not all(docs) or len(docs) < 2:
            continue
        names = {doc: directory.get((kb, doc), "") for doc in docs}
        target = _target(query, names)
        if target:
            ordered = sorted((hits[i] for i in slots), key=lambda h: doc_key(h)[1] != target)
            for i, hit in zip(slots, ordered, strict=True):
                result[i] = hit
    return result
