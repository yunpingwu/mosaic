"""写盘确认分级：scratch 自动放行，交付物/模板/导出需人工确认。

这里只钉策略函数（路径判定与说明文本），中断/resume 协议由官方
``HumanInTheLoopMiddleware`` 负责；装配位置另在 ``test_graph.py`` 钉住。
"""

from types import SimpleNamespace

from app.engine.assistant.tools import human_review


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
    # 越界路径不在这里做安全校验，只看首段；真正的沙箱拒绝在 workspace/paths.py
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


def test_registry_covers_approved_operations():
    from app.engine.assistant.tools.registry import TOOL_REGISTRY

    reviewed = {name for name, spec in TOOL_REGISTRY.items() if spec.review}
    assert reviewed == {"write_file", "edit_file", "append_file", "run_python"}
    assert all(not TOOL_REGISTRY[name].retry for name in reviewed)
