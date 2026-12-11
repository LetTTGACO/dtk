"""Bridge DTK collection completions and serve the lab's read-only MCP tools."""

from __future__ import annotations

import asyncio
import base64
import hmac
import json
import os
import re
import uuid
from typing import Annotated, Any, Literal
from urllib.parse import quote

import httpx
from fastapi import FastAPI, HTTPException, Request, Response
from mcp.server.mcpserver import MCPServer
from mcp.types import CallToolResult, ImageContent, TextContent, ToolAnnotations
from pydantic import Field
from starlette.responses import JSONResponse

from dtk.transcriber import MAX_FRAME_BATCH

ingress = FastAPI(docs_url=None, redoc_url=None, openapi_url=None)
reader = MCPServer(name=os.getenv("LAB_DTK_MCP_NAME", "DTK Collection Lab Reader"))

DTK_URL = os.getenv("LAB_DTK_URL", "http://127.0.0.1:18127")
RELAY_URL = os.getenv("LAB_RELAY_URL", "http://127.0.0.1:18291/events")
COMPLETIONS = {"collection.download.completed", "collection.transcript.completed"}
CONTENT_KINDS = {"article", "video", "image_album", "live", "unknown"}
TRANSCRIPTION_STATES = {"with_text", "no_text", "skipped_image_album"}
TASK_STATUS_POLL_SECONDS = 2


def _event_uuid(value: Any) -> str:
    try:
        return str(uuid.UUID(str(value)))
    except ValueError as exc:
        raise HTTPException(422, "Expected UUID") from exc


async def _event_body(request: Request) -> dict[str, Any]:
    body = bytearray()
    async for chunk in request.stream():
        body.extend(chunk)
        if len(body) > 16384:
            raise HTTPException(413)
    try:
        event = json.loads(body)
    except (ValueError, UnicodeError) as exc:
        raise HTTPException(400, "Expected JSON") from exc
    if not isinstance(event, dict):
        raise HTTPException(422, "Expected an object")
    return event


@ingress.get("/health")
def health() -> dict[str, str]:
    return {"status": "ok"}


@ingress.post("/dtk/{secret}")
async def completed(secret: str, request: Request) -> Response:
    if not hmac.compare_digest(secret.encode(), os.environ["LAB_INGRESS_SECRET"].encode()):
        raise HTTPException(404)
    event = await _event_body(request)
    event_id = _event_uuid(event.get("event_id"))
    if request.headers.get("X-DTK-Event-ID") != event_id:
        raise HTTPException(422, "Event ID does not match")

    event_name = event.get("event")
    if event_name == "collection.test":
        return Response(status_code=204)
    if not isinstance(event_name, str) or event_name not in COMPLETIONS:
        raise HTTPException(422, "Unknown completion event")
    platform = event.get("platform")
    if platform not in ("bilibili", "douyin"):
        raise HTTPException(422, "Unknown completion platform")
    allowed = os.getenv(f"LAB_{platform.upper()}_COLLECTION_ID", "").split(",")
    if not event.get("collection_id") or event["collection_id"] not in allowed:
        raise HTTPException(422, "Not a completion for a lab collection")

    content_id = event.get("content_id")
    if not isinstance(content_id, str) or not (
        content_id.isascii() and content_id.isalnum() and len(content_id) <= 64
    ):
        raise HTTPException(422, "Expected a valid work ID")
    kind = event.get("content_kind")
    if not isinstance(kind, str) or kind not in CONTENT_KINDS:
        raise HTTPException(422, "Expected a work kind")
    if kind == "article" and (platform != "douyin" or not content_id.isdigit()):
        raise HTTPException(422, "Expected a numeric Douyin article work ID")

    references = {"subscription_id": _event_uuid(event.get("subscription_id"))}
    structured_events = os.getenv("LAB_STRUCTURED_EVENTS") == "1"
    if kind == "video" and (structured_events or event.get("task_id") is not None):
        references["task_id"] = _event_uuid(event["task_id"])
    status = event.get("transcription_status")
    if event_name == "collection.transcript.completed":
        if not isinstance(status, str) or status not in TRANSCRIPTION_STATES:
            raise HTTPException(422, "Unknown transcription result")
        references["transcription_status"] = status
    for field in ("transcription_id", "download_id"):
        if event.get(field) is not None or status == "with_text":
            references[field] = _event_uuid(event.get(field))

    # The event relay transports run_id and summary. Include typed references
    # in the JSON summary alongside those fields.
    title = event.get("title")
    if not isinstance(title, str):
        title = ""
    summary = json.dumps(
        {
            "event": event_name,
            "platform": platform,
            "content_kind": kind,
            "content_id": content_id,
            "title": "".join(char if char.isprintable() else " " for char in title[:240]),
            "references": references,
        },
        ensure_ascii=False,
        separators=(",", ":"),
    )
    try:
        async with httpx.AsyncClient(timeout=8, trust_env=False) as client:
            completion = {"run_id": event_id, "summary": summary}
            if structured_events:
                completion["subscription_id"] = references["subscription_id"]
                if "task_id" in references:
                    completion["task_id"] = references["task_id"]
            result = await client.post(
                RELAY_URL,
                json=completion,
                headers={"Authorization": "Bearer " + os.environ["LAB_RELAY_TOKEN"]},
            )
    except httpx.HTTPError as exc:
        raise HTTPException(503, "Event relay unavailable") from exc
    if result.status_code in (409, 429) or result.status_code >= 500:
        raise HTTPException(503, "Relay has no acknowledgement yet")
    if result.status_code != 200:
        raise HTTPException(502, "Event relay refused the completion")
    return Response(status_code=204)


