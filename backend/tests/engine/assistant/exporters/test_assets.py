"""任务图片资产解析：只认任务内相对图片路径，越界/非图片/缺失都拒绝。"""

import pytest
from PIL import Image

from app.engine.assistant.exporters.assets import resolve_asset
from app.engine.assistant.exporters.errors import ExportError


def _png(path) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    Image.new("RGB", (8, 8), "white").save(path)


def test_resolve_asset_accepts_relative_image(tmp_path) -> None:
    target = tmp_path / "assets" / "a.png"
    _png(target)

    assert resolve_asset(tmp_path, "assets/a.png") == target.resolve()


def test_resolve_asset_rejects_escape_and_invalid(tmp_path) -> None:
    outside = tmp_path.parent / "outside.png"
    _png(outside)
    (tmp_path / "assets").mkdir(exist_ok=True)
    (tmp_path / "assets" / "a.txt").write_text("not image", encoding="utf-8")
    link = tmp_path / "assets" / "link.png"
    link.symlink_to(outside)

    cases = [
        (None, "assets/a.png", "未提供任务目录"),
        (tmp_path, "", "图片路径为空"),
        (tmp_path, str(outside), "相对路径"),
        (tmp_path, "../outside.png", "非法"),
        (tmp_path, "assets/a.txt", "图片格式"),
        (tmp_path, "assets/missing.png", "图片不存在"),
        (tmp_path, "assets/link.png", "越出任务目录"),
    ]
    for root, rel_path, message in cases:
        with pytest.raises(ExportError, match=message):
            resolve_asset(root, rel_path)
