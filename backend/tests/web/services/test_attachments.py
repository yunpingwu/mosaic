"""会话附件服务：落盘、后台解析、列表与删除。"""

import asyncio
import io
from datetime import UTC, datetime, timedelta
from pathlib import Path

import pytest
from fastapi import UploadFile

from app.engine.config import attachment_config
from app.web.services.attachments import service


def _upload(name: str, content: bytes) -> UploadFile:
    return UploadFile(filename=name, file=io.BytesIO(content))


async def _create_and_wait(tmp_path, monkeypatch, name: str, content: bytes):
    monkeypatch.setattr(service, "CHAT_UPLOAD_ROOT", tmp_path)
    session_id, meta = await service.create_attachment(7, "s1", _upload(name, content))
    # 背景解析任务在同一事件循环里 await 掉，避免测试悬挂
    if service._parse_tasks:
        await asyncio.gather(*list(service._parse_tasks.values()))
    return session_id, meta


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
        asyncio.run(service.create_attachment(7, "s1", _upload("a.csv", b"x")))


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
        monkeypatch.setattr(service, "parse_attachment_file", slow_parse)
        session_id, meta = await service.create_attachment(7, "s1", _upload("笔记.md", b"# t\n"))
        await started.wait()
        service.delete_attachment(7, session_id, meta["attachment_id"])
        release.set()
        await asyncio.sleep(0)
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
