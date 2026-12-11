"""Long-lived video references backed by the existing download and transcript records."""

from __future__ import annotations

import uuid
from typing import Any

from sqlalchemy import func, select
from sqlalchemy.dialects.postgresql import insert
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.orm import defer

from dtk.core.errors import InvalidParam, NotFound
from dtk.core.types import Platform
from dtk.db.models import MediaDownload, Transcription, VideoTask
from dtk.services import download_requests, downloads, transcription_requests, transcriptions


async def get(session: AsyncSession, task_id: uuid.UUID, *, lock: bool = False) -> VideoTask:
    task = await session.get(VideoTask, task_id, with_for_update=lock)
    if task is None:
        raise NotFound("no such video task")
    return task


async def download_for(session: AsyncSession, task: VideoTask) -> MediaDownload | None:
    return await downloads.get(session, task.download_id) if task.download_id else None


async def transcript_for(
    session: AsyncSession, task: VideoTask, *, include_text: bool = False
) -> Transcription | None:
    if task.transcription_id is None:
        return None
    options = () if include_text else (defer(Transcription.text), defer(Transcription.segments))
    return await session.get(Transcription, task.transcription_id, options=options)


async def _primary_task(
    session: AsyncSession, *, platform: str, content_id: str, part: int
) -> VideoTask:
    target = {"platform": platform, "content_id": content_id, "part": part, "revision": 1}
    await session.execute(
        insert(VideoTask)
        .values(**target)
        .on_conflict_do_nothing(constraint="uq_video_tasks_revision")
    )
    return (
        await session.execute(select(VideoTask).filter_by(**target).with_for_update())
    ).scalar_one()


async def register_collection_material(
    session: AsyncSession, download: MediaDownload, transcript_id: uuid.UUID | None
) -> VideoTask:
    """Reuse the exact collection material without replacing existing bindings."""
    target = {
        "platform": download.platform,
        "content_id": download.content_id,
        "part": download.part or 1,
    }
    # Serialize registrations for this target with each other and manual submit.
    primary = await _primary_task(
        session, platform=download.platform, content_id=download.content_id, part=download.part or 1
    )
    versions = (
        await session.scalars(select(VideoTask).filter_by(**target).order_by(VideoTask.revision))
    ).all()
    exact = next(
        (
            task
            for task in versions
            if task.download_id == download.id and task.transcription_id == transcript_id
        ),
        None,
    )
    if exact is not None:
        return exact
    if transcript_id is None:
        for task in versions:
            if task.download_id == download.id:
                transcript = await transcript_for(session, task)
                if transcript is not None and transcript.state in transcriptions.OPENABLE_STATES:
                    return task
    open_task = next(
        (
            task
            for task in versions
            if task.download_id == download.id and task.transcription_id is None
        ),
        None,
    )
    if open_task is not None:
        # Manual transcription also locks the task row. Refresh after acquiring
        # its lock so a concurrent binding can't be overwritten.
        open_task = await session.get(
            VideoTask, open_task.id, with_for_update=True, populate_existing=True
        )
        assert open_task is not None
        if open_task.transcription_id is None:
            open_task.transcription_id = transcript_id
            return open_task
        if open_task.transcription_id == transcript_id:
            return open_task
    if primary.download_id is None:
        primary.download_id = download.id
        primary.transcription_id = transcript_id
        return primary
    task = VideoTask(
        **target,
        revision=versions[-1].revision + 1,
        download_id=download.id,
        transcription_id=transcript_id,
    )
    session.add(task)
    await session.flush()
    return task


async def latest(
    session: AsyncSession,
    platform: Platform,
    content_id: str,
    part: int | None,
    *,
    download_id: uuid.UUID | None = None,
) -> VideoTask | None:
    candidates = select(VideoTask).where(
        VideoTask.platform == platform.value,
        VideoTask.content_id == content_id,
        VideoTask.part == (part or 1),
        VideoTask.download_id.is_not(None),
    )
    if download_id is not None:
        candidates = candidates.where(VideoTask.download_id == download_id)
    return await session.scalar(candidates.order_by(VideoTask.revision.desc()).limit(1))


