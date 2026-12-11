"""Durable media and article operations for the MCP tools."""

from __future__ import annotations

import uuid
from collections.abc import Callable
from typing import Any

from sqlalchemy import func, select

from dtk.core.config import BootstrapSettings, Config
from dtk.core.db import session_scope
from dtk.core.errors import InvalidParam, NotFound
from dtk.core.types import Platform
from dtk.db.models import MediaDownload, VideoTaskArchive
from dtk.services import (
    archive,
    collection_articles,
    downloads,
    transcriptions,
    video_task_archives,
    video_tasks,
)


class ServiceMaterials:
    def __init__(self, settings: BootstrapSettings, config: Callable[[], Config]) -> None:
        self.settings = settings
        self.config = config

    async def download(
        self,
        platform: Platform,
        content_id: str,
        part: int | None,
        *,
        refresh: bool,
        requested_by: uuid.UUID | None,
    ) -> dict[str, Any]:
        async with session_scope() as db:
            task = await video_tasks.submit(
                db,
                platform=platform,
                content_id=content_id,
                part=part,
                config=self.config(),
                downloader_configured=bool(self.settings.downloader_url),
                requested_by=requested_by,
                refresh=refresh,
            )
            row = await video_tasks.download_for(db, task)
            return {
                "task_id": str(task.id),
                "platform": task.platform,
                "content_id": task.content_id,
                "part": task.part if platform is Platform.BILIBILI else None,
                "download": {
                    "state": row.state if row is not None else "unavailable",
                    "files": [
                        {
                            "filename": entry["name"],
                            "kind": entry.get("kind"),
                            "state": entry.get("state"),
                        }
                        for entry in (row.files or [])
                        if isinstance(entry, dict) and entry.get("name")
                    ]
                    if row is not None and row.files_removed_at is None
                    else [],
                },
            }

    async def status(self, task_id: uuid.UUID, *, progress: bool = True) -> dict[str, Any]:
        from dtk.api.routes.video_tasks import read_status

        async with session_scope() as db:
            return await read_status(db, self.settings, task_id, progress=progress)

    async def find_reference(
        self,
        platform: Platform,
        content_id: str,
        part: int | None,
    ) -> str | None:
        async with session_scope() as db:
            live, stored = await downloads.existing_for(
                db, platform.value, content_id, part, verify_files=True
            )
            preferred = live or stored
            download_id = preferred.id if preferred else None
            task = await video_tasks.latest(db, platform, content_id, part, download_id=download_id)
            if task is not None:
                return str(task.id)
            saved = select(VideoTaskArchive.public_id).where(
                VideoTaskArchive.platform == platform.value,
                VideoTaskArchive.content_id == content_id,
                func.coalesce(VideoTaskArchive.part, 1) == (part or 1),
            )
            if download_id is not None:
                saved = saved.where(VideoTaskArchive.download_id == download_id)
            return await db.scalar(saved.order_by(VideoTaskArchive.public_id).limit(1))

    async def reference(self, task_id: uuid.UUID) -> tuple[str, str, str, int | None]:
        async with session_scope() as db:
            saved = await video_task_archives.find(db, task_id)
            if saved is not None:
                if saved.platform is None or saved.content_id is None:
                    raise NotFound("the archived task has no linked platform post")
                return saved.public_id, saved.platform, saved.content_id, saved.part
            task = await video_tasks.get(db, task_id)
            return str(task.id), task.platform, task.content_id, task.part

    async def saved_download(
        self,
        task_id: uuid.UUID | None,
        platform: Platform,
        content_id: str,
        part: int | None,
        *,
        base_url: str,
    ) -> dict[str, Any]:
        from dtk.api.routes.downloads import signed_media

        async with session_scope() as db:
            saved = None
            if task_id is None:
                live, stored = await downloads.existing_for(
                    db, platform.value, content_id, part, verify_files=True
                )
                row = live or stored
                if row is None:
                    recorded = await db.scalar(
                        select(MediaDownload.id)
                        .where(
                            MediaDownload.platform == platform.value,
                            MediaDownload.content_id == content_id,
                            func.coalesce(MediaDownload.part, 1) == (part or 1),
                        )
                        .limit(1)
                    )
                    return {"state": "unavailable" if recorded else "not_saved"}
            else:
                saved = await video_task_archives.find(db, task_id)
                if saved is not None:
                    row = await downloads.get(db, saved.download_id) if saved.download_id else None
                else:
                    row = await video_tasks.download_for(db, await video_tasks.get(db, task_id))
                if row is None:
                    return {"state": "unavailable"}
            if row.state in downloads.LIVE_STATES:
                return {"state": "not_ready"}
            if row.state not in ("done", "partial"):
                return {"state": "unavailable"}
            files = downloads.available_files(row)
            for kind in ("video", "image"):
                for entry in files:
                    if entry.get("kind") != kind:
                        continue
                    if (
                        saved is not None
                        and saved.retained_source_sha256
                        and (kind != "video" or entry.get("sha256") != saved.retained_source_sha256)
                    ):
                        continue
                    try:
                        link = await signed_media(db, self.settings, row.id, entry["name"])
                    except (NotFound, InvalidParam):
                        continue
                    return {
                        "state": "done",
                        "download_url": base_url + link.pop("download_path"),
                        **link,
                    }
            return {"state": "unavailable"}

    async def transcribe(
        self,
        task_id: uuid.UUID,
        *,
        refresh: bool,
        requested_by: uuid.UUID | None,
    ) -> dict[str, Any]:
        from dtk.api.routes.transcriptions import ensure_transcriber_configured
        from dtk.api.routes.video_tasks import material_status, start_revision

        async with session_scope() as db:
            saved = await video_task_archives.find(db, task_id)
            if saved is not None and not refresh:
                status = await video_task_archives.status(db, saved)
                if status["transcription"]["state"] == "done":
                    return status
                raise InvalidParam(
                    "use refresh to transcribe the retained source of an archived task"
                )
            if refresh:
                ensure_transcriber_configured(self.settings)
                task = await start_revision(
                    db, task_id, config=self.config(), requested_by=requested_by
                )
            else:
                task = await video_tasks.get(db, task_id, lock=True)
                row = await video_tasks.transcript_for(db, task)
                if row is None or row.state not in transcriptions.OPENABLE_STATES:
                    ensure_transcriber_configured(self.settings)
                    await video_tasks.start_transcription(
                        db, task, config=self.config(), requested_by=requested_by
                    )
            return await material_status(db, self.settings, task)

    async def transcript(
        self,
        task_id: uuid.UUID | None,
        transcription_id: uuid.UUID | None,
        **options: Any,
    ) -> dict[str, Any]:
        from dtk.api.routes.transcriptions import TranscriptRead
        from dtk.api.routes.video_tasks import read_transcript

        async with session_scope() as db:
            if task_id is not None:
                return await read_transcript(db, task_id, TranscriptRead(**options))
            assert transcription_id is not None
            row = await transcriptions.get(db, transcription_id)
            if row is None:
                raise NotFound("no such transcription")
            if row.state != "done":
                raise InvalidParam(
                    "the transcription must be complete before reading the transcript"
                )
            result = transcriptions.read(row, **options)
            result.pop("task_id", None)
            return result

    async def frames(
        self,
        task_id: uuid.UUID | None,
        transcription_id: uuid.UUID | None,
        *,
        at_ms: list[int] | None,
        frame_id: uuid.UUID | None,
    ) -> dict[str, Any]:
        from dtk.api.routes.transcriptions import transcript_source
        from dtk.api.routes.video_tasks import archived_frame, decode_frames, read_frames

        async with session_scope() as db:
            if frame_id is not None:
                assert task_id is not None
                saved = await video_task_archives.find(db, task_id)
                return {
                    "task_id": saved.public_id if saved is not None else str(task_id),
                    "frames": [await archived_frame(db, task_id, frame_id=frame_id)],
                }
            assert at_ms is not None
            if task_id is not None:
                return await read_frames(db, self.settings, task_id, at_ms)
            assert transcription_id is not None
            row = await transcriptions.get(db, transcription_id)
            if row is None:
                raise NotFound("no such transcription")
            download = await downloads.get(db, row.download_id) if row.download_id else None
            source = transcript_source(row, download)
            assert download is not None
            return {
                "transcription_id": str(row.id),
                "download_id": str(download.id),
                "frames": await decode_frames(self.settings, download, source, at_ms),
            }

    async def article(self, content_id: str) -> dict[str, Any]:
        async with session_scope() as db:
            row = await archive.get(db, Platform.DOUYIN.value, content_id)
            article = collection_articles.saved(row) if row is not None else None
            if article is None:
                raise NotFound("this Douyin article has not been saved")
            return {key: article[key] for key in ("article_id", "title", "markdown")}
