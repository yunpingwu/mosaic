"""通用摄入流水线图。

拓扑：
    prepare → Send(文件) → 并行 parser → finalize
            → chunk → index → END

节点名就是 ``source_type``（md/txt/pdf/docx/pptx/xlsx/html/unknown）；prepare 只产出
路径分组，parser 逐文件写 ir.json，state 里不传正文。``stop_after`` 只用于
开发期测试前缀，生产默认全链路。
"""

from __future__ import annotations

from langgraph.graph import END, START, StateGraph
from langgraph.types import Send

from app.engine.config import knowledge_config
from app.engine.ingestion.nodes.chunk import chunk
from app.engine.ingestion.nodes.finalize import finalize
from app.engine.ingestion.nodes.index import index
from app.engine.ingestion.nodes.parsers import PARSERS
from app.engine.ingestion.nodes.prepare import prepare
from app.engine.ingestion.pipeline.state import IngestionState

# Option A：分析/路由暂时收进 chunk 节点内部，不单独占图节点。
_STAGES = (
    ("chunk", chunk),
    ("index", index),
)


def _route_files(state: IngestionState) -> list[Send]:
    files_by_type = state.get("files_by_type") or {}
    sends = [
        Send(
            source_type,
            {
                "paths": [path],
                "work_dir": state["work_dir"],
                "upload_dir": state.get("upload_dir", ""),
                "kb_id": state.get("kb_id", ""),
            },
        )
        for source_type, paths in files_by_type.items()
        for path in paths
    ]
    return sends or [Send("finalize", dict(state))]


def build_ingestion_graph(checkpointer=None, stop_after: str | None = None):
    """构建通用摄入图；``stop_after`` 用于分阶段测试（如 "finalize"）。"""
    # finalize 与后续节点同属一条链；stop_after 只截断链尾，不再为 finalize 单开分支。
    stages = [("finalize", finalize), *_STAGES]
    stage_names = [name for name, _ in stages]
    if stop_after is not None:
        if stop_after not in stage_names:
            raise ValueError(f"未知的 stop_after: {stop_after}")
        stages = stages[: stage_names.index(stop_after) + 1]

    builder = StateGraph(IngestionState)
    builder.add_node("prepare", prepare)
    builder.add_node("finalize", finalize)

    for node_name, parser in PARSERS.items():
        builder.add_node(node_name, parser)
        builder.add_edge(node_name, "finalize")

    builder.add_edge(START, "prepare")
    builder.add_conditional_edges("prepare", _route_files)

    for name, node_fn in stages[1:]:
        builder.add_node(name, node_fn)
    for (previous, _), (name, _) in zip(stages, stages[1:], strict=False):
        builder.add_edge(previous, name)
    builder.add_edge(stages[-1][0], END)

    return builder.compile(checkpointer=checkpointer).with_config(max_concurrency=knowledge_config.concurrency)
