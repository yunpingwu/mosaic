"""image_import：知识库/附件两种可信来源、越权拒绝、webp 转 png 与大小校验。"""

import asyncio
import io

from PIL import Image

from app.engine.assistant.tools import files as file_tools
from app.engine.assistant.tools import images as image_tools
from app.engine.ingestion.ir import DocumentBuilder, write_ir

_AID = "att_0123456789abcdef"
_KB = "kb_abc"
_DOC = "0123456789abcdef"
_SHA_FILE = "abcdef0123456789.png"


def _png_bytes(size: tuple[int, int] = (40, 20)) -> bytes:
    buffer = io.BytesIO()
    Image.new("RGB", size, "steelblue").save(buffer, format="PNG")
    return buffer.getvalue()


def _webp_bytes() -> bytes:
    buffer = io.BytesIO()
    Image.new("RGBA", (16, 12), (10, 20, 30, 128)).save(buffer, format="WEBP")
    return buffer.getvalue()


def _attachment_ref(tmp_path, *, filename: str, data: bytes, uri: str | None = None) -> tuple[dict, str]:
    doc_dir = tmp_path / "upload" / "work" / "d1"
    assets = doc_dir / "assets"
    assets.mkdir(parents=True, exist_ok=True)
    if uri is None:
        (assets / filename).write_bytes(data)
        uri = f"assets/{filename}"
    builder = DocumentBuilder(doc_id="d1", source_path="报告.pdf", source_type="pdf", title="课程报告")
    builder.image(uri, caption="示意图", page_idx=0)
    document = builder.build()
    ir_path = write_ir(document, doc_dir / "ir.json")
    asset_id = document.blocks[0].asset_refs[0]
    ref = {
        "attachment_id": _AID,
        "filename": "报告.pdf",
        "kind": "pdf",
        "status": "ready",
        "ir_path": str(ir_path),
        "error": None,
        "size": len(data),
    }
    return ref, asset_id


class _FakeObject:
    def __init__(self, data: bytes) -> None:
        self._data = data
        self.closed = False
        self.released = False

    def read(self, amount: int = -1) -> bytes:
        return self._data if amount < 0 else self._data[:amount]

    def close(self) -> None:
        self.closed = True

    def release_conn(self) -> None:
        self.released = True


def test_import_attachment_image_copies_to_assets(tmp_path, monkeypatch) -> None:
    monkeypatch.setattr(file_tools, "MATERIAL_ROOT", tmp_path / "material")
    data = _png_bytes()
    ref, asset_id = _attachment_ref(tmp_path, filename="pic.png", data=data)

    first, _ = asyncio.run(
        image_tools.image_import.coroutine(
            source=f"attachment:{_AID}:{asset_id}",
            attachments=[ref],
            workspace="u1",
            task_id="t1",
        )
    )
    second, _ = asyncio.run(
        image_tools.image_import.coroutine(
            source=f"attachment:{_AID}:{asset_id}",
            attachments=[ref],
            workspace="u1",
            task_id="t1",
        )
    )

    assert "已导入附件图片：assets/img_" in first and "40×20" in first
    rel_path = "assets/img_" + first.split("assets/img_", 1)[1].split("（", 1)[0]
    target = tmp_path / "material" / "u1" / "t1" / rel_path
    assert target.is_file() and target.read_bytes() == data
    assert rel_path in second, "同内容图片应幂等复用同一路径"
    assert len(list(target.parent.iterdir())) == 1, "同内容图片应幂等复用同一文件"


def test_import_kb_image_reads_minio_and_checks_catalog(tmp_path, monkeypatch) -> None:
    monkeypatch.setattr(file_tools, "MATERIAL_ROOT", tmp_path / "material")
    data = _png_bytes()
    fake = _FakeObject(data)
    seen: dict = {}

    def fake_open(object_key: str):
        seen["key"] = object_key
        return fake

    monkeypatch.setattr(image_tools.minio_client, "open_object", fake_open)
    catalog = [{"kb_id": _KB, "name": "资料库", "collection_name": "tb_x", "document_count": 1}]

    out, _ = asyncio.run(
        image_tools.image_import.coroutine(
            source=f"/kb-images/{_KB}/{_DOC}/{_SHA_FILE}",
            kb_catalog=catalog,
            workspace="u1",
            task_id="t1",
        )
    )

    assert "已导入知识库图片：assets/img_" in out
    assert seen["key"] == f"kb/{_KB}/{_DOC}/images/{_SHA_FILE}"
    assert fake.closed and fake.released, "读完后应释放 MinIO 连接"
    target = next((tmp_path / "material" / "u1" / "t1" / "assets").iterdir())
    assert target.read_bytes() == data


