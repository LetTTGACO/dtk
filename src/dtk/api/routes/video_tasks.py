"""Submit and read durable video material one task at a time."""

from __future__ import annotations

import base64
import uuid
from typing import Annotated, Any

from fastapi import APIRouter, Depends, Path, Query, Request, Response
from pydantic import BaseModel, ConfigDict, Field
from sqlalchemy.ext.asyncio import AsyncSession

from dtk.api.deps import Principal
from dtk.api.routes import downloads as download_routes
from dtk.api.routes import operations
from dtk.api.routes.openapi import ASYNC_RESPONSES, I18N_KEY
from dtk.api.routes.support import guard, ok
from dtk.api.routes.transcriptions import (
    READ_SCOPES,
    TranscriptRead,
    _list_progress,
    _progress_for,
    ensure_transcriber,
    ensure_transcriber_configured,
    frame_response,
    transcript_source,
)
from dtk.core.config import BootstrapSettings
from dtk.core.errors import (
    Internal,
    InvalidParam,
    NotFound,
    QueueFull,
    RateLimited,
    TranscriberDown,
)
from dtk.core.types import Platform, Scope, TaskState, UserRole
from dtk.db.models import MediaDownload, VideoTask
from dtk.services import downloads, tasks, transcriptions, video_task_archives, video_tasks
from dtk.transcriber import (
    MAX_FRAME_BATCH,
    TranscriberBusy,
    TranscriberClient,
    TranscriberFrameNotFound,
    TranscriberUnavailable,
)
from dtk.urls import bilibili_part, first_url, identify

router = APIRouter(prefix="/api/v1/video-tasks", tags=["video-tasks"])

SHORT_LINK_WAIT_SECONDS = 20
TASK_ID = Path(description="The durable task ID returned by the video submission.")


class VideoRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    url: str = Field(min_length=1, max_length=4096, description="Video URL or pasted share text.")


async def _status(request: Request, task: VideoTask, *, progress: bool = False) -> dict[str, Any]:
    return await material_status(
        request.state.db, request.app.state.settings, task, progress=progress
    )


async def material_status(
    db: AsyncSession, settings: BootstrapSettings, task: VideoTask, *, progress: bool = False
) -> dict[str, Any]:
    download = await video_tasks.download_for(db, task)
    transcript = await video_tasks.transcript_for(db, task)
    result = video_tasks.status(task, download, transcript)
    if task.previous_task_id is not None:
        archive = await video_task_archives.find(db, task.previous_task_id)
        result["previous_task_id"] = archive.public_id if archive else str(task.previous_task_id)
    if progress:
        if download is not None and download.state in downloads.LIVE_STATES:
            live = await download_routes.download_progress(settings, [download])
            result["download"]["progress"] = live.get(str(download.id))
        if transcript is not None:
            result["transcription"]["progress"] = _list_progress(await _progress_for(transcript))
    return result


@router.post(
    "",
    summary="Submit a video for download",
    openapi_extra={I18N_KEY: "video_tasks_submit", **ASYNC_RESPONSES},
)
async def submit_video(
    request: Request,
    body: VideoRequest,
    principal: Principal = Depends(guard(scopes=(Scope.MEDIA_WRITE,), min_role=UserRole.OPERATOR)),
):
    """Accept a video URL or share text and return a durable task ID."""
    db = request.state.db
    kind = identify(first_url(body.url) or body.url)
    url = body.url
    part = None
    if kind.needs_expansion and kind.url:
        job_id, _ = await operations.submit(
            request,
            principal,
            endpoint=operations.Operation.PARSE.value,
            params={"url": kind.url, "video_target_only": True},
        )
        link_job = await tasks.wait_for(db, job_id, SHORT_LINK_WAIT_SECONDS)
        if link_job is None:
            raise QueueFull(
                "the short link is still being resolved; retry this submission",
                retry_after=2,
                details={"reason": "short_link_resolution_pending"},
            )
        if link_job.state is TaskState.FAILED:
            return operations.finished(request, link_job)
        resolved, _ = operations.unwrap(link_job.result)
        if not isinstance(resolved, dict) or not isinstance(resolved.get("url"), str):
            raise Internal("the short-link worker returned no video URL")
        url = resolved["url"]
        if kind.platform is Platform.BILIBILI:
            part = bilibili_part(body.url)
    task = await video_tasks.submit(
        db,
        url=url,
        part=part,
        config=request.app.state.config,
        downloader_configured=bool(request.app.state.settings.downloader_url),
        requested_by=principal.api_key_id,
    )
    await db.commit()
    result = await _status(request, task)
    return ok(
        request,
        result,
        status_code=202 if result["download"]["state"] in downloads.LIVE_STATES else 200,
    )


