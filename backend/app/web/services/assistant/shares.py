"""对话分享：按「一问一答」为最小单元生成公开只读快照。

分享内容在创建时从当前历史拍快照写入 ``assistant.shares.payload``，公开读取不
依赖登录与原始会话；源会话后续继续对话、压缩或删除都不影响已发出的链接。
"""

from __future__ import annotations

import uuid
from datetime import UTC, datetime
from typing import Any

from app.web.exceptions.assistant import InvalidShareSelection, SessionNotFound, ShareNotFound
from app.web.repo.assistant import ShareRepository
from app.web.services.assistant.read_models import history

_TITLE_MAX = 80


def pair_turns(messages: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """把回显消息配成问答对；末尾只有提问没有回答的半轮不参与分享。"""
    turns: list[dict[str, Any]] = []
    pending_question: str | None = None
    for item in messages:
        role = item.get("role")
        if role == "user":
            pending_question = str(item.get("content") or "")
        elif role == "assistant" and pending_question is not None:
            turns.append(
                {
                    "question": pending_question,
                    "answer": str(item.get("content") or ""),
                    "citations": [
                        {k: v for k, v in citation.items() if k != "filename"}
                        for citation in item.get("citations") or []
                    ],
                }
            )
            pending_question = None
    return turns


def _share_title(question: str) -> str:
    text = " ".join(question.split())
    if not text:
        return "分享对话"
    return text[:_TITLE_MAX] + ("…" if len(text) > _TITLE_MAX else "")


class ShareService:
    """分享用例；仓储事务由本类显式提交。"""

    def __init__(self, repository: ShareRepository) -> None:
        self._repository = repository

    async def create(
        self,
        owner_id: int,
        session_id: str,
        turn_indexes: list[int],
    ) -> dict[str, Any]:
        """校验并保存所选问答快照，返回分享 ID 与标题。"""
        indexes = sorted(set(turn_indexes))
        if not indexes:
            raise InvalidShareSelection("请至少选择一组对话")
        data = await history(session_id, owner_id)
        turns = pair_turns(data.get("messages") or [])
        if not turns:
            raise SessionNotFound("会话不存在或还没有可分享的对话")
        if any(index < 0 or index >= len(turns) for index in indexes):
            raise InvalidShareSelection("分享的对话轮次不存在")

        selected = [
            {
                "question": turns[index]["question"],
                "answer": turns[index]["answer"],
                "citations": turns[index]["citations"],
            }
            for index in indexes
        ]
        title = _share_title(selected[0]["question"])
        share_id = uuid.uuid4().hex[:16]
        created_at = datetime.now(UTC)
        payload = {"title": title, "turns": selected}
        await self._repository.add(
            {
                "share_id": share_id,
                "owner_id": owner_id,
                "session_id": session_id,
                "title": title,
                "payload": payload,
                "created_at": created_at,
            }
        )
        await self._repository.commit()
        return {
            "share_id": share_id,
            "title": title,
            "created_at": created_at.isoformat(),
        }

    async def get_public(self, share_id: str) -> dict[str, Any]:
        """公开读取分享快照；不存在统一 404，不暴露属主与会话 ID。"""
        share = await self._repository.get(share_id)
        if share is None:
            raise ShareNotFound("分享链接不存在或已失效")
        payload = share.payload if isinstance(share.payload, dict) else {}
        created_at = share.created_at.isoformat() if share.created_at else ""
        return {
            "share_id": share.share_id,
            "title": share.title or payload.get("title") or "分享对话",
            "created_at": created_at,
            "turns": payload.get("turns") or [],
        }
