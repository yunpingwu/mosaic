"""并行解析收尾：汇总结果与状态，不读 IR、不做归一化。

parser 已经通过 DocumentBuilder.build() 产出最终 ParsedDocument 并写成 ir.json；
finalize 只负责给整批文件一个 ok/partial/failed 状态，然后交给后续阶段。
"""

from __future__ import annotations

from app.engine.core import logger
from app.engine.ingestion.pipeline.state import IngestionState, overall_status


def finalize(state: IngestionState) -> dict:
    status = overall_status(state.get("results") or [])
    logger.info(f"finalize: {len(state.get('ir_paths') or [])} 份 IR, status={status}")
    return {"status": status}
