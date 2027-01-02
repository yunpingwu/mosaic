import asyncio
import json
from datetime import UTC, datetime, timedelta
from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest

from app.engine.attachments.cache import _read_meta, _write_meta
from app.engine.attachments.paths import checkpoint_refs, runtime_ref
from app.engine.core import paths, thread_archive
from app.web.exceptions.assistant import SessionNotFound
from app.web.services.assistant import maintenance, read_models
from app.web.services.attachments import service


def test_attachment_paths_survive_move(tmp_path, monkeypatch):
    old = tmp_path / "old"
    monkeypatch.setattr(paths, "CHAT_UPLOAD_ROOT", old)
    folder = old / "7/session/att_123"
    folder.mkdir(parents=True)
    meta = {"source_path": str(folder / "a.pdf"), "ir_path": str(folder / "work/doc.json")}
    _write_meta(folder, meta)
    assert json.loads((folder / "meta.json").read_text()) == {"source_path": "a.pdf", "ir_path": "work/doc.json"}
    saved = checkpoint_refs([meta])[0]
    assert saved["source_path"] == "7/session/att_123/a.pdf"
    new = tmp_path / "new"
    old.rename(new)
    monkeypatch.setattr(paths, "CHAT_UPLOAD_ROOT", new)
    moved = new / "7/session/att_123"
    assert _read_meta(moved) == runtime_ref(saved)
    (moved / "meta.json").write_text(json.dumps(meta))
    assert _read_meta(moved) == runtime_ref(saved)


def test_delete_scoped_and_repeatable(tmp_path, monkeypatch):
    saver = AsyncMock()
    monkeypatch.setattr(read_models, "get_checkpointer", lambda: saver)
    for mod, name, owner in (
        (paths, "MATERIAL_ROOT", "u7"), (paths, "PREVIEW_ROOT", "u7"), (service, "CHAT_UPLOAD_ROOT", "7"),
    ):
        monkeypatch.setattr(mod, name, tmp_path / name)
        for session in ("s", "fork"):
            (tmp_path / name / owner / session).mkdir(parents=True)
    monkeypatch.setattr(thread_archive, "ARCHIVE_ROOT", tmp_path)
    archive = tmp_path / "7/s.jsonl"
    archive.parent.mkdir()
    archive.touch()
    with pytest.raises(SessionNotFound):
        asyncio.run(read_models.delete_session("..", 7))
    saver.adelete_thread.assert_not_called()
    for _ in range(2):
        asyncio.run(read_models.delete_session("s", 7))
    assert not archive.exists()
    assert not list(tmp_path.glob("*/*/s"))
    assert len(list(tmp_path.glob("*/*/fork"))) == 3
    saver.adelete_thread.assert_awaited_with("7:s")


def test_maintenance_skips_pending_and_recent(monkeypatch):
    now = datetime.now(UTC)
    old = (now - timedelta(days=2)).isoformat()
    snapshots = [
        SimpleNamespace(created_at=old, next=(), tasks=(), interrupts=()),
        SimpleNamespace(created_at=old, next=("model",)),
        SimpleNamespace(created_at=old, next=(), tasks=(), interrupts=("pending",)),
        SimpleNamespace(created_at=now.isoformat(), next=(), tasks=(), interrupts=()),
    ]
    graph, saver = AsyncMock(), AsyncMock()
    graph.aget_state.side_effect = snapshots
    monkeypatch.setattr(maintenance, "get_graph", lambda: graph)
    monkeypatch.setattr(maintenance, "get_checkpointer", lambda: saver)
    monkeypatch.setattr(maintenance, "stale_threads", AsyncMock(side_effect=[["1:a", "1:b", "1:c", "1:d"], []]))
    assert asyncio.run(maintenance.prune_stale_threads()) == 1
    saver.aprune.assert_awaited_once_with(["1:a"], strategy="keep_latest")
