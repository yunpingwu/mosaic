"""结构化产物工具：从 Deck/文档/表格模型生成新文件。

与 ``tools/templates.py`` 的分工：
- 这里从结构化模型生成设计型交付物；
- ``templates`` 负责读用户模板并填充已有文件；
- ``artifact_export`` 只做已有文件的格式转换/快速导出。
"""

from __future__ import annotations

from pathlib import Path
from typing import Annotated

from langgraph.prebuilt import InjectedState

from app.engine.assistant.exporters import (
    Deck,
    Document,
    ExportError,
    Workbook,
    render_deck,
    render_workbook,
)
from app.engine.assistant.tools import files as file_tools
from app.engine.assistant.tools.receipts import receipt_tool
from app.engine.assistant.verification import verify_office
from app.engine.assistant.word_source import publish_word
from app.engine.assistant.workspace.changes import digest, receipt
from app.engine.core import logger
from app.engine.trace import mark_tool


def _rel_path(output: Path, workspace: str | None, task_id: str | None) -> str:
    root = (file_tools.MATERIAL_ROOT / (workspace or "") / (task_id or "")).resolve()
    try:
        return output.relative_to(root).as_posix()
    except ValueError:
        return output.name


CREATION_DEFAULTS = {"deck_create": "deck.pptx", "document_create": "report.docx", "workbook_create": "workbook.xlsx"}


def creation_name(tool: str, output_name: str) -> str:
    default = CREATION_DEFAULTS[tool]
    name = output_name.strip() or default
    return name if Path(name).suffix else name + Path(default).suffix


@receipt_tool
async def deck_create(
    deck: Deck,
    output_name: str = "deck.pptx",
    workspace: Annotated[str | None, InjectedState("workspace")] = None,
    task_id: Annotated[str | None, InjectedState("task_id")] = None,
) -> tuple[str, dict]:
    """从结构化 deck 生成 PPTX（封面/章节/要点/两栏/表格/引用/图片/图文/结尾）。

    从零制作演示文稿优先用本工具；Markdown → artifact_export 只适合快速草稿。
    deck 结构：{title, subtitle?, theme?, slides:[...]}；每页 layout 取
    cover/section/bullets/two_col/table/quote/image/image_text/closing，字段见参数 schema。
    image/image_text 页的 image 填 image_import 返回的相对路径。
    单页内容超限会返回可修正的提示，按提示拆页/精简后重试。
    """
    name = creation_name("deck_create", output_name)
    if Path(name).suffix.lower() != ".pptx":
        return f"（输出文件需以 .pptx 结尾：{output_name!r}）", {}
    try:
        output = file_tools._resolve(workspace, task_id, name)
        asset_root = file_tools._sandbox_root(workspace, task_id)
    except ValueError as exc:
        return f"（输出文件名非法：{exc}）", {}

    try:
        before = digest(output)
        result = render_deck(deck, output, asset_root=asset_root)
    except ExportError as exc:
        return f"（PPT 生成失败：{exc}）", {}

    rel_path = _rel_path(output, workspace, task_id)
    content = f"已生成 PPT：{rel_path}（{result['slides']} 页，主题 {result['theme']}，{output.stat().st_size} 字节）"
    artifact = {
        **receipt(file_tools._sandbox_root(workspace, task_id), output, before),
        "path": str(output),
        "rel_path": rel_path,
        "filename": output.name,
        "format": "pptx",
        "verification": verify_office(output, deck),
        "slides": result["slides"],
        "theme": result["theme"],
    }
    mark_tool(filename=output.name, slides=result["slides"], theme=result["theme"])
    logger.info(f"deck_create → {rel_path} ({result['slides']} slides, {result['theme']})")
    return content, artifact