@router.get(
    "/{task_id}",
    summary="Read the status of a video task",
    openapi_extra={I18N_KEY: "video_tasks_status"},
)
async def get_task_status(
    request: Request,
    task_id: Annotated[uuid.UUID, TASK_ID],
    _principal: Principal = Depends(guard(scopes=(Scope.MEDIA_READ, Scope.MEDIA_WRITE))),
):
    """Read stored stage and availability, with live progress when available."""
    return ok(request, await read_status(request.state.db, request.app.state.settings, task_id))


async def read_status(
    db: AsyncSession, settings: BootstrapSettings, task_id: uuid.UUID, *, progress: bool = True
) -> dict[str, Any]:
    archive = await video_task_archives.find(db, task_id)
    if archive is not None:
        return await video_task_archives.status(db, archive)
    return await material_status(
        db, settings, await video_tasks.get(db, task_id), progress=progress
    )


@router.post(
    "/{task_id}/transcription",
    summary="Transcribe the downloaded video of a task",
    openapi_extra={I18N_KEY: "video_tasks_transcribe", **ASYNC_RESPONSES},
)
async def transcribe_task(
    request: Request,
    task_id: Annotated[uuid.UUID, TASK_ID],
    principal: Principal = Depends(
        guard(scopes=(Scope.TRANSCRIPTION_WRITE,), min_role=UserRole.OPERATOR)
    ),
):
    """Start or resume transcription while keeping the public task ID."""
    ensure_transcriber(request)
    db = request.state.db
    task = await video_tasks.get(db, task_id, lock=True)
    await video_tasks.start_transcription(
        db, task, config=request.app.state.config, requested_by=principal.api_key_id
    )
    await db.commit()
    result = await _status(request, task)
    return ok(
        request,
        result,
        status_code=202 if result["transcription"]["state"] in transcriptions.LIVE_STATES else 200,
    )


@router.post(
    "/{task_id}/retranscription",
    summary="Start a new transcription revision and keep the original",
    openapi_extra={I18N_KEY: "video_tasks_retranscribe", **ASYNC_RESPONSES},
)
async def retranscribe_task(
    request: Request,
    task_id: Annotated[uuid.UUID, TASK_ID],
    principal: Principal = Depends(
        guard(scopes=(Scope.TRANSCRIPTION_WRITE,), min_role=UserRole.OPERATOR)
    ),
):
    """Retranscribe the retained source under a new task ID."""
    ensure_transcriber(request)
    db = request.state.db
    task = await start_revision(
        db, task_id, config=request.app.state.config, requested_by=principal.api_key_id
    )
    await db.commit()
    return ok(request, await _status(request, task), status_code=202)


