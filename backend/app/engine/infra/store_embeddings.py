"""把本地 BGE-M3 适配成 LangGraph Store 需要的 Embeddings 接口。

Store 的异步路径会调 ``aembed_documents``，回填脚本/同步路径会调
``embed_documents``；两边都必须存在。dense 向量与知识库检索共用同一模型和
攒批器，不额外加载一份模型。
"""

from __future__ import annotations

from langchain_core.embeddings import Embeddings

from app.engine.ml.embedding import agenerate_embeddings, generate_embeddings


class BgeM3Embeddings(Embeddings):
    """只取 dense 通道：Store 的向量表字段是 ``vector(dims)``。"""

    def embed_documents(self, texts: list[str]) -> list[list[float]]:
        return generate_embeddings(texts)["dense"]

    def embed_query(self, text: str) -> list[float]:
        return generate_embeddings([text])["dense"][0]

    async def aembed_documents(self, texts: list[str]) -> list[list[float]]:
        return (await agenerate_embeddings(texts))["dense"]

    async def aembed_query(self, text: str) -> list[float]:
        return (await agenerate_embeddings([text]))["dense"][0]


__all__ = ["BgeM3Embeddings"]
