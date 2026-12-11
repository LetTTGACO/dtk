"""Queue and expose the durable work created by successful collection scans."""

from __future__ import annotations

import uuid
from datetime import UTC, datetime
from typing import Any, Final

from sqlalchemy import or_, select
from sqlalchemy.ext.asyncio import AsyncSession

from dtk.core.db import session_scope
from dtk.core.errors import InvalidParam, NotFound
from dtk.core.types import CollectionMode, TaskState
from dtk.db.models import (
    CollectionChannel,
    CollectionProcessing,
    MediaDownload,
    Task,
    Transcription,
)
from dtk.services import downloads, tasks, transcriptions

PROCESS_ENDPOINT: Final = "collection.process"
TEST_ENDPOINT: Final = "collection.channel_test"
EVENT_NAMES: Final = {
    CollectionMode.WATCH.value: "collection.item.discovered",
    CollectionMode.DOWNLOAD.value: "collection.download.completed",
    CollectionMode.TRANSCRIBE.value: "collection.transcript.completed",
}


async def tick(config: Any) -> None:
    """Queue a small batch. In-flight media is revisited only once it settles."""
    async with session_scope() as session:
        statement = (
            select(CollectionProcessing)
            .outerjoin(Task, Task.id == CollectionProcessing.task_id)
            .outerjoin(MediaDownload, MediaDownload.id == CollectionProcessing.download_id)
            .outerjoin(Transcription, Transcription.id == CollectionProcessing.transcription_id)
            .where(
                CollectionProcessing.state.not_in(("done", "failed")),
                CollectionProcessing.next_run_at <= datetime.now(UTC),
                or_(
                    Task.id.is_(None),
                    Task.state.not_in((TaskState.QUEUED.value, TaskState.RUNNING.value)),
                ),
                or_(
                    CollectionProcessing.state != "downloading",
                    MediaDownload.id.is_(None),
                    MediaDownload.state.not_in(downloads.LIVE_STATES),
                ),
                or_(
                    CollectionProcessing.state != "transcribing",
                    Transcription.id.is_(None),
                    Transcription.state.not_in(transcriptions.LIVE_STATES),
                ),
            )
            .order_by(CollectionProcessing.next_run_at, CollectionProcessing.id)
            .limit(int(config.get("watchlist.batch_size")))
            .with_for_update(of=CollectionProcessing, skip_locked=True)
        )
        rows = (await session.scalars(statement)).all()
        if not rows:
            return
        await tasks.refuse_when_queue_full(config, endpoint=PROCESS_ENDPOINT)
        queued: list[uuid.UUID] = []
        for row in rows:
            task_id = await tasks.create(session, PROCESS_ENDPOINT, {"event_id": str(row.id)})
            row.task_id = task_id
            queued.append(task_id)
    for task_id in queued:
        await tasks.enqueue(task_id, endpoint=PROCESS_ENDPOINT)


async def retry_delivery(
    session: AsyncSession, subscription_id: uuid.UUID, event_id: uuid.UUID
) -> None:
    row = await session.get(CollectionProcessing, event_id, with_for_update=True)
    if row is None or row.subscription_id != subscription_id:
        raise NotFound("no such collection processing record")
    if row.state != "failed" or row.failed_stage != "notifying":
        raise InvalidParam("only a failed completion notification can be retried")
    row.state = "notifying"
    row.next_run_at = datetime.now(UTC)
    row.finished_at = None
    row.failed_stage = None
    row.error = None
    row.attempts = 0


async def recent(session: AsyncSession, subscription_id: uuid.UUID) -> list[dict[str, Any]]:
    result = await session.execute(
        select(CollectionProcessing, CollectionChannel.name)
        .outerjoin(CollectionChannel, CollectionChannel.id == CollectionProcessing.channel_id)
        .where(CollectionProcessing.subscription_id == subscription_id)
        .order_by(CollectionProcessing.created_at.desc(), CollectionProcessing.id)
        .limit(50)
    )
    return [
        {
            "event_id": str(row.id),
            "content_id": row.content_id,
            "title": row.title,
            "mode": row.mode,
            "state": row.state,
            "error": row.error,
            "failed_stage": row.failed_stage,
            "download_id": str(row.download_id) if row.download_id else None,
            "video_task_id": str(row.video_task_id) if row.video_task_id else None,
            "transcription_id": str(row.transcription_id) if row.transcription_id else None,
            "transcription_status": row.transcription_status,
            "channel": channel,
            "attempts": row.attempts,
        }
        for row, channel in result.tuples()
    ]