def _material_id(value: str, name: str) -> str:
    try:
        return str(uuid.UUID(value))
    except ValueError as exc:
        raise ValueError(f"Provide a valid {name}.") from exc


def _video_reference(task_id: str | None, transcription_id: str | None) -> tuple[str, str, str]:
    if (task_id is None) == (transcription_id is None):
        raise ValueError("Provide exactly one of task_id or transcription_id.")
    if task_id is not None:
        identifier = _material_id(task_id, "task_id")
        return f"/api/v1/video-tasks/{identifier}", "task_id", identifier
    assert transcription_id is not None
    identifier = _material_id(transcription_id, "transcription_id")
    return f"/api/v1/transcriptions/{identifier}", "transcription_id", identifier


async def _call_dtk(
    path: str,
    key: str,
    *,
    params: dict[str, str | int] | None = None,
    timeout: float = 8,
    body: dict[str, Any] | None = None,
) -> httpx.Response:
    async with httpx.AsyncClient(timeout=timeout, trust_env=False) as client:
        headers = {"X-API-Key": os.environ[key]}
        if body is None:
            result = await client.get(f"{DTK_URL}{path}", params=params, headers=headers)
        else:
            result = await client.post(f"{DTK_URL}{path}", json=body, headers=headers)
    return result.raise_for_status()


async def get_task_status(task_id: str) -> dict[str, Any]:
    """Check download and transcription progress for a durable video task."""
    path, _, _ = _video_reference(task_id, None)
    result = await _call_dtk(path, "LAB_DTK_READ_KEY")
    return result.json()["data"]


async def wait_for_task(
    task_id: str,
    stage: Literal["download", "transcription"] = "download",
    timeout_seconds: Annotated[int, Field(ge=1, le=45)] = 45,
) -> dict[str, Any]:
    """Wait for the selected stage of an existing video task for up to 45 seconds.

    Return the latest status when the stage settles or the wait expires.
    Use the same task_id to continue waiting if the stage is still queued or running.
    """
    latest = None
    try:
        async with asyncio.timeout(timeout_seconds):
            while True:
                latest = await get_task_status(task_id)
                if latest[stage]["state"] not in ("queued", "running"):
                    return latest
                await asyncio.sleep(TASK_STATUS_POLL_SECONDS)
    except TimeoutError:
        if latest is not None:
            return latest
        raise TimeoutError("No video task status was available before the wait expired.") from None


async def submit_video(
    url: Annotated[str, Field(min_length=1, max_length=4096)],
) -> dict[str, Any]:
    """Submit a video link or share text for download and return its durable task_id."""
    result = await _call_dtk(
        "/api/v1/video-tasks", "LAB_DTK_SUBMIT_KEY", body={"url": url}, timeout=30
    )
    return result.json()["data"]


async def start_transcription(task_id: str) -> dict[str, Any]:
    """Start transcription for a downloaded video and keep the same task_id."""
    path, _, _ = _video_reference(task_id, None)
    result = await _call_dtk(f"{path}/transcription", "LAB_DTK_SUBMIT_KEY", body={})
    return result.json()["data"]


