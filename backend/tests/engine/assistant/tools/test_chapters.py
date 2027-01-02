"""knowledge_outline 工具格式化测试：桩掉 Milvus 聚合，只验证输出结构与失败抛点。"""

import asyncio

import pytest

from app.engine.assistant.tools.implementations import knowledge

_KB = {"kb_id": "kb_c", "name": "C语言程序设计", "collection_name": "tb_c", "document_count": 3}


def test_knowledge_outline_formatting(monkeypatch) -> None:
    def _fake_list(collection_name: str) -> list[dict]:
        assert collection_name == "tb_c"
        return [
            {"chapter": "第1章 绪论", "sections": ["1.1 概述"]},
            {"chapter": "第2章 数据类型", "sections": []},
        ]

    monkeypatch.setattr(knowledge, "_list_chapters", _fake_list)
    out, _ = asyncio.run(
        knowledge.knowledge_outline.coroutine(kb_catalog=[_KB], default_kb_id="kb_c")
    )
    assert "《C语言程序设计》" in out
    assert "- 第1章 绪论（1.1 概述）" in out
    assert "- 第2章 数据类型" in out


def test_knowledge_outline_empty(monkeypatch) -> None:
    monkeypatch.setattr(knowledge, "_list_chapters", lambda _: [])
    out, _ = asyncio.run(
        knowledge.knowledge_outline.coroutine(
            kb_catalog=[{**_KB, "kb_id": "kb_x", "collection_name": "tb_x"}],
            default_kb_id="kb_x",
        )
    )
    assert "未查到章节结构" in out


def test_knowledge_outline_output_is_bounded(monkeypatch) -> None:
    """章节名来自 PDF 解析产物：整块进外部资料边界。"""
    monkeypatch.setattr(
        knowledge,
        "_list_chapters",
        lambda _: [{"chapter": "第1章 绪论", "sections": ["1.1 概述"]}],
    )
    out, _ = asyncio.run(
        knowledge.knowledge_outline.coroutine(kb_catalog=[_KB], default_kb_id="kb_c")
    )

    assert out.startswith("〔外部资料·章节 ") and out.endswith("〕")
    assert "- 第1章 绪论（1.1 概述）" in out


def test_knowledge_outline_without_kb_returns_hint() -> None:
    """没有知识库：不查 Milvus，返回一句提示。"""
    out, _ = asyncio.run(knowledge.knowledge_outline.coroutine())
    assert "还没有知识库" in out


def test_knowledge_outline_upstream_failure_raises(monkeypatch) -> None:
    """Milvus 不可用抛带说明的异常，由图上官方中间件兜成模型可见文本。"""

    def _boom(_name: str) -> list[dict]:
        raise RuntimeError("milvus 连接超时")

    monkeypatch.setattr(knowledge, "_list_chapters", _boom)
    with pytest.raises(RuntimeError, match="章节结构查询失败"):
        asyncio.run(
            knowledge.knowledge_outline.ainvoke(
                {"kb_catalog": [_KB], "default_kb_id": "kb_c"}
            )
        )
