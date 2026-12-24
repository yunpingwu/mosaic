"""模板与导出工具：检查模板结构、按结构化数据填充、导出产物。

填充/导出都是确定性服务；模型只传 attachment_id/source/output 与 JSON payload，
不接触 XML/OOXML。输出落在任务沙箱，HITL 确认后才写用户可见文件。
"""

from __future__ import annotations

from pathlib import Path
from typing import Annotated, Any

from langgraph.prebuilt import InjectedState

from app.engine.assistant.exporters import ExportError, export_artifact
from app.engine.assistant.templates import TemplateError, fill_template, inspect_template
from app.engine.assistant.tools import files as file_tools
from app.engine.assistant.tools.attachments import resolve_attachment
from app.engine.assistant.tools.receipts import receipt_tool
from app.engine.assistant.workspace.changes import digest, receipt
from app.engine.core import logger
from app.engine.core.safety import wrap_untrusted
from app.engine.trace import mark_tool


def _rel_path(output: Path, workspace: str | None, task_id: str | None) -> str:
    root = (file_tools.MATERIAL_ROOT / (workspace or "") / (task_id or "")).resolve()
    try:
        return output.relative_to(root).as_posix()
    except ValueError:
        return output.name


def filled_name(source: str, output_name: str | None) -> str:
    suffix = Path(source).suffix.lower()
    if output_name and Path(output_name).suffix.lower() != suffix:
        return str(Path(output_name).with_suffix(suffix))
    return output_name or f"filled_{Path(source).stem}{suffix}"


def exported_name(source: str, target: str, output_name: str | None) -> str:
    name = output_name or f"{Path(source).stem}_export.{target}"
    return name if Path(name).suffix else f"{name}.{target}"


def _format_schema(ref: dict, schema: dict) -> str:
    lines = [f"《{ref.get('filename', '')}》模板结构（{schema.get('kind', '')}）"]
    placeholders = schema.get("placeholders") or []
    if placeholders:
        lines.append("占位符：")
        for item in placeholders[:30]:
            where = "、".join(item.get("where") or [])
            lines.append(f"- {item.get('name')}（{item.get('syntax')}；{where}）")
    else:
        lines.append("占位符：未识别到（可用标题大纲/占位表格填内容）")

    if schema.get("sections"):
        lines.append("章节：")
        for section in schema["sections"][:30]:
            lines.append(f"- {'  ' * (section.get('level', 1) - 1)}{section.get('heading')}")
    for item in schema.get("tables") or []:
        lines.append(f"- 表格{item.get('index')}: {item.get('rows')} 行 × {item.get('cols')} 列，表头 {item.get('headers')}")

    for slide in schema.get("slides") or []:
        lines.append(f"- 幻灯片{slide.get('index')}：{slide.get('title') or '(无标题)'}")
        for placeholder in slide.get("placeholders") or []:
            lines.append(
                f"  · idx={placeholder.get('idx')} {placeholder.get('name')} "
                f"({placeholder.get('type')})：{placeholder.get('text')}"
            )
        for table in slide.get("tables") or []:
            lines.append(f"  · 表格{table.get('index')}: {table.get('rows')} 行 × {table.get('cols')} 列")

    for sheet in schema.get("sheets") or []:
        lines.append(
            f"- 工作表《{sheet.get('name')}》：{sheet.get('max_row')} 行 × {sheet.get('max_column')} 列；"
            f"表头 {sheet.get('headers')}"
        )
    if schema.get("named_ranges"):
        lines.append(f"- 命名区域：{'、'.join(schema['named_ranges'])}")
    return "\n".join(lines)


@receipt_tool
async def template_inspect(
    attachment_id: str,
    attachments: Annotated[list[dict] | None, InjectedState("attachments")] = None,
) -> tuple[str, dict]:
    """查看上传模板（docx/pptx/xlsx）的占位符、章节/幻灯片/工作表和表格。

    填充前先调用本工具；返回结构里的字段名可直接用于 template_fill 的 data。
    """
    ref, error = resolve_attachment(attachment_id, attachments)
    if error:
        return error, {}
    source = ref.get("source_path")
    if not source or not Path(source).is_file():
        return f"（附件《{ref.get('filename', '')}》没有可检查的源文件，请重新上传）", {}
    try:
        schema = inspect_template(Path(source))
    except TemplateError as exc:
        return f"（模板检查失败：{exc}）", {}
    content = _format_schema(ref, schema)
    mark_tool(template_kind=schema.get("kind"), placeholders=len(schema.get("placeholders") or []))
    logger.info(f"template_inspect({attachment_id}): {schema.get('kind')}")
    return wrap_untrusted(content, "模板结构"), {"type": "template_schema", "schema": schema}


