"""Read preserved video material through the video task interface."""

from __future__ import annotations

import hashlib
import uuid
from typing import Any, Literal

from sqlalchemy import case, func, or_, select
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.orm import defer

from dtk.core.errors import NotFound
from dtk.db.models import MediaDownload, VideoTaskArchive, VideoTaskArchiveFrame
from dtk.services import transcriptions


async def find(
    session: AsyncSession, task_id: uuid.UUID, *, include_transcript: bool = False
) -> VideoTaskArchive | None:
    options = (
        ()
        if include_transcript
        else (defer(VideoTaskArchive.transcript_json), defer(VideoTaskArchive.transcript_data))
    )
    return await session.get(VideoTaskArchive, task_id, options=options)


async def status(session: AsyncSession, archive: VideoTaskArchive) -> dict[str, Any]:
    download = (
        await session.get(MediaDownload, archive.download_id) if archive.download_id else None
    )
    has_frames = await session.scalar(
        select(VideoTaskArchiveFrame.id).where(VideoTaskArchiveFrame.task_id == archive.id).limit(1)
    )
    has_transcript = bool(
        await session.scalar(
            select(VideoTaskArchive.transcript_data.is_not(None)).where(
                VideoTaskArchive.id == archive.id
            )
        )
    )
    transcription_state = "done" if has_transcript else "not_requested"
    if not has_transcript and archive.original_status == "failed":
        transcription_state = "failed"
    return {
        "task_id": archive.public_id,
        "platform": archive.platform,
        "content_id": archive.content_id,
        "part": archive.part,
        "download": {
            "download_id": str(download.id) if download else None,
            "state": download.state
            if download and not download.files_removed_at
            else "unavailable",
            "error": download.error if download else None,
        },
        "transcription": {"state": transcription_state, "error": None},
        "transcript_available": has_transcript,
        "frame_available": has_frames is not None,
    }


def read_transcript(
    archive: VideoTaskArchive,
    *,
    start_ms: int | None = None,
    end_ms: int | None = None,
    limit: int | None = None,
    offset: int | None = None,
    format: Literal["json", "markdown"] = "json",
) -> dict[str, Any]:
    saved = archive.transcript_data
    if saved is None:
        raise NotFound("no preserved transcript is available for this video task")
    transcript = {
        **saved,
        "task_id": archive.public_id,
        "download_id": str(archive.download_id) if archive.download_id else None,
        "content_id": archive.content_id,
        "state": "done",
        "text_preview": saved["text"][:160],
    }
    if archive.transcript_json is not None:
        transcript["original_sha256"] = hashlib.sha256(archive.transcript_json).hexdigest()
    return transcriptions.read_segments(
        transcript, start_ms=start_ms, end_ms=end_ms, limit=limit, offset=offset, format=format
    )


async def saved_frame(
    session: AsyncSession,
    task_id: uuid.UUID,
    *,
    at_ms: int | None,
    frame_id: uuid.UUID | None = None,
) -> VideoTaskArchiveFrame:
    if frame_id is not None:
        frame = await session.get(VideoTaskArchiveFrame, (task_id, frame_id))
    elif at_ms is not None:
        exact_request = VideoTaskArchiveFrame.requested_ms == at_ms
        exact_actual = VideoTaskArchiveFrame.actual_ms == at_ms
        # Notes can display the saved frame time rounded to centiseconds.
        rounded_actual = (
            VideoTaskArchiveFrame.actual_ms.between(at_ms - 5, at_ms + 4)
            if at_ms % 10 == 0
            else exact_actual
        )
        frame = await session.scalar(
            select(VideoTaskArchiveFrame)
            .where(
                VideoTaskArchiveFrame.task_id == task_id,
                or_(exact_request, exact_actual, rounded_actual),
            )
            .order_by(
                case((exact_request, 0), (exact_actual, 1), else_=2),
                func.abs(VideoTaskArchiveFrame.actual_ms - at_ms),
                VideoTaskArchiveFrame.position,
            )
            .limit(1)
        )
    else:
        frame = None
    if frame is None:
        raise NotFound("no original JPEG is saved at that time or frame ID")
    return frame