async def get_transcript(
    transcription_id: str | None = None,
    task_id: str | None = None,
    start_ms: Annotated[int | None, Field(ge=0, le=2**53 - 1)] = None,
    end_ms: Annotated[int | None, Field(gt=0, le=2**53 - 1)] = None,
    limit: Annotated[int | None, Field(ge=1, le=200)] = None,
    offset: Annotated[int | None, Field(ge=0, le=2**53 - 1)] = None,
    format: Literal["json", "markdown"] = "json",
) -> dict[str, Any]:
    """Read text and segments by task_id or legacy transcription_id.

    Filter to segments overlapping [start_ms, end_ms), and use page.next_offset
    to continue with the same time window. Choose markdown for timestamped Markdown.
    With no options the full text and all segments are returned.
    """
    path, id_field, identifier = _video_reference(task_id, transcription_id)
    if task_id is not None:
        path += "/transcript"
    params: dict[str, str | int] = {
        key: value
        for key, value in (
            ("start_ms", start_ms),
            ("end_ms", end_ms),
            ("limit", limit),
            ("offset", offset),
        )
        if value is not None
    }
    if format != "json":
        params["format"] = format
    result = await _call_dtk(path, "LAB_DTK_READ_KEY", params=params)
    data = result.json()["data"]
    if data["state"] != "done":
        raise ValueError("The transcript has not finished.")
    keys = (
        "download_id",
        "content_id",
        "text",
        "segments",
        "page",
        "markdown",
        "timestamp_kind",
        "original_sha256",
    )
    return {
        id_field: data.get(id_field, identifier),
        **{key: data[key] for key in keys if key in data},
    }


async def get_frame(
    at_ms: Annotated[int | None, Field(ge=0, le=2**53 - 1)] = None,
    transcription_id: str | None = None,
    task_id: str | None = None,
    frame_id: str | None = None,
) -> list[TextContent | ImageContent]:
    """Read a JPEG at a playback time, or by an original archived frame ID."""
    path, id_field, identifier = _video_reference(task_id, transcription_id)
    if (at_ms is None) == (frame_id is None) or (frame_id is not None and task_id is None):
        raise ValueError("Provide at_ms, or task_id together with an original archived frame_id.")
    params: dict[str, str | int] = {}
    if at_ms is not None:
        params["at_ms"] = at_ms
    if frame_id is not None:
        params["frame_id"] = _material_id(frame_id, "frame_id")
    result = await _call_dtk(
        f"{path}/frame",
        "LAB_DTK_READ_KEY",
        params=params,
        timeout=45,
    )
    if result.headers.get("Content-Type") != "image/jpeg":
        raise ValueError("DTK did not return a JPEG.")
    metadata = {
        id_field: result.headers.get("X-DTK-Task-Id", identifier),
        "download_id": result.headers.get("X-DTK-Download-Id"),
        "requested_ms": at_ms if at_ms is not None else int(result.headers["X-DTK-Requested-Ms"]),
        "actual_ms": int(result.headers["X-DTK-Actual-Ms"]),
    }
    if "X-DTK-Part" in result.headers:
        metadata["part"] = int(result.headers["X-DTK-Part"])
    if task_id is not None and "X-DTK-Source-SHA256" in result.headers:
        metadata["source_sha256"] = result.headers["X-DTK-Source-SHA256"]
    if "X-DTK-Frame-Id" in result.headers:
        metadata["frame_id"] = result.headers["X-DTK-Frame-Id"]
    return [
        TextContent(text=json.dumps(metadata), type="text"),
        ImageContent(data=base64.b64encode(result.content).decode("ascii"), mime_type="image/jpeg"),
    ]


async def get_frames(
    task_id: str,
    at_ms: Annotated[
        list[Annotated[int, Field(ge=0, le=2**53 - 1, strict=True)]],
        Field(min_length=1, max_length=MAX_FRAME_BATCH),
    ],
) -> CallToolResult:
    """Read up to six JPEGs. Each result has a content_index or an error in input order."""
    path, _, _ = _video_reference(task_id, None)
    result = await _call_dtk(
        f"{path}/frames", "LAB_DTK_READ_KEY", body={"at_ms": at_ms}, timeout=85
    )
    metadata = result.json()["data"]
    images: list[ImageContent] = []
    for item in metadata["frames"]:
        jpeg = item.pop("jpeg_base64", None)
        if jpeg is not None:
            item["content_index"] = len(images) + 1
            images.append(ImageContent(data=jpeg, mime_type="image/jpeg", type="image"))
    return CallToolResult(
        content=[TextContent(text=json.dumps(metadata), type="text"), *images],
        structuredContent=metadata,
    )