def test_import_kb_image_rejects_foreign_kb(tmp_path, monkeypatch) -> None:
    monkeypatch.setattr(file_tools, "MATERIAL_ROOT", tmp_path / "material")

    def fail_open(_key: str):
        raise AssertionError("越权知识库不应访问 MinIO")

    monkeypatch.setattr(image_tools.minio_client, "open_object", fail_open)

    out, _ = asyncio.run(
        image_tools.image_import.coroutine(
            source=f"/kb-images/{_KB}/{_DOC}/{_SHA_FILE}",
            kb_catalog=[{"kb_id": "kb_other"}],
            workspace="u1",
            task_id="t1",
        )
    )

    assert "无权导入" in out


def test_import_kb_image_missing_object_and_bad_sources(tmp_path, monkeypatch) -> None:
    monkeypatch.setattr(file_tools, "MATERIAL_ROOT", tmp_path / "material")
    monkeypatch.setattr(image_tools.minio_client, "open_object", lambda _key: None)
    catalog = [{"kb_id": _KB}]

    missing, _ = asyncio.run(
        image_tools.image_import.coroutine(
            source=f"/kb-images/{_KB}/{_DOC}/{_SHA_FILE}",
            kb_catalog=catalog,
            workspace="u1",
            task_id="t1",
        )
    )
    arbitrary, _ = asyncio.run(
        image_tools.image_import.coroutine(
            source="https://example.com/a.png",
            kb_catalog=catalog,
            workspace="u1",
            task_id="t1",
        )
    )
    malformed_kb, _ = asyncio.run(
        image_tools.image_import.coroutine(
            source="/kb-images/not-valid",
            kb_catalog=catalog,
            workspace="u1",
            task_id="t1",
        )
    )
    malformed_attachment, _ = asyncio.run(
        image_tools.image_import.coroutine(
            source="attachment:oops",
            attachments=[],
            workspace="u1",
            task_id="t1",
        )
    )

    assert "不存在" in missing
    assert "不支持的图片 source" in arbitrary
    assert "格式应为" in malformed_kb
    assert "格式应为" in malformed_attachment


def test_import_webp_converted_to_png(tmp_path, monkeypatch) -> None:
    monkeypatch.setattr(file_tools, "MATERIAL_ROOT", tmp_path / "material")
    ref, asset_id = _attachment_ref(tmp_path, filename="pic.webp", data=_webp_bytes())

    out, _ = asyncio.run(
        image_tools.image_import.coroutine(
            source=f"attachment:{_AID}:{asset_id}",
            attachments=[ref],
            workspace="u1",
            task_id="t1",
        )
    )

    assert "已转为 PNG" in out and ".png" in out
    target = next((tmp_path / "material" / "u1" / "t1" / "assets").iterdir())
    assert target.suffix == ".png"
    with Image.open(target) as image:
        assert image.format == "PNG" and image.size == (16, 12)


def test_import_rejects_bad_bytes_oversize_and_unknown_asset(tmp_path, monkeypatch) -> None:
    monkeypatch.setattr(file_tools, "MATERIAL_ROOT", tmp_path / "material")
    ref, asset_id = _attachment_ref(tmp_path, filename="bad.png", data=b"not-an-image")

    bad, _ = asyncio.run(
        image_tools.image_import.coroutine(
            source=f"attachment:{_AID}:{asset_id}",
            attachments=[ref],
            workspace="u1",
            task_id="t1",
        )
    )
    assert "不是有效的图片" in bad

    good_ref, good_asset = _attachment_ref(tmp_path / "good", filename="ok.png", data=_png_bytes())
    monkeypatch.setattr(image_tools, "MAX_IMAGE_BYTES", 10)
    oversize, _ = asyncio.run(
        image_tools.image_import.coroutine(
            source=f"attachment:{_AID}:{good_asset}",
            attachments=[good_ref],
            workspace="u1",
            task_id="t1",
        )
    )
    assert "超过" in oversize

    monkeypatch.setattr(image_tools, "MAX_IMAGE_BYTES", 20 * 1024 * 1024)
    unknown, _ = asyncio.run(
        image_tools.image_import.coroutine(
            source=f"attachment:{_AID}:img_ffffffffffff",
            attachments=[good_ref],
            workspace="u1",
            task_id="t1",
        )
    )
    assert "没有图片资源" in unknown


def test_import_rejects_malicious_attachment_uri(tmp_path, monkeypatch) -> None:
    monkeypatch.setattr(file_tools, "MATERIAL_ROOT", tmp_path / "material")
    outside = tmp_path / "evil.png"
    outside.write_bytes(_png_bytes())
    ref, asset_id = _attachment_ref(tmp_path, filename="x.png", data=b"", uri="../evil.png")

    out, _ = asyncio.run(
        image_tools.image_import.coroutine(
            source=f"attachment:{_AID}:{asset_id}",
            attachments=[ref],
            workspace="u1",
            task_id="t1",
        )
    )

    assert "路径非法" in out
