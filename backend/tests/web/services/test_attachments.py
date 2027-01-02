"""会话附件服务：落盘、按需解析、列表与删除。"""

import asyncio
import io
from datetime import UTC, datetime, timedelta
from pathlib import Path

import pytest
from fastapi import UploadFile

from app.engine.attachments import cache
from app.engine.config import attachment_config
from app.web.services.attachments import service


def _upload(name: str, content: bytes) -> UploadFile:
    return UploadFile(filename=name, file=io.BytesIO(content))


async def _create_and_wait(tmp_path, monkeypatch, name: str, content: bytes):
    monkeypatch.setattr(service, "CHAT_UPLOAD_ROOT", tmp_path)
    session_id, meta = await service.create_attachment(7, "s1", _upload(name, content))
    assert meta["status"] == "uploaded" and not meta["ir_path"]
    return session_id, await cache.ensure_parsed(meta)


def test_upload_parse_list_delete(tmp_path, monkeypatch) -> None:
    content = "# 标题\n\n正文。\n".encode()

    session_id, meta = asyncio.run(
        _create_and_wait(tmp_path, monkeypatch, "笔记.md", content)
    )

    assert session_id == "s1"
    assert meta["status"] == "ready"
    assert meta["ir_path"] and (tmp_path / "7" / "s1" / meta["attachment_id"] / "笔记.md").is_file()

    items = service.list_attachments(7, "s1")
    assert len(items) == 1 and items[0]["attachment_id"] == meta["attachment_id"]
    assert items[0]["status"] == "ready"

    service.delete_attachment(7, "s1", meta["attachment_id"])
    assert service.list_attachments(7, "s1") == []


def test_upload_parse_xlsx(tmp_path, monkeypatch) -> None:
    from openpyxl import Workbook

    buffer = io.BytesIO()
    workbook = Workbook()
    workbook.active.append(["名称", "数量"])
    workbook.active.append(["苹果", 3])
    workbook.save(buffer)

    session_id, meta = asyncio.run(
        _create_and_wait(tmp_path, monkeypatch, "数据.xlsx", buffer.getvalue())
    )

    assert meta["status"] == "ready"
    assert meta["kind"] == "xlsx"
    assert meta["pages"] is None
    assert Path(meta["ir_path"]).is_file()


def test_upload_rejects_unsupported_suffix(tmp_path, monkeypatch) -> None:
    monkeypatch.setattr(service, "CHAT_UPLOAD_ROOT", tmp_path)

    with pytest.raises(service.AttachmentError, match="暂不支持该文件格式"):
        asyncio.run(service.create_attachment(7, "s1", _upload("a.exe", b"x")))


def test_upload_creates_session_when_missing(tmp_path, monkeypatch) -> None:
    monkeypatch.setattr(service, "CHAT_UPLOAD_ROOT", tmp_path)

    session_id, meta = asyncio.run(
        service.create_attachment(7, None, _upload("a.md", b"# t\n"))
    )

    assert session_id and session_id != "s1"
    assert meta["session_id"] == session_id


def test_delete_while_parsing_does_not_recreate(tmp_path, monkeypatch) -> None:
    """删除解析中的附件后，后台任务不能把 meta.json 再写回来。"""

    async def scenario() -> Path:
        started = asyncio.Event()
        release = asyncio.Event()

        async def slow_parse(*_args, **_kwargs):
            started.set()
            await release.wait()
            raise RuntimeError("cancelled")

        monkeypatch.setattr(service, "CHAT_UPLOAD_ROOT", tmp_path)
        monkeypatch.setattr(cache, "parse_attachment_file", slow_parse)
        session_id, meta = await service.create_attachment(7, "s1", _upload("笔记.md", b"# t\n"))
        task = asyncio.create_task(cache.ensure_parsed(meta))
        await started.wait()
        service.delete_attachment(7, session_id, meta["attachment_id"])
        release.set()
        with pytest.raises(FileNotFoundError):
            await task
        return tmp_path / "7" / "s1" / meta["attachment_id"]

    root = asyncio.run(scenario())
    assert not root.exists(), "删除后解析任务又把附件目录写回来了"


def test_recover_stale_parses_and_cleanup_expired(tmp_path, monkeypatch) -> None:
    monkeypatch.setattr(service, "CHAT_UPLOAD_ROOT", tmp_path)
    stale = tmp_path / "7" / "s1" / ("att_" + "a" * 16)
    expired = tmp_path / "7" / "s2" / ("att_" + "b" * 16)
    stale.mkdir(parents=True)
    expired.mkdir(parents=True)
    service._write_meta(
        stale,
        {
            "attachment_id": stale.name,
            "status": "parsing",
            "created_at": datetime.now(UTC).isoformat(),
        },
        create=True,
    )
    old = (datetime.now(UTC) - timedelta(hours=attachment_config.ttl_hours + 1)).isoformat()
    service._write_meta(
        expired,
        {"attachment_id": expired.name, "status": "ready", "created_at": old},
        create=True,
    )

    assert service.recover_stale_parses() == 1
    assert service._read_meta(stale)["status"] == "failed"
    assert service.cleanup_expired() == 1
    assert not expired.exists()