@receipt_tool
async def template_fill(
    attachment_id: str,
    data: dict[str, Any],
    output_name: str | None = None,
    attachments: Annotated[list[dict] | None, InjectedState("attachments")] = None,
    workspace: Annotated[str | None, InjectedState("workspace")] = None,
    task_id: Annotated[str | None, InjectedState("task_id")] = None,
) -> tuple[str, dict]:
    """按结构化 data 填充模板，输出到任务目录。

    docx：优先 docxtpl（Jinja2），否则用 data["fields"] 做段落级占位符替换；
    pptx：data["slides"] 按索引填 title/body/placeholders/table；
    xlsx：data["cells"] 按 "Sheet!A1" 或 "A1" 填值，data["named_ranges"] 按命名区域填。
    填充后回读校验；剩余占位符与格式警告会在返回里说明。
    """
    ref, error = resolve_attachment(attachment_id, attachments)
    if error:
        return error, {}
    source = ref.get("source_path")
    if not source or not Path(source).is_file():
        return f"（附件《{ref.get('filename', '')}》没有可填充的源文件，请重新上传）", {}
    try:
        output = file_tools._resolve(workspace, task_id, filled_name(source, output_name))
    except ValueError as exc:
        return f"（输出文件名非法：{exc}）", {}
    try:
        before = digest(output)
        result = fill_template(Path(source), data, output)
    except TemplateError as exc:
        return f"（模板填充失败：{exc}）", {}

    rel_path = _rel_path(output, workspace, task_id)
    warnings = result.get("warnings") or []
    lines = [f"已填充并保存：{rel_path}（{output.stat().st_size} 字节）"]
    remaining = result.get("remaining_placeholders") or []
    if remaining:
        lines.append(f"仍有 {len(remaining)} 个占位符未替换。")
    lines.extend(f"- {warning}" for warning in warnings)
    artifact = {
        **receipt(file_tools._sandbox_root(workspace, task_id), output, before),
        "path": str(output),
        "rel_path": rel_path,
        "filename": output.name,
        "format": output.suffix.lower().lstrip("."),
        "warnings": warnings,
    }
    mark_tool(filename=output.name, warnings=len(warnings))
    logger.info(f"template_fill({attachment_id}) → {rel_path}")
    return "\n".join(lines), artifact


@receipt_tool
async def artifact_export(
    source: str,
    format: str,
    output_name: str | None = None,
    workspace: Annotated[str | None, InjectedState("workspace")] = None,
    task_id: Annotated[str | None, InjectedState("task_id")] = None,
) -> tuple[str, dict]:
    """把任务目录内已有文件导出为 md/docx/pptx/xlsx/pdf。

    source 是任务沙箱内的相对路径；format 为 md/docx/pptx/xlsx/pdf。
    从零制作设计型 PPT 请用 ``deck_create``；本工具只做已有文件的格式转换/
    快速 Markdown 导出。PDF 依赖服务器安装 LibreOffice，缺失时会返回能力提示。
    """
    try:
        source_path = file_tools._resolve(workspace, task_id, source)
    except ValueError as exc:
        return f"（源文件路径非法：{exc}）", {}
    if not source_path.is_file():
        return f"（源文件不存在：{source}——先 write_file 或模板填充生成它）", {}
    target = format.lower().strip().lstrip(".")
    try:
        output = file_tools._resolve(workspace, task_id, exported_name(source, target, output_name))
    except ValueError as exc:
        return f"（输出文件名非法：{exc}）", {}
    try:
        before = digest(output)
        result = export_artifact(source_path, target, output)
    except ExportError as exc:
        return f"（导出失败：{exc}）", {}

    rel_path = _rel_path(output, workspace, task_id)
    lines = [f"已导出：{rel_path}（{output.stat().st_size} 字节，{result.get('format')}）"]
    lines.extend(f"- {warning}" for warning in result.get("warnings") or [])
    artifact = {
        **receipt(file_tools._sandbox_root(workspace, task_id), output, before),
        "path": str(output),
        "rel_path": rel_path,
        "filename": output.name,
        "format": result.get("format"),
        "warnings": result.get("warnings") or [],
    }
    mark_tool(filename=output.name, export_format=result.get("format"))
    logger.info(f"artifact_export({source}) → {rel_path}")
    return "\n".join(lines), artifact


__all__ = ["artifact_export", "template_fill", "template_inspect"]
