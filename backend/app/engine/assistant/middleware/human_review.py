"""写盘确认分级：让「中间稿」与「交付物」走不同的人工确认路径。

官方 ``HumanInTheLoopMiddleware`` 自带 per-tool 的 ``when`` 与 ``description``，
这里只提供策略函数，不重复实现中断/resume 协议：

- ``scratch/`` 是模型自己的工作区，写入/追加/编辑自动放行，避免每写一段笔记就打断用户；
- 其余写文件（含覆盖、精确编辑）与 ``template_fill`` / ``artifact_export`` 都是
  用户可见或难以回滚的动作，一律确认；
- ``description`` 里带目标路径、增量与预览，前端直接渲染成确认卡片。

分级只影响「是否需要点头」，不改变工具本身的沙箱校验——路径合法性仍由
``tools/files.py`` 的 ``_resolve`` 负责。
"""

from __future__ import annotations

import json
from typing import Any

# 中间稿目录：模型可自由读写，不进入确认流程
SCRATCH_DIR = "scratch"
# 交付物目录：约定放用户可见成品（需确认），但确认与否最终按路径首段判断
DELIVERABLE_DIR = "artifacts"

_PREVIEW_CHARS = 320
_EDIT_PREVIEW_CHARS = 200
_DATA_PREVIEW_CHARS = 400


def is_scratch_path(filename: str) -> bool:
    """判断是否位于 ``scratch/`` 下。

    绝对路径、空段与 ``..`` 一律判为「不是 scratch」——这类路径本来就会被文件工具
    拒绝，这里先按需确认处理（fail-closed），不让畸形路径借中间稿目录绕过人工确认。
    """
    normalized = filename.replace("\\", "/").strip()
    if not normalized or normalized.startswith("/"):
        return False
    parts = normalized.split("/")
    if any(part in ("", ".", "..") for part in parts):
        return False
    return parts[0] == SCRATCH_DIR


def file_write_needs_review(request: Any) -> bool:
    """``write_file`` / ``append_file`` / ``edit_file`` 的 when 谓词。

    ``scratch/`` 自动放行；其余（包括 ``artifacts/`` 与用户指定文件名）都要确认。
    """
    args = (request.tool_call or {}).get("args") or {}
    return not is_scratch_path(str(args.get("filename") or ""))


def _preview(text: str, limit: int = _PREVIEW_CHARS) -> str:
    """单行化并截断预览；只用于人工阅读，不参与工具执行。"""
    compact = text.replace("\r\n", "\n").strip()
    return compact[:limit] + ("…" if len(compact) > limit else "")


def _filename(tool_call: dict) -> str:
    return str(((tool_call or {}).get("args") or {}).get("filename") or "")


def describe_file_write(tool_call: dict, state: Any, runtime: Any) -> str:
    """写文件/编辑的确认说明：动作、目标路径、增量与内容预览。"""
    name = str((tool_call or {}).get("name") or "")
    args = (tool_call or {}).get("args") or {}
    filename = _filename(tool_call)

    if name == "edit_file":
        old = str(args.get("old_string") or "")
        new = str(args.get("new_string") or "")
        scope = "全部匹配" if args.get("replace_all") else "首个匹配"
        return "\n".join(
            [
                f"编辑文件：{filename}（{scope}，替换 {len(old)} → {len(new)} 字符）",
                f"- 原文：{_preview(old, _EDIT_PREVIEW_CHARS)}",
                f"+ 新文：{_preview(new, _EDIT_PREVIEW_CHARS)}",
            ]
        )

    content = str(args.get("content") or "")
    verb = "追加" if name == "append_file" else "写入（同名文件会被整体覆盖）"
    return f"{verb}：{filename}\n共 {len(content)} 字符\n预览：\n{_preview(content)}"


def describe_template_fill(tool_call: dict, state: Any, runtime: Any) -> str:
    """模板填充的确认说明：模板附件、输出名与数据预览。"""
    args = (tool_call or {}).get("args") or {}
    data = args.get("data")
    try:
        data_text = json.dumps(data, ensure_ascii=False, indent=2)
    except (TypeError, ValueError):
        data_text = repr(data)
    keys = ", ".join(str(key) for key in data) if isinstance(data, dict) else "—"
    return "\n".join(
        [
            f"填充模板：附件 {args.get('attachment_id') or '（未指定）'}",
            f"输出文件：{args.get('output_name') or '按模板自动命名'}",
            f"数据字段：{keys}",
            f"数据预览：\n{_preview(data_text, _DATA_PREVIEW_CHARS)}",
        ]
    )