def test_delete_session_attachments(tmp_path, monkeypatch) -> None:
    monkeypatch.setattr(service, "CHAT_UPLOAD_ROOT", tmp_path)
    attachment = tmp_path / "7" / "s1" / ("att_" + "c" * 16)
    attachment.mkdir(parents=True)

    service.delete_session_attachments(7, "s1")

    assert not (tmp_path / "7" / "s1").exists()


def test_only_requested_upload_is_parsed(tmp_path, monkeypatch):
    from openpyxl import Workbook

    from app.engine.assistant.middleware.prompt import _render_turn_instruction
    from app.engine.assistant.tools.implementations.attachments import attachment_read

    monkeypatch.setattr(service, "CHAT_UPLOAD_ROOT", tmp_path)
    buffer = io.BytesIO()
    book = Workbook()
    book.active.append(["名称", "金额"])
    book.active.append(["设备采购", 382])
    book.save(buffer)

    async def run():
        await service.create_attachment(7, "s1", _upload("说明.md", "另一份的正文".encode()))
        await service.create_attachment(7, "s1", _upload("明细.xlsx", buffer.getvalue()))
        refs = service.list_attachments(7, "s1")
        assert len(refs) == 2 and all(ref["status"] == "uploaded" for ref in refs)
        manifest = _render_turn_instruction({"attachments": refs})
        assert "说明.md" in manifest and "明细.xlsx" in manifest
        assert all(item not in manifest for item in ("设备采购", "另一份的正文", str(tmp_path)))
        sheet = next(ref for ref in refs if ref["kind"] == "xlsx")
        body, _ = await attachment_read.coroutine(attachment_id=sheet["attachment_id"], attachments=refs)
        assert {r["kind"]: r["status"] for r in service.list_attachments(7, "s1")} == {"md": "uploaded", "xlsx": "ready"}
        assert "设备采购" in body and "382" in body and "另一份的正文" not in body

    asyncio.run(run())


def test_concurrent_reads_and_fork_reuse_cached_csv(tmp_path, monkeypatch):
    from app.engine.assistant.tools.implementations.attachments import attachment_read

    monkeypatch.setattr(service, "CHAT_UPLOAD_ROOT", tmp_path)
    original = cache.parse_extra
    calls = []

    async def count(*args):
        calls.append(1)
        return await original(*args)

    monkeypatch.setattr(cache, "parse_extra", count)

    async def run():
        _, meta = await service.create_attachment(7, "s1", _upload("test.csv", b'key,value\nitem,"a,b"'))
        first, second = await asyncio.gather(cache.ensure_parsed(meta), cache.ensure_parsed(meta))
        assert first == second and first["status"] == "ready"
        await cache.ensure_parsed(meta)
        fork = service.clone_session_attachments(7, "s1", "fork")
        service.delete_session_attachments(7, "s1")
        body, _ = await attachment_read.coroutine(attachment_id=meta["attachment_id"], attachments=fork)
        assert "a,b" in body and len(calls) == 1

    asyncio.run(run())


def test_excel_outside_preview(tmp_path, monkeypatch):
    from openpyxl import Workbook

    from app.engine.assistant.tools.implementations.attachments import attachment_read

    book = Workbook()
    book.active["AZ260"] = "=SUM(A1:A5)"
    data = io.BytesIO()
    book.save(data)
    monkeypatch.setattr(service, "CHAT_UPLOAD_ROOT", tmp_path)

    async def run():
        _, meta = await service.create_attachment(7, "s1", _upload("test.xlsx", data.getvalue()))
        for area, expected in [("AZ260", "AZ260: =SUM(A1:A5)"), ("A1:Z300", "4096"), ("B:A", "有效")]:
            body, _ = await attachment_read.coroutine(attachment_id=meta["attachment_id"], attachments=[meta], cell_range=area)
            assert expected in body
            if area == "AZ260":
                assert "工作表声明范围 AZ260" in body

    asyncio.run(run())


def test_ocr_failure_retry_and_cache(tmp_path, monkeypatch):
    from PIL import Image

    from app.engine.attachments import media

    monkeypatch.setattr(service, "CHAT_UPLOAD_ROOT", tmp_path)
    monkeypatch.setattr(media.embedding_config, "api_key", "fixture")
    calls = []

    async def post(self, url, *, headers, json):
        calls.append(json)
        assert json["messages"][0]["content"][0]["image_url"]["url"].startswith("data:image/png;base64,")
        if len(calls) == 1:
            raise TimeoutError("timeout")
        return media.httpx.Response(200, request=media.httpx.Request("POST", url),
                                    json={"choices": [{"message": {"content": "封面"}}]})

    monkeypatch.setattr(media.httpx.AsyncClient, "post", post)
    data = io.BytesIO()
    Image.new("RGB", (4, 4)).save(data, format="PNG")

    async def run():
        _, ref = await service.create_attachment(7, "s1", _upload("cover.png", data.getvalue()))
        assert not calls
        assert (await cache.ensure_parsed(ref))["status"] == "failed"
        parsed = await cache.ensure_parsed(ref)
        assert parsed["status"] == "ready" and "封面" in Path(parsed["ir_path"]).read_text()
        assert await media.recognize(Path(ref["source_path"])) == "封面"
        assert len(calls) == 2

    asyncio.run(run())