async def start_revision(
    db: AsyncSession, task_id: uuid.UUID, *, config: Any, requested_by: uuid.UUID | None
) -> VideoTask:
    archive = await video_task_archives.find(db, task_id)
    if archive is not None:
        download = await downloads.get(db, archive.download_id) if archive.download_id else None
        if download is not None and archive.retained_source_sha256:
            source = transcriptions.download_source(download)
            if source["sha256"] != archive.retained_source_sha256:
                raise InvalidParam("the video no longer matches the retained source")
    else:
        previous = await video_tasks.get(db, task_id)
        transcript = await video_tasks.transcript_for(db, previous)
        if transcript is None or transcript.state != "done":
            raise InvalidParam("finish the original transcription before requesting a new version")
        download = await video_tasks.download_for(db, previous)
        if download is not None:
            transcript_source(transcript, download)
    if download is None:
        raise NotFound("the original video source is unavailable")
    return await video_tasks.retranscribe(
        db,
        previous_task_id=task_id,
        download=download,
        config=config,
        requested_by=requested_by,
    )


@router.get(
    "/{task_id}/transcript",
    summary="Read the full transcript and timed segments",
    openapi_extra={I18N_KEY: "video_tasks_transcript"},
)
async def get_transcript(
    request: Request,
    options: Annotated[TranscriptRead, Query()],
    task_id: Annotated[uuid.UUID, TASK_ID],
    _principal: Principal = Depends(guard(scopes=READ_SCOPES)),
):
    """Read the completed transcript attached to the video task."""
    return ok(request, await read_transcript(request.state.db, task_id, options))


async def read_transcript(
    db: AsyncSession, task_id: uuid.UUID, options: TranscriptRead
) -> dict[str, Any]:
    archive = await video_task_archives.find(db, task_id, include_transcript=True)
    if archive is not None:
        return video_task_archives.read_transcript(archive, **options.model_dump())
    task = await video_tasks.get(db, task_id)
    transcript = await video_tasks.transcript_for(db, task, include_text=True)
    if transcript is None:
        raise NotFound("no transcript is available for this video task")
    if transcript.state != "done":
        raise InvalidParam("the transcription must be complete before reading the transcript")
    return {**transcriptions.read(transcript, **options.model_dump()), "task_id": str(task.id)}


@router.get(
    "/{task_id}/frame",
    summary="Read a JPEG from the video task's source",
    response_class=Response,
    openapi_extra={I18N_KEY: "video_tasks_frame"},
    responses={
        200: {"content": {"image/jpeg": {"schema": {"type": "string", "format": "binary"}}}}
    },
)
async def get_frame(
    request: Request,
    task_id: Annotated[uuid.UUID, TASK_ID],
    at_ms: Annotated[
        int | None,
        Query(ge=0, le=2**53 - 1, description="Milliseconds from the video playback start."),
    ] = None,
    frame_id: Annotated[
        uuid.UUID | None, Query(description="Original archived frame ID, in place of at_ms.")
    ] = None,
    _principal: Principal = Depends(guard(scopes=(Scope.MEDIA_READ,))),
) -> Response:
    """Read an original archived JPEG or decode from the task's verified video."""
    if (at_ms is None) == (frame_id is None):
        raise InvalidParam("provide exactly one of at_ms or frame_id")
    db = request.state.db
    archive = await video_task_archives.find(db, task_id)
    if archive is not None:
        frame = await video_task_archives.saved_frame(db, task_id, at_ms=at_ms, frame_id=frame_id)
        headers = {
            "X-DTK-Task-Id": archive.public_id,
            "X-DTK-Frame-Id": frame.id.hex,
            "X-DTK-Requested-Ms": str(at_ms if at_ms is not None else frame.requested_ms),
            "X-DTK-Actual-Ms": str(frame.actual_ms),
        }
        if archive.download_id is not None:
            headers["X-DTK-Download-Id"] = str(archive.download_id)
        if archive.part is not None:
            headers["X-DTK-Part"] = str(archive.part)
        return Response(frame.jpeg, media_type="image/jpeg", headers=headers)
    if at_ms is None:
        raise NotFound("frame_id is available only for archived video frames")
    download, source = await _frame_source(db, task_id)
    return await frame_response(request, download, source, at_ms)


