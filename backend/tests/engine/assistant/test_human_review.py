"""写盘确认分级：scratch 自动放行，交付物/模板/导出需人工确认。

这里只钉策略函数（路径判定与说明文本），中断/resume 协议由官方
``HumanInTheLoopMiddleware`` 负责；装配位置另在 ``test_graph.py`` 钉住。
"""

from types import SimpleNamespace

import pytest

from app.engine.assistant.events import _public_review_actions
from app.engine.assistant.middleware import human_review


def _request(filename: str) -> SimpleNamespace:
    return SimpleNamespace(
        tool_call={"name": "write_file", "args": {"filename": filename}, "id": "call_1"}
    )


def test_scratch_path_detection() -> None:
    assert human_review.is_scratch_path("scratch/notes.md")
    assert human_review.is_scratch_path("scratch/第3章/草稿.md")
    assert not human_review.is_scratch_path("artifacts/报告.docx")
    assert not human_review.is_scratch_path("notes.md")
    assert not human_review.is_scratch_path(" scratch/out.txt")
    # 越界路径不在这里做安全校验，只看首段；真正的沙箱拒绝在 tools/files.py
    assert not human_review.is_scratch_path("scratch/../artifacts/x.md")


def test_scratch_writes_auto_approve_but_deliverables_need_review() -> None:
    assert human_review.file_write_needs_review(_request("scratch/笔记.md")) is False
    assert human_review.file_write_needs_review(_request("artifacts/报告.md")) is True
    assert human_review.file_write_needs_review(_request("报告.md")) is True


def test_file_write_description_carries_path_and_preview() -> None:
    tool_call = {
        "name": "write_file",
        "args": {"filename": "artifacts/总结.md", "content": "第一段\n第二段"},
    }

    description = human_review.describe_file_write(tool_call, {}, None)

    assert "artifacts/总结.md" in description
    assert "第一段" in description and "覆盖" in description


def test_edit_description_shows_old_and_new_text() -> None:
    tool_call = {
        "name": "edit_file",
        "args": {
            "filename": "artifacts/报告.md",
            "old_string": "旧结论",
            "new_string": "新结论",
            "replace_all": False,
        },
    }

    description = human_review.describe_file_write(tool_call, {}, None)

    assert "artifacts/报告.md" in description
    assert "- 原文：旧结论" in description and "+ 新文：新结论" in description


def test_template_fill_description_lists_fields() -> None:
    tool_call = {
        "name": "template_fill",
        "args": {
            "attachment_id": "att_1",
            "output_name": "结题报告.docx",
            "data": {"title": "课题总结", "abstract": "摘要"},
        },
    }

    description = human_review.describe_template_fill(tool_call, {}, None)

    assert "att_1" in description and "结题报告.docx" in description
    assert "title" in description and "abstract" in description


def test_artifact_export_description_lists_source_and_format() -> None:
    tool_call = {
        "name": "artifact_export",
        "args": {"source": "artifacts/报告.md", "format": "docx", "output_name": "报告.docx"},
    }

    description = human_review.describe_artifact_export(tool_call, {}, None)

    assert "artifacts/报告.md" in description and "docx" in description


def test_workbook_create_description_lists_sheets_and_rows() -> None:
    tool_call = {
        "name": "workbook_create",
        "args": {
            "output_name": "指标.xlsx",
            "workbook": {
                "title": "月度指标",
                "theme": "warm-sand",
                "sheets": [
                    {"name": "指标", "rows": [["a"], ["b"]]},
                    {"name": "明细", "rows": [["c"]]},
                ],
            },
        },
    }

    description = human_review.describe_workbook_create(tool_call, {}, None)

    assert "指标.xlsx" in description and "月度指标" in description
    assert "warm-sand" in description
    assert "指标、明细" in description
    assert "数据行数：3" in description


def test_document_create_description_lists_title_and_sections() -> None:
    tool_call = {
        "name": "document_create",
        "args": {
            "output_name": "报告.docx",
            "document": {
                "title": "结题报告",
                "theme": "minimal-gray",
                "sections": [
                    {"heading": "背景", "level": 1},
                    {"heading": "方法", "level": 2},
                ],
            },
        },
    }

    description = human_review.describe_document_create(tool_call, {}, None)

    assert "报告.docx" in description and "结题报告" in description
    assert "minimal-gray" in description
    assert "章节数：2" in description
    assert "背景" in description and "方法" in description


def test_deck_create_description_lists_theme_pages_and_titles() -> None:
    tool_call = {
        "name": "deck_create",
        "args": {
            "output_name": "汇报.pptx",
            "deck": {
                "theme": "warm-sand",
                "slides": [
                    {"layout": "cover", "title": "封面"},
                    {"layout": "bullets", "title": "结论"},
                ],
            },
        },
    }

    description = human_review.describe_deck_create(tool_call, {}, None)

    assert "汇报.pptx" in description and "warm-sand" in description
    assert "页数：2" in description
    assert "封面" in description and "结论" in description


@pytest.mark.parametrize(("name", "args", "expected"), [
    ("template_fill", {"attachment_id": "a", "output_name": "report.md"}, "report.docx"),
    ("template_fill", {"attachment_id": "a"}, "filled_notes.docx"),
    ("artifact_export", {"source": "scratch/a.md", "format": "PDF"}, "a_export.pdf"),
    ("artifact_export", {"source": "scratch/a.md", "format": "docx", "output_name": "out"}, "out.docx"),
    ("document_create", {"output_name": "artifacts/report"}, "artifacts/report.docx"),
    ("workbook_create", {"output_name": "  table  "}, "table.xlsx"),
    ("deck_create", {}, "deck.pptx"),
])
def test_confirmation_uses_actual_target_in_description_and_event(name, args, expected):
    state = {"attachments": [{"attachment_id": "a", "source_path": "notes.docx"}]}
    call = {"name": name, "args": args}
    describe = getattr(human_review, f"describe_{name}")
    action = {**call, "description": describe(call, state, None)}
    card, = _public_review_actions({"action_requests": [action]}, state)
    assert expected in card["description"]
    assert card["args"]["output_name"] == expected