async def submit(
    session: AsyncSession,
    *,
    url: str | None = None,
    platform: Platform | None = None,
    content_id: str | None = None,
    config: Any,
    downloader_configured: bool,
    requested_by: uuid.UUID | None,
    part: int | None = None,
    refresh: bool = False,
) -> VideoTask:
    platform, content_id = download_requests.resolve_target(
        url=url, platform=platform, content_id=content_id
    )
    part = download_requests.resolve_part(platform, part, url)
    if part is not None and part > 2**31 - 1:
        raise InvalidParam("the video part number is too large")

    primary = await _primary_task(
        session, platform=platform.value, content_id=content_id, part=part or 1
    )
    target = {"platform": platform.value, "content_id": content_id, "part": part or 1}
    versions = (
        await session.scalars(
            select(VideoTask).filter_by(**target).order_by(VideoTask.revision.desc())
        )
    ).all()
    live, stored = await downloads.existing_for(
        session, platform.value, content_id, part, verify_files=not refresh
    )
    reusable = live or (None if refresh else stored)
    if reusable is not None:
        for version in versions:
            if version.download_id == reusable.id:
                return version

    task = primary
    if primary.download_id is not None or primary.transcription_id is not None:
        task = VideoTask(**target, revision=versions[0].revision + 1)
        session.add(task)

    def bind(download_id: uuid.UUID) -> None:
        task.download_id = download_id

    if reusable is not None:
        bind(reusable.id)
    else:
        started = await download_requests.start(
            session,
            config=config,
            downloader_configured=downloader_configured,
            url=None,
            platform=platform,
            content_id=content_id,
            part=part,
            requested_by=requested_by,
            bind=bind,
            isolate_files=True,
        )
        if started.reused:
            bind(started.download_id)
    await session.flush()
    return task


async def start_transcription(
    session: AsyncSession,
    task: VideoTask,
    *,
    config: Any,
    requested_by: uuid.UUID | None,
    refresh: bool = False,
) -> None:
    transcript = await transcript_for(session, task)
    if transcript is not None and transcript.state in transcriptions.OPENABLE_STATES:
        return
    if task.transcription_id is not None and transcript is None:
        raise NotFound("the video task's transcript was removed")
    if task.download_id is None:
        raise InvalidParam("the video task has no downloaded source")

    def bind(transcription_id: uuid.UUID) -> None:
        task.transcription_id = transcription_id

    started = await transcription_requests.start(
        session,
        config=config,
        download_id=task.download_id,
        refresh=refresh,
        requested_by=requested_by,
        bind=bind,
        verify_source=True,
    )
    if started.reused is not None:
        bind(started.row.id)


async def retranscribe(
    session: AsyncSession,
    *,
    previous_task_id: uuid.UUID,
    download: MediaDownload,
    config: Any,
    requested_by: uuid.UUID | None,
) -> VideoTask:
    """Start a separate material revision, reusing the same request while it is active."""
    primary = await _primary_task(
        session, platform=download.platform, content_id=download.content_id, part=download.part or 1
    )
    active = await session.scalar(
        select(VideoTask)
        .join(Transcription, Transcription.id == VideoTask.transcription_id)
        .where(
            VideoTask.previous_task_id == previous_task_id,
            VideoTask.download_id == download.id,
            Transcription.state.in_(transcriptions.LIVE_STATES),
        )
        .limit(1)
    )
    if active is not None:
        return active

    if primary.download_id is None and primary.transcription_id is None:
        primary.download_id = download.id
        primary.previous_task_id = previous_task_id
        await start_transcription(
            session, primary, config=config, requested_by=requested_by, refresh=True
        )
        return primary
    target = {
        "platform": download.platform,
        "content_id": download.content_id,
        "part": download.part or 1,
    }
    last_revision = await session.scalar(select(func.max(VideoTask.revision)).filter_by(**target))
    task = VideoTask(
        **target,
        revision=(last_revision or 0) + 1,
        download_id=download.id,
        previous_task_id=previous_task_id,
    )
    session.add(task)
    await start_transcription(session, task, config=config, requested_by=requested_by, refresh=True)
    return task


def status(
    task: VideoTask, download: MediaDownload | None, transcript: Transcription | None
) -> dict[str, Any]:
    source = transcriptions.video_entry(download) if download else None
    frame_available = bool(
        source
        and download
        and not download.files_removed_at
        and download.state in ("done", "partial")
    )
    transcription_state = "unavailable" if task.transcription_id else "not_requested"
    transcription_error = "transcript record is unavailable" if task.transcription_id else None
    if transcript is not None:
        transcription_state = transcript.state
        transcription_error = transcript.error

    return {
        "task_id": str(task.id),
        "platform": task.platform,
        "content_id": task.content_id,
        "part": task.part if task.platform == Platform.BILIBILI.value else None,
        "download": {
            "download_id": str(task.download_id) if task.download_id else None,
            "state": download.state if download else "unavailable",
            "error": download.error if download else "download record is unavailable",
        },
        "transcription": {"state": transcription_state, "error": transcription_error},
        "transcript_available": transcript is not None and transcript.state == "done",
        "frame_available": frame_available,
    }
