"""Advance one collection item without waiting on a download or a transcript."""

from __future__ import annotations

import uuid
from collections.abc import Mapping
from datetime import UTC, datetime, timedelta
from functools import partial
from typing import TYPE_CHECKING, Any, Final

from dtk.core.errors import DtkError, Internal, InvalidParam, NotConfigured, NotFound, QueueFull
from dtk.core.logging import get_logger
from dtk.core.types import CollectionMode, CollectionTranscriptionStatus, ContentKind, Platform
from dtk.db.models import CollectionProcessing, CollectionSubscription, MediaDownload
from dtk.models import Content
from dtk.platforms.douyin import parser as douyin_parser
from dtk.services import (
    archive,
    collection_articles,
    collection_channels,
    download_requests,
    downloads,
    mcp_events,
    transcription_requests,
    transcriptions,
    video_tasks,
)
from dtk.services.collection_processing import EVENT_NAMES
from dtk.services.collection_subscriptions import SAVING_ARTICLE
from dtk.services.fetch import FetchContext
from dtk.worker import registry

if TYPE_CHECKING:
    from sqlalchemy.ext.asyncio import AsyncSession

    from dtk.worker.ops import OperationDeps

log = get_logger(__name__)
RETRY_DELAYS: Final = (15, 60, 300)


def _finish(row: CollectionProcessing, *, error: str | None = None) -> None:
    row.failed_stage = row.state if error else None
    row.error = error
    row.state = "failed" if error else "done"
    row.finished_at = datetime.now(UTC)


def _complete_media(row: CollectionProcessing, ready_at: datetime | None) -> None:
    row.ready_at = ready_at or datetime.now(UTC)
    if row.channel_id:
        row.state = "notifying"
    else:
        _finish(row)


def _is_downloaded_album(download: MediaDownload) -> bool:
    if download.state != "done":
        return False
    files = [file for file in download.files or [] if isinstance(file, dict)]
    return not any(file.get("kind") == "video" for file in files) and any(
        file.get("kind") == "image" and file.get("state") == "done" for file in files
    )


async def _save_article(
    deps: OperationDeps,
    session: AsyncSession,
    row: CollectionProcessing,
) -> None:
    if deps.fetch is None:
        raise Internal("this worker was started without a fetch pipeline")
    call = registry.resolve("douyin.content_detail", {"content_id": row.content_id}, deps.config())
    result = await deps.fetch.fetch(
        session,
        call.platform,
        call.endpoint,
        call.params,
        parse=partial(
            douyin_parser.parse_content, fetched_at=datetime.now(UTC), allow_articles=True
        ),
        ctx=FetchContext(task_id=row.task_id, guest_only=True, include_raw=True),
    )
    content = Content.model_validate(result.payload)
    if content.content_id != row.content_id or content.is_private or content.is_deleted:
        raise NotFound("the public article is unavailable")
    article = collection_articles.full_article(content)
    if article is None:
        row.attempts += 1
        error = "Douyin did not return the complete article"
        if row.attempts <= len(RETRY_DELAYS):
            row.error = error
            row.next_run_at = datetime.now(UTC) + timedelta(seconds=RETRY_DELAYS[row.attempts - 1])
        else:
            _finish(row, error=error)
        return
    await collection_articles.save(session, content, article)
    row.title = article["title"]
    row.transcription_status = CollectionTranscriptionStatus.SKIPPED_ARTICLE
    row.attempts = 0
    row.error = None
    _complete_media(row, None)


