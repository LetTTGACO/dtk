from __future__ import annotations

import asyncio
import base64
import json
from uuid import uuid4

import httpx
import pytest
from docker.collection_lab import adapter
from fastapi.testclient import TestClient


def dtk_client(monkeypatch, respond):
    client = httpx.AsyncClient
    monkeypatch.setattr(
        adapter.httpx,
        "AsyncClient",
        lambda **kwargs: client(transport=httpx.MockTransport(respond), **kwargs),
    )


async def test_manual_video_tools_submit_and_transcribe_the_same_task(monkeypatch):
    monkeypatch.setenv("LAB_DTK_SUBMIT_KEY", "submission-key")
    task_id = str(uuid4())
    url = "https://b23.tv/BV1fy4y1n7m9?p=2"
    requests = []

    def respond(request):
        assert request.method == "POST"
        assert request.headers["X-API-Key"] == "submission-key"
        requests.append((request.url.path, json.loads(request.content)))
        return httpx.Response(200, json={"data": {"task_id": task_id}})

    dtk_client(monkeypatch, respond)
    submitted = await adapter.submit_video(url)
    transcribed = await adapter.start_transcription(submitted["task_id"])

    assert transcribed["task_id"] == submitted["task_id"] == task_id
    assert requests == [
        ("/api/v1/video-tasks", {"url": url}),
        (f"/api/v1/video-tasks/{task_id}/transcription", {}),
    ]


@pytest.mark.parametrize(
    ("stage", "states", "other_stage"),
    [
        ("download", ["queued", "partial"], "transcription"),
        ("transcription", ["running", "done"], "download"),
        ("transcription", ["not_requested"], "download"),
    ],
)
async def test_wait_for_task_uses_the_requested_stage(monkeypatch, stage, states, other_stage):
    monkeypatch.setenv("LAB_DTK_READ_KEY", "lab-reader-key")
    monkeypatch.setattr(adapter, "TASK_STATUS_POLL_SECONDS", 0)
    task_id = str(uuid4())
    remaining = iter(states)

    def respond(request):
        assert request.method == "GET"
        assert request.url.path == f"/api/v1/video-tasks/{task_id}"
        assert request.headers["X-API-Key"] == "lab-reader-key"
        return httpx.Response(
            200,
            json={
                "data": {
                    "task_id": task_id,
                    stage: {"state": next(remaining)},
                    other_stage: {"state": "running"},
                }
            },
        )

    dtk_client(monkeypatch, respond)
    result = await adapter.reader.call_tool("wait_for_task", {"task_id": task_id, "stage": stage})
    assert result.structured_content[stage]["state"] == states[-1]
    assert result.structured_content[other_stage]["state"] == "running"
    assert list(remaining) == []


async def test_wait_for_task_returns_its_last_status_when_a_poll_outlasts_the_wait(monkeypatch):
    monkeypatch.setattr(adapter, "TASK_STATUS_POLL_SECONDS", 0)
    task_id = str(uuid4())
    snapshot = {"task_id": task_id, "download": {"state": "running"}}
    calls = []

    async def get_status(identifier):
        calls.append(identifier)
        if len(calls) > 1:
            await asyncio.Event().wait()
        return snapshot

    monkeypatch.setattr(adapter, "get_task_status", get_status)
    assert await adapter.wait_for_task(task_id, timeout_seconds=1) == snapshot
    assert calls == [task_id, task_id]