def describe_artifact_export(tool_call: dict, state: Any, runtime: Any) -> str:
    """产物导出的确认说明：源文件、目标格式与输出名。"""
    args = (tool_call or {}).get("args") or {}
    return "\n".join(
        [
            f"导出产物：{args.get('source') or '（未指定源文件）'}",
            f"目标格式：{args.get('format') or '（未指定）'}",
            f"输出文件：{args.get('output_name') or '按源文件自动命名'}",
        ]
    )


def describe_deck_create(tool_call: dict, state: Any, runtime: Any) -> str:
    """结构化 PPT 生成的确认说明：输出名、主题、页数与标题预览。"""
    args = (tool_call or {}).get("args") or {}
    deck = args.get("deck")
    if hasattr(deck, "model_dump"):
        deck = deck.model_dump()
    if not isinstance(deck, dict):
        deck = {}
    slides = deck.get("slides") if isinstance(deck.get("slides"), list) else []
    titles = [
        str(slide.get("title") or slide.get("layout") or "")
        for slide in slides
        if isinstance(slide, dict)
    ]
    preview = "、".join(title for title in titles[:6] if title)
    return "\n".join(
        [
            f"生成 PPT：{args.get('output_name') or 'deck.pptx'}",
            f"主题：{deck.get('theme') or 'business-blue'}",
            f"页数：{len(slides)}",
            f"页面标题：{preview or '—'}",
        ]
    )


def describe_artifact_edit(tool_call: dict, state: Any, runtime: Any) -> str:
    args = tool_call.get("args") or {}
    lines = [f"修改 Word：{_filename(tool_call)}"]
    edits = args.get("edits")
    if not isinstance(edits, list):
        return lines[0] + "（缺少编辑内容）"
    for item in edits[:32]:
        if not isinstance(item, dict):
            continue
        if item.get("op") == "append":
            lines.append(f"追加章节《{_preview(str(item.get('heading', '')))}》：{_preview(str(item.get('content', '')))}")
        else:
            scope = "全部" if item.get("replace_all") else "单处"
            old = _preview(str(item.get("old_string", "")))
            new = _preview(str(item.get("new_string", "")))
            lines.append(f"{scope}替换：{old} → {new}" if item.get("op") != "delete" else f"{scope}删除：{old}")
    return "\n".join(lines)


def describe_document_create(tool_call: dict, state: Any, runtime: Any) -> str:
    """结构化 DOCX 生成的确认说明：输出名、标题、主题、章节预览。"""
    args = (tool_call or {}).get("args") or {}
    document = args.get("document")
    if hasattr(document, "model_dump"):
        document = document.model_dump()
    if not isinstance(document, dict):
        document = {}
    sections = document.get("sections") if isinstance(document.get("sections"), list) else []
    headings = [str(section.get("heading") or "") for section in sections if isinstance(section, dict)]
    preview = "、".join(heading for heading in headings[:6] if heading)
    return "\n".join(
        [
            f"生成 DOCX：{args.get('output_name') or 'report.docx'}",
            f"标题：{document.get('title') or '（未指定）'}",
            f"主题：{document.get('theme') or 'business-blue'}",
            f"章节数：{len(sections)}",
            f"章节：{preview or '—'}",
        ]
    )


def describe_workbook_create(tool_call: dict, state: Any, runtime: Any) -> str:
    """结构化 XLSX 生成的确认说明：输出名、标题、工作表与数据行数。"""
    args = (tool_call or {}).get("args") or {}
    workbook = args.get("workbook")
    if hasattr(workbook, "model_dump"):
        workbook = workbook.model_dump()
    if not isinstance(workbook, dict):
        workbook = {}
    sheets = workbook.get("sheets") if isinstance(workbook.get("sheets"), list) else []
    names = [str(sheet.get("name") or "") for sheet in sheets if isinstance(sheet, dict)]
    rows = sum(len(sheet.get("rows") or []) for sheet in sheets if isinstance(sheet, dict))
    return "\n".join(
        [
            f"生成 XLSX：{args.get('output_name') or 'workbook.xlsx'}",
            f"标题：{workbook.get('title') or '（未指定）'}",
            f"主题：{workbook.get('theme') or 'business-blue'}",
            f"工作表：{'、'.join(name for name in names if name) or '—'}",
            f"数据行数：{rows}",
        ]
    )


__all__ = [
    "DELIVERABLE_DIR",
    "SCRATCH_DIR",
    "describe_artifact_edit",
    "describe_artifact_export",
    "describe_deck_create",
    "describe_document_create",
    "describe_file_write",
    "describe_template_fill",
    "describe_workbook_create",
    "file_write_needs_review",
    "is_scratch_path",
]