async def _advance(
    deps: OperationDeps,
    session: AsyncSession,
    row: CollectionProcessing,
    subscription: CollectionSubscription,
) -> None:
    if row.state == SAVING_ARTICLE:
        await _save_article(deps, session, row)
    elif row.state == "pending":
        started = await download_requests.start(
            session,
            config=deps.config(),
            downloader_configured=deps.downloader is not None,
            url=None,
            platform=Platform(subscription.platform),
            content_id=row.content_id,
            skip_existing=True,
        )
        row.download_id = started.download_id
        if row.content_kind == ContentKind.VIDEO.value:
            await _register_video_completion(session, row)
        row.state = "downloading"
    elif row.state == "downloading":
        download = await downloads.get(session, row.download_id) if row.download_id else None
        if download is None:
            raise NotFound("the collection item's download no longer exists")
        if download.state in downloads.LIVE_STATES:
            return
        if download.state not in ("done", "partial") or download.files_removed_at:
            _finish(row, error=download.error or "the collection item's download did not finish")
            return
        if row.video_task_id is None and transcriptions.video_entry(download) is not None:
            material = await video_tasks.register_collection_material(session, download, None)
            row.video_task_id = material.id
        if row.mode == CollectionMode.TRANSCRIBE.value:
            if _is_downloaded_album(download):
                row.transcription_status = CollectionTranscriptionStatus.SKIPPED_IMAGE_ALBUM
                _complete_media(row, download.finished_at)
                return
            if deps.transcriber is None:
                raise NotConfigured("the transcriber is not configured")
            await _start_transcription(deps, session, row, download)
        elif download.state == "done":
            _complete_media(row, download.finished_at)
        else:
            _finish(row, error=download.error or "only part of the download was saved")
    elif row.state == "transcribing":
        transcript = (
            await transcriptions.get(session, row.transcription_id)
            if row.transcription_id
            else None
        )
        if transcript is None:
            raise NotFound("the collection item's transcription no longer exists")
        if transcript.state == "done":
            if row.video_task_id is None:
                await _register_video_completion(session, row)
            row.transcription_status = (
                CollectionTranscriptionStatus.WITH_TEXT
                if (transcript.text or "").strip()
                else CollectionTranscriptionStatus.NO_TEXT
            )
            _complete_media(row, transcript.finished_at)
        elif transcript.state not in transcriptions.LIVE_STATES:
            _finish(
                row, error=transcript.error or "the collection item's transcription did not finish"
            )
    elif row.state == "notifying":
        await _notify(deps, session, row, subscription)


async def _register_video_completion(session: AsyncSession, row: CollectionProcessing) -> None:
    download = await downloads.get(session, row.download_id) if row.download_id else None
    if download is None:
        raise NotFound("the collection item's download no longer exists")
    material = await video_tasks.register_collection_material(
        session, download, row.transcription_id
    )
    row.video_task_id = material.id


async def _start_transcription(
    deps: OperationDeps, session: AsyncSession, row: CollectionProcessing, download: MediaDownload
) -> None:
    material = (
        await video_tasks.get(session, row.video_task_id, lock=True) if row.video_task_id else None
    )
    if material is not None and material.transcription_id is not None:
        row.transcription_id = material.transcription_id
        row.state = "transcribing"
        return

    def bind(transcription_id: uuid.UUID) -> None:
        if material is not None:
            material.transcription_id = transcription_id
        row.transcription_id = transcription_id
        row.state = "transcribing"

    started = await transcription_requests.start(
        session, config=deps.config(), download_id=download.id, refresh=False, bind=bind
    )
    if started.reused:
        bind(started.row.id)


async def _notify(
    deps: OperationDeps,
    session: AsyncSession,
    row: CollectionProcessing,
    subscription: CollectionSubscription,
) -> None:
    if row.channel_id is None or row.ready_at is None:
        raise Internal("the completion event is missing a channel or completion time")
    channel = await collection_channels.get(session, row.channel_id)
    article_saved = row.transcription_status == CollectionTranscriptionStatus.SKIPPED_ARTICLE
    event_mode = CollectionMode.DOWNLOAD.value if article_saved else row.mode
    payload = {
        "event": EVENT_NAMES[event_mode],
        "event_id": str(row.id),
        "subscription_id": str(row.subscription_id),
        "platform": subscription.platform,
        "collection_id": subscription.collection_id,
        "content_id": row.content_id,
        "title": row.title,
        "url": row.web_url,
        "completed_at": row.ready_at.isoformat(),
    }
    if row.download_id:
        payload["download_id"] = str(row.download_id)
    if row.transcription_id:
        payload["transcription_id"] = str(row.transcription_id)
    if article_saved:
        payload["content_kind"] = "article"
    elif row.mode != CollectionMode.WATCH.value:
        payload["content_kind"] = await _saved_media_kind(session, row, subscription.platform)
        if payload["content_kind"] == ContentKind.VIDEO.value:
            if row.video_task_id is None:
                # Work already waiting for notification at upgrade can register
                # here. Deliver on the next tick, after its task ID is committed.
                await _register_video_completion(session, row)
                return
            payload["task_id"] = str(row.video_task_id)
        if row.transcription_status is not None:
            payload["transcription_status"] = row.transcription_status
    delivery = await collection_channels.deliver(deps.cipher, channel, payload)
    row.attempts += 1
    if delivery.error and delivery.retryable and row.attempts <= len(RETRY_DELAYS):
        row.error = delivery.error
        row.next_run_at = datetime.now(UTC) + timedelta(seconds=RETRY_DELAYS[row.attempts - 1])
    else:
        _finish(row, error=delivery.error)