@pytest.mark.parametrize("structured", [False, True])
def test_forwards_transcription_references_in_a_relay_completion(monkeypatch, structured):
    monkeypatch.setenv("LAB_INGRESS_SECRET", "ingress-key")
    monkeypatch.setenv("LAB_RELAY_TOKEN", "relay-key")
    monkeypatch.setenv("LAB_BILIBILI_COLLECTION_ID", "3,11")
    monkeypatch.setenv("LAB_STRUCTURED_EVENTS", "1" if structured else "0")
    event_id, subscription_id, transcription_id, download_id = (str(uuid4()) for _ in range(4))
    task_id = str(uuid4())
    delivered = []

    def respond(request):
        assert request.headers["Authorization"] == "Bearer relay-key"
        delivered.append(json.loads(request.content))
        return httpx.Response(200)

    dtk_client(monkeypatch, respond)
    with TestClient(adapter.ingress) as client:
        response = client.post(
            "/dtk/ingress-key",
            headers={"X-DTK-Event-ID": event_id},
            json={
                "event": "collection.transcript.completed",
                "event_id": event_id,
                "subscription_id": subscription_id,
                "platform": "bilibili",
                "collection_id": "11",
                "title": "\u6d4b\u8bd5\u89c6\u9891",
                "content_id": "BV1test",
                "content_kind": "video",
                "transcription_id": transcription_id,
                "download_id": download_id,
                "transcription_status": "with_text",
                "task_id": task_id,
            },
        )

    assert response.status_code == 204
    (delivery,) = delivered
    assert delivery["run_id"] == event_id
    assert delivery.get("subscription_id") == (subscription_id if structured else None)
    assert delivery.get("task_id") == (task_id if structured else None)
    summary = json.loads(delivery["summary"])
    assert summary["title"] == "\u6d4b\u8bd5\u89c6\u9891"
    assert summary["references"] == {
        "subscription_id": subscription_id,
        "transcription_id": transcription_id,
        "download_id": download_id,
        "transcription_status": "with_text",
        "task_id": task_id,
    }


async def test_mcp_reads_segments_and_returns_a_native_jpeg_content_block(monkeypatch):
    tools = await adapter.reader.list_tools()
    assert {tool.name for tool in tools} == {
        "get_article",
        "get_transcript",
        "get_frame",
        "get_frames",
        "get_video",
        "get_task_status",
        "wait_for_task",
    }

    monkeypatch.setenv("LAB_DTK_READ_KEY", "lab-reader-key")
    transcript, download = str(uuid4()), str(uuid4())
    segments = [{"start_ms": 302000, "end_ms": 304000, "text": "\u7247\u6bb5"}]
    jpeg = b"\xff\xd8test\xff\xd9"

    def respond(request):
        assert request.headers["X-API-Key"] == "lab-reader-key"
        if request.url.path.endswith("/frame"):
            assert request.url.path == f"/api/v1/transcriptions/{transcript}/frame"
            assert request.url.params["at_ms"] == "303000"
            return httpx.Response(
                200,
                content=jpeg,
                headers={
                    "Content-Type": "image/jpeg",
                    "X-DTK-Actual-Ms": "303012",
                    "X-DTK-Download-Id": download,
                    "X-DTK-Part": "2",
                },
            )
        assert request.url.path == f"/api/v1/transcriptions/{transcript}"
        return httpx.Response(
            200,
            json={
                "data": {
                    "state": "done",
                    "transcription_id": transcript,
                    "download_id": download,
                    "content_id": "BV1test",
                    "text": "\u7247\u6bb5",
                    "segments": segments,
                }
            },
        )

    dtk_client(monkeypatch, respond)
    result = await adapter.reader.call_tool("get_transcript", {"transcription_id": transcript})
    assert not result.is_error
    transcript_data = result.structured_content
    assert transcript_data["text"] == "\u7247\u6bb5"
    assert transcript_data["segments"] == segments
    assert transcript_data["download_id"] == download

    frame = await adapter.reader.call_tool(
        "get_frame", {"transcription_id": transcript, "at_ms": 303000}
    )
    assert not frame.is_error
    metadata, image = frame.content
    assert metadata.type == "text"
    assert json.loads(metadata.text) == {
        "transcription_id": transcript,
        "download_id": download,
        "requested_ms": 303000,
        "actual_ms": 303012,
        "part": 2,
    }
    assert image.type == "image"
    assert image.mime_type == "image/jpeg"
    assert base64.b64decode(image.data) == jpeg