async def _frame_source(
    db: AsyncSession, task_id: uuid.UUID
) -> tuple[MediaDownload, dict[str, Any]]:
    task = await video_tasks.get(db, task_id)
    download = await video_tasks.download_for(db, task)
    if download is None:
        raise NotFound("the video task's source is unavailable")
    transcript = await video_tasks.transcript_for(db, task)
    if transcript is not None and transcript.state == "done":
        source = transcript_source(transcript, download)
    else:
        try:
            source = transcriptions.download_source(download)
        except InvalidParam as exc:
            raise NotFound(str(exc)) from None
    return download, source


class VideoFrameBatch(BaseModel):
    model_config = ConfigDict(extra="forbid")

    at_ms: list[Annotated[int, Field(ge=0, le=2**53 - 1, strict=True)]] = Field(
        min_length=1,
        max_length=MAX_FRAME_BATCH,
        description="Playback times in milliseconds, in the order to return them.",
    )


@router.post(
    "/{task_id}/frames",
    summary="Read multiple JPEG frames from a video task",
    openapi_extra={I18N_KEY: "video_tasks_frames"},
)
async def get_frames(
    request: Request,
    task_id: Annotated[uuid.UUID, TASK_ID],
    body: VideoFrameBatch,
    _principal: Principal = Depends(guard(scopes=(Scope.MEDIA_READ,))),
):
    """Verify the source once and return each requested frame or its error in input order."""
    return ok(
        request,
        await read_frames(request.state.db, request.app.state.settings, task_id, body.at_ms),
    )


async def read_frames(
    db: AsyncSession, settings: BootstrapSettings, task_id: uuid.UUID, at_ms: list[int]
) -> dict[str, Any]:
    archive = await video_task_archives.find(db, task_id)
    if archive is not None:
        return {
            "task_id": archive.public_id,
            "download_id": str(archive.download_id) if archive.download_id else None,
            "part": archive.part,
            "frames": [await archived_frame(db, task_id, at_ms=time) for time in at_ms],
        }
    download, source = await _frame_source(db, task_id)
    return {
        "task_id": str(task_id),
        "download_id": str(download.id),
        "part": (download.part or 1) if download.platform == Platform.BILIBILI.value else None,
        "source_sha256": source["sha256"],
        "frames": await decode_frames(settings, download, source, at_ms),
    }


async def archived_frame(
    db: AsyncSession,
    task_id: uuid.UUID,
    *,
    at_ms: int | None = None,
    frame_id: uuid.UUID | None = None,
) -> dict[str, Any]:
    try:
        frame = await video_task_archives.saved_frame(db, task_id, at_ms=at_ms, frame_id=frame_id)
    except NotFound:
        reference = {"requested_ms": at_ms} if at_ms is not None else {"frame_id": str(frame_id)}
        return {**reference, "error": "FRAME_NOT_FOUND"}
    return {
        "requested_ms": at_ms if at_ms is not None else frame.requested_ms,
        "actual_ms": frame.actual_ms,
        "frame_id": frame.id.hex,
        "jpeg_base64": base64.b64encode(frame.jpeg).decode("ascii"),
    }


async def decode_frames(
    settings: BootstrapSettings,
    download: MediaDownload,
    source: dict[str, Any],
    at_ms: list[int],
) -> list[dict[str, Any]]:
    ensure_transcriber_configured(settings)
    client = TranscriberClient(settings.transcriber_url, token=settings.transcriber_token)
    try:
        return await client.frames(
            f"{download.directory}/{source['name']}",
            sha256=source["sha256"],
            size=source["bytes"],
            at_ms=at_ms,
        )
    except TranscriberFrameNotFound as exc:
        raise NotFound(str(exc)) from None
    except TranscriberBusy as exc:
        raise RateLimited(str(exc)) from None
    except TranscriberUnavailable as exc:
        raise TranscriberDown(str(exc)) from None
    finally:
        await client.aclose()