async def _saved_media_kind(session: AsyncSession, row: CollectionProcessing, platform: str) -> str:
    if row.transcription_id is not None:
        return ContentKind.VIDEO.value
    if row.transcription_status == CollectionTranscriptionStatus.SKIPPED_IMAGE_ALBUM:
        return ContentKind.IMAGE_ALBUM.value
    if row.download_id is not None:
        download = await downloads.get(session, row.download_id)
        if download is not None:
            kinds = {
                file.get("kind")
                for file in download.files or []
                if isinstance(file, dict) and file.get("state") == "done"
            }
            if ContentKind.VIDEO in kinds:
                return ContentKind.VIDEO.value
            if "image" in kinds:
                return ContentKind.IMAGE_ALBUM.value
    post = await archive.get(session, platform, row.content_id)
    return post.kind if post is not None else "unknown"


async def run(
    deps: OperationDeps, session: AsyncSession, params: Mapping[str, Any]
) -> dict[str, Any]:
    event_id = uuid.UUID(params["event_id"])
    task_id = uuid.UUID(params["_task_id"])
    row = await session.get(CollectionProcessing, event_id, with_for_update=True)
    if row is None or row.task_id != task_id or row.state in ("done", "failed"):
        return {"skipped": True}
    subscription = await session.get(CollectionSubscription, row.subscription_id)
    if subscription is None:
        return {"skipped": True}
    try:
        await _advance(deps, session, row, subscription)
    except Exception as exc:
        # Starting a media task can commit internally. Reacquire the work row
        # before changing it, and leave another worker's newer task alone.
        await session.rollback()
        row = await session.get(CollectionProcessing, event_id, with_for_update=True)
        if row is None or row.task_id != task_id:
            return {"skipped": True}
        if isinstance(exc, QueueFull):
            row.error = str(exc)
            row.next_run_at = datetime.now(UTC) + timedelta(seconds=exc.retry_after or 30)
        elif isinstance(exc, DtkError):
            _finish(row, error=str(exc))
        else:
            log.exception("collection.processing.failed", event_id=str(event_id))
            _finish(row, error="could not advance collection processing")
    else:
        # Let a DB failure roll back both writes. The processing loop can retry
        # the final transition without classifying a storage fault as media failure.
        if row.state == "done" and row.channel_id is None:
            if row.transcription_status == CollectionTranscriptionStatus.SKIPPED_ARTICLE:
                row.content_kind = "article"
            else:
                row.content_kind = await _saved_media_kind(session, row, subscription.platform)
                if row.content_kind == ContentKind.VIDEO.value and row.video_task_id is None:
                    await _register_video_completion(session, row)
            await mcp_events.enqueue(session, subscription, [row])
    return {"event_id": str(event_id), "state": row.state}


async def test_channel(
    deps: OperationDeps, session: AsyncSession, params: Mapping[str, Any]
) -> dict[str, Any]:
    channel = await collection_channels.get(session, uuid.UUID(params["channel_id"]))
    event_id = params["_task_id"]
    result = await collection_channels.deliver(
        deps.cipher,
        channel,
        {
            "event": "collection.test",
            "event_id": event_id,
            "completed_at": datetime.now(UTC).isoformat(),
        },
    )
    if result.error:
        raise InvalidParam(result.error)
    return {"event_id": event_id, "delivered": True}