async def test_mcp_returns_several_image_blocks_next_to_ordered_results(monkeypatch):
    monkeypatch.setenv("LAB_DTK_READ_KEY", "lab-reader-key")
    identifier = str(uuid4())
    jpeg = base64.b64encode(b"\xff\xd8jpeg\xff\xd9").decode()

    def respond(request):
        assert request.method == "POST"
        assert request.url.path == f"/api/v1/video-tasks/{identifier}/frames"
        assert request.headers["X-API-Key"] == "lab-reader-key"
        assert json.loads(request.content) == {"at_ms": [500, 100000, 200]}
        return httpx.Response(
            200,
            json={
                "data": {
                    "task_id": identifier,
                    "part": 2,
                    "frames": [
                        {"requested_ms": 500, "actual_ms": 510, "jpeg_base64": jpeg},
                        {"requested_ms": 100000, "error": "FRAME_NOT_FOUND"},
                        {"requested_ms": 200, "actual_ms": 205, "jpeg_base64": jpeg},
                    ],
                }
            },
        )

    dtk_client(monkeypatch, respond)
    result = await adapter.reader.call_tool(
        "get_frames", {"task_id": identifier, "at_ms": [500, 100000, 200]}
    )
    assert not result.is_error
    meta, first, second = result.content
    assert first.data == second.data == jpeg
    assert first.mime_type == second.mime_type == "image/jpeg"
    frames = json.loads(meta.text)["frames"]
    assert frames == [
        {"requested_ms": 500, "actual_ms": 510, "content_index": 1},
        {"requested_ms": 100000, "error": "FRAME_NOT_FOUND"},
        {"requested_ms": 200, "actual_ms": 205, "content_index": 2},
    ]
    assert result.structured_content["frames"] == frames
    assert result.meta is None

    tool = next(tool for tool in await adapter.reader.list_tools() if tool.name == "get_frames")
    assert not tool.meta
    assert not await adapter.reader.list_resources()


@pytest.mark.parametrize("on_disk", [True, False])
async def test_get_video_returns_a_signed_download_url_without_a_player(monkeypatch, on_disk):
    monkeypatch.setenv("LAB_DTK_READ_KEY", "lab-reader-key")
    monkeypatch.setenv("DTK_DOWNLOAD_BASE_URL", "http://dtk.lan:18123/")
    task, download = str(uuid4()), str(uuid4())
    size = 64 * 1024 * 1024
    digest = "a" * 64
    file_path = f"/api/v1/downloads/{download}/files/source%20%231.mkv"
    signed_path = f"{file_path}/signed?download_token=temporary-token"
    expires_at = "2026-12-09T07:00:00+00:00"

    def respond(request):
        assert request.headers["X-API-Key"] == "lab-reader-key"
        if request.method == "POST":
            assert on_disk
            assert request.url.raw_path.decode() == f"{file_path}/link"
            return httpx.Response(
                200,
                json={
                    "data": {
                        "download_path": signed_path,
                        "expires_at": expires_at,
                        "sha256": digest,
                    }
                },
            )
        if request.url.path == f"/api/v1/video-tasks/{task}":
            return httpx.Response(
                200,
                json={
                    "data": {
                        "part": 1,
                        "download": {"state": "done", "download_id": download},
                    }
                },
            )
        assert request.url.path == f"/api/v1/downloads/{download}"
        return httpx.Response(
            200,
            json={
                "data": {
                    "on_disk": on_disk,
                    "files": [
                        {
                            "kind": "video",
                            "state": "done",
                            "name": "source #1.mkv",
                            "export_name": "bilibili-BV1-example.mkv",
                            "content_type": "video/x-matroska",
                            "bytes": size,
                            "sha256": digest,
                        }
                    ],
                }
            },
        )

    dtk_client(monkeypatch, respond)
    if not on_disk:
        with pytest.raises(ValueError, match="video file is unavailable"):
            await adapter.get_video(task)
        return

    manifest = await adapter.reader.call_tool("get_video", {"task_id": task})
    assert not manifest.is_error
    assert manifest.structured_content == {
        "task_id": task,
        "part": 1,
        "download_id": download,
        "download_path": file_path,
        "download_url": f"http://dtk.lan:18123{signed_path}",
        "expires_at": expires_at,
        "filename": "bilibili-BV1-example.mkv",
        "mimeType": "video/x-matroska",
        "bytes": size,
        "sha256": digest,
    }
    assert manifest.meta is None
    assert [item.type for item in manifest.content] == ["text"]
    listings = {tool.name: tool for tool in await adapter.reader.list_tools()}
    assert not listings["get_video"].meta
    assert "get_video_chunk" not in listings