async def get_video(task_id: str) -> dict[str, Any]:
    """Return a temporary HTTP download URL, filename, and checksum for the original video.

    Save the file directly from download_url before expires_at. Call this tool again for a fresh link.
    """
    download_base = os.getenv("DTK_DOWNLOAD_BASE_URL", "").rstrip("/")
    if not download_base:
        raise ValueError("The DTK download base URL is not configured.")
    path, _, identifier = _video_reference(task_id, None)
    status = (await _call_dtk(path, "LAB_DTK_READ_KEY")).json()["data"]
    task_download = status["download"]
    if task_download["state"] not in ("done", "partial") or not task_download["download_id"]:
        raise ValueError("The task has no available video file.")
    download_id = _material_id(task_download["download_id"], "download_id")
    download_path = f"/api/v1/downloads/{download_id}"
    download = (await _call_dtk(download_path, "LAB_DTK_READ_KEY")).json()["data"]
    entry = next(
        (
            row
            for row in download["files"]
            if row.get("kind") == "video" and row.get("state") == "done"
        ),
        None,
    )
    if not download["on_disk"] or entry is None:
        raise ValueError("The task's video file is unavailable.")
    size = entry.get("bytes")
    digest = entry.get("sha256")
    if type(size) is not int or size <= 0:
        raise ValueError("The video has no valid file size.")
    if not isinstance(digest, str) or re.fullmatch(r"[a-f0-9]{64}", digest) is None:
        raise ValueError("The video has no verifiable source fingerprint.")
    file_path = f"{download_path}/files/{quote(entry['name'], safe='')}"
    link = (await _call_dtk(f"{file_path}/link", "LAB_DTK_READ_KEY", body={})).json()["data"]
    if link["sha256"] != digest:
        raise ValueError("The video changed while creating the link. Request a fresh link.")
    return {
        "task_id": identifier,
        "part": status["part"],
        "download_id": download_id,
        "download_path": file_path,
        "download_url": download_base + link["download_path"],
        "expires_at": link["expires_at"],
        "filename": entry["export_name"],
        "mimeType": entry.get("content_type") or "application/octet-stream",
        "bytes": size,
        "sha256": digest,
    }


async def get_article(content_id: str) -> dict[str, Any]:
    """Read the original Markdown of a saved Douyin article by content ID."""
    if not content_id.isascii() or not content_id.isdigit() or len(content_id) > 32:
        raise ValueError("Provide the numeric content_id from the article completion event.")
    result = await _call_dtk(
        f"/api/v1/archive/douyin/{content_id}",
        "LAB_DTK_ARTICLE_READ_KEY",
        params={"include_article": "true"},
    )
    article = result.json()["data"].get("article")
    if article is None:
        raise ValueError("This article has not been saved by the collection subscription.")
    return article


for tool in (
    get_article,
    get_transcript,
    get_frame,
    get_frames,
    get_task_status,
    wait_for_task,
    get_video,
):
    reader.add_tool(tool, annotations=ToolAnnotations(read_only_hint=True))

if os.getenv("LAB_DTK_SUBMIT_KEY"):
    for tool in (submit_video, start_transcription):
        reader.add_tool(
            tool,
            annotations=ToolAnnotations(
                read_only_hint=False, destructive_hint=False, idempotent_hint=True
            ),
        )

_mcp = reader.streamable_http_app(stateless_http=True, json_response=True)


async def mcp_app(scope: Any, receive: Any, send: Any) -> None:
    if scope["type"] == "http":
        headers = dict(scope["headers"])
        expected = ("Bearer " + os.environ["LAB_READER_TOKEN"]).encode()
        if not hmac.compare_digest(headers.get(b"authorization", b""), expected):
            await JSONResponse({"error": "Unauthorized"}, status_code=401)(scope, receive, send)
            return
    await _mcp(scope, receive, send)
