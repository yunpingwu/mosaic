"""将硅基流动稠密嵌入适配到 LangGraph Store 的同步和异步接口。"""

from __future__ import annotations

from langchain_core.embeddings import Embeddings

from .embedding import agenerate_embeddings, generate_embeddings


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