@receipt_tool
async def document_create(
    document: Document,
    output_name: str = "report.docx",
    workspace: Annotated[str | None, InjectedState("workspace")] = None,
    task_id: Annotated[str | None, InjectedState("task_id")] = None,
) -> tuple[str, dict]:
    """从结构化文档生成 DOCX（A4 封面/目录/章节/段落/列表/表格/引用/代码/图片/分页）。

    从零写报告优先用本工具；Markdown → artifact_export 只适合快速草稿。
    document 结构：{title, subtitle?, author?, date?, theme?, toc?, sections:[...]}；
    每章 heading + level(1-3) + blocks，blocks 支持 paragraph/bullets/numbered/
    table/quote/code/image/page_break；image 块填 image_import 返回的相对路径，
    可选 caption 与 width_cm(4-16)。
    """
    name = creation_name("document_create", output_name)
    if Path(name).suffix.lower() != ".docx":
        return f"（输出文件需以 .docx 结尾：{output_name!r}）", {}
    try:
        output = file_tools._resolve(workspace, task_id, name)
        asset_root = file_tools._sandbox_root(workspace, task_id)
    except ValueError as exc:
        return f"（输出文件名非法：{exc}）", {}

    try:
        with file_tools._lock_for(output):
            before = digest(output)
            result = publish_word(asset_root, output, document)
    except (ExportError, ValueError) as exc:
        return f"（DOCX 生成失败：{exc}）", {}

    rel_path = _rel_path(output, workspace, task_id)
    content = (
        f"已生成 DOCX：{rel_path}（{result['sections']} 章，主题 {result['theme']}，"
        f"{output.stat().st_size} 字节）"
    )
    artifact = {
        **receipt(file_tools._sandbox_root(workspace, task_id), output, before),
        "path": str(output),
        "rel_path": rel_path,
        "filename": output.name,
        "format": "docx",
        **result,
    }
    mark_tool(filename=output.name, sections=result["sections"], theme=result["theme"])
    logger.info(f"document_create → {rel_path} ({result['sections']} sections, {result['theme']})")
    return content, artifact


@receipt_tool
async def workbook_create(
    workbook: Workbook,
    output_name: str = "workbook.xlsx",
    workspace: Annotated[str | None, InjectedState("workspace")] = None,
    task_id: Annotated[str | None, InjectedState("task_id")] = None,
) -> tuple[str, dict]:
    """从结构化工作簿生成 XLSX（多 sheet、列类型、数字格式、公式、汇总、冻结、筛选）。

    从零做表格优先用本工具；Markdown → artifact_export 只适合快速草稿。
    workbook 结构：{title?, theme?, sheets:[{name, columns:[...], rows, footer_rows?}]}；
    columns 的 type 取 text/integer/number/currency/percent/date；以 ``=`` 开头的
    字符串按公式写入，由 Excel/LibreOffice 打开时计算。
    """
    name = creation_name("workbook_create", output_name)
    if Path(name).suffix.lower() != ".xlsx":
        return f"（输出文件需以 .xlsx 结尾：{output_name!r}）", {}
    try:
        output = file_tools._resolve(workspace, task_id, name)
    except ValueError as exc:
        return f"（输出文件名非法：{exc}）", {}

    try:
        before = digest(output)
        result = render_workbook(workbook, output)
    except ExportError as exc:
        return f"（XLSX 生成失败：{exc}）", {}

    rel_path = _rel_path(output, workspace, task_id)
    content = (
        f"已生成 XLSX：{rel_path}（{result['sheets']} 个工作表，{result['rows']} 行数据，"
        f"主题 {result['theme']}，{output.stat().st_size} 字节）"
    )
    if result["warnings"]:
        content += "\n" + "\n".join(f"- {warning}" for warning in result["warnings"])
    artifact = {
        **receipt(file_tools._sandbox_root(workspace, task_id), output, before),
        "path": str(output),
        "rel_path": rel_path,
        "filename": output.name,
        "format": "xlsx",
        "verification": verify_office(output, workbook),
        "sheets": result["sheets"],
        "rows": result["rows"],
        "warnings": result["warnings"],
        "theme": result["theme"],
    }
    mark_tool(filename=output.name, sheets=result["sheets"], theme=result["theme"])
    logger.info(f"workbook_create → {rel_path} ({result['sheets']} sheets, {result['rows']} rows)")
    return content, artifact


__all__ = ["deck_create", "document_create", "workbook_create"]
