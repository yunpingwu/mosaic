"""结构化产物工具：从 Deck/文档/表格模型生成新文件。

与 ``tools/templates.py`` 的分工：
- 这里从结构化模型生成设计型交付物；
- ``templates`` 负责读用户模板并填充已有文件；
- ``artifact_export`` 只做已有文件的格式转换/快速导出。
"""

from __future__ import annotations

from pathlib import Path
from typing import Annotated

from langchain_core.tools import tool
from langgraph.prebuilt import InjectedState

from app.engine.assistant.exporters import Deck, ExportError, render_deck
from app.engine.assistant.tools import files as file_tools
from app.engine.core import logger
from app.engine.trace import mark_tool


def _rel_path(output: Path, workspace: str | None, task_id: str | None) -> str:
    root = (file_tools.MATERIAL_ROOT / (workspace or "") / (task_id or "")).resolve()
    try:
        return output.relative_to(root).as_posix()
    except ValueError:
        return output.name


@tool(response_format="content_and_artifact")
async def deck_create(
    deck: Deck,
    output_name: str = "deck.pptx",
    workspace: Annotated[str | None, InjectedState("workspace")] = None,
    task_id: Annotated[str | None, InjectedState("task_id")] = None,
) -> tuple[str, dict]:
    """从结构化 deck 生成 PPTX（封面/章节/要点/两栏/表格/引用/结尾）。

    从零制作演示文稿优先用本工具；Markdown → artifact_export 只适合快速草稿。
    deck 结构：{title, subtitle?, theme?, slides:[...]}；每页 layout 取
    cover/section/bullets/two_col/table/quote/closing，字段见参数 schema。
    单页内容超限会返回可修正的提示，按提示拆页/精简后重试。
    """
    name = output_name.strip() or "deck.pptx"
    if not Path(name).suffix:
        name += ".pptx"
    if Path(name).suffix.lower() != ".pptx":
        return f"（输出文件需以 .pptx 结尾：{output_name!r}）", {}
    try:
        output = file_tools._resolve(workspace, task_id, name)
    except ValueError as exc:
        return f"（输出文件名非法：{exc}）", {}

    try:
        result = render_deck(deck, output)
    except ExportError as exc:
        return f"（PPT 生成失败：{exc}）", {}

    rel_path = _rel_path(output, workspace, task_id)
    content = f"已生成 PPT：{rel_path}（{result['slides']} 页，主题 {result['theme']}，{output.stat().st_size} 字节）"
    artifact = {
        "type": "artifact",
        "path": str(output),
        "rel_path": rel_path,
        "filename": output.name,
        "format": "pptx",
        "slides": result["slides"],
        "theme": result["theme"],
    }
    mark_tool(filename=output.name, slides=result["slides"], theme=result["theme"])
    logger.info(f"deck_create → {rel_path} ({result['slides']} slides, {result['theme']})")
    return content, artifact


__all__ = ["deck_create"]
