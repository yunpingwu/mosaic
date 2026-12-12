"""产物列表：scratch/tool_results 是内部工作目录，不展示给用户。"""

from app.web.services.assistant import artifacts


def test_files_hides_internal_workspaces(tmp_path, monkeypatch) -> None:
    root = tmp_path / "u1" / "t1"
    (root / "scratch").mkdir(parents=True)
    (root / "tool_results").mkdir()
    (root / "artifacts").mkdir()
    (root / "scratch" / "笔记.md").write_text("中间稿", encoding="utf-8")
    (root / "tool_results" / "call_1.md").write_text("外溢缓存", encoding="utf-8")
    (root / "artifacts" / "报告.md").write_text("成品", encoding="utf-8")
    (root / "结题报告.docx").write_bytes(b"docx")
    monkeypatch.setattr(artifacts, "MATERIAL_ROOT", tmp_path)

    items = artifacts.files("t1", user_id=1)

    assert [item["rel_path"] for item in items] == ["artifacts/报告.md", "结题报告.docx"]
