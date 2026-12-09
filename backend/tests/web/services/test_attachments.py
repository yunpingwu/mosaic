"""会话附件服务：落盘、后台解析、列表与删除。"""

import asyncio
import io

import pytest
from fastapi import UploadFile

from app.web.services.attachments import service


def _upload(name: str, content: bytes) -> UploadFile:
    return UploadFile(filename=name, file=io.BytesIO(content))


async def _create_and_wait(tmp_path, monkeypatch, name: str, content: bytes):
    monkeypatch.setattr(service, "CHAT_UPLOAD_ROOT", tmp_path)
    session_id, meta = await service.create_attachment(7, "s1", _upload(name, content))
    # 背景解析任务在同一事件循环里 await 掉，避免测试悬挂
    if service._parse_tasks:
        await asyncio.gather(*list(service._parse_tasks))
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


def test_upload_rejects_unsupported_suffix(tmp_path, monkeypatch) -> None:
    monkeypatch.setattr(service, "CHAT_UPLOAD_ROOT", tmp_path)

    with pytest.raises(service.AttachmentError, match="暂不支持该文件格式"):
        asyncio.run(service.create_attachment(7, "s1", _upload("a.xlsx", b"x")))


def test_upload_creates_session_when_missing(tmp_path, monkeypatch) -> None:
    monkeypatch.setattr(service, "CHAT_UPLOAD_ROOT", tmp_path)

    session_id, meta = asyncio.run(
        service.create_attachment(7, None, _upload("a.md", b"# t\n"))
    )

    assert session_id and session_id != "s1"
    assert meta["session_id"] == session_id
