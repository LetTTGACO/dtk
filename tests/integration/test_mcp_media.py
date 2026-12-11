"""Exercise the public MCP tools with a real key, database, and task queue."""

from __future__ import annotations

import asyncio
import base64
import hashlib
import uuid
from datetime import UTC, datetime
from types import SimpleNamespace

import httpx
import pytest
import pytest_asyncio
from fastapi import FastAPI
from sqlalchemy import select

from dtk.api.middleware import DatabaseSessionMiddleware
from dtk.api.routes import downloads as download_routes
from dtk.core.config import Config
from dtk.core.db import session_scope
from dtk.core.types import Scope, UserRole
from dtk.db.models import ArchivedContent, MediaDownload, Task, VideoTask, VideoTaskArchive
from dtk.mcp import TOOL_NAMES, mount
from dtk.media import DownloaderClient
from dtk.ops import capacity
from dtk.services import archive, downloads, tasks, transcriptions
from dtk.transcriber import TranscriberClient
from tests.integration import test_api_support as support
from tests.integration.test_api_video_task_archive import archived_frame

api_app = support.api_app
pytestmark = pytest.mark.integration

BVID = "BV1AA1234abc"
DOUYIN_ID = "7100000000000000000"
SOURCE = b"saved-video"
DIGEST = hashlib.sha256(SOURCE).hexdigest()
JPEG = b"\xff\xd8frame\xff\xd9"


@pytest_asyncio.fixture
async def mcp_client(api_app, tmp_path, monkeypatch):
    app = FastAPI()
    app.state.settings = api_app.state.settings.model_copy(
        update={
            "downloader_url": "http://downloader.invalid:9100",
            "transcriber_url": "http://transcriber.invalid:9200",
        }
    )
    app.state.config = Config({"api.mcp_tool_timeout": 1})
    app.state.cipher = api_app.state.cipher
    app.add_middleware(DatabaseSessionMiddleware)
    app.include_router(download_routes.router)
    mount(app)
    monkeypatch.setattr(transcriptions, "MEDIA_PATH", tmp_path)
    monkeypatch.setattr(capacity, "MEDIA_PATH", str(tmp_path))
    monkeypatch.setattr(capacity, "default_paths", lambda: ())

    async def progress(client, job_id):
        return None

    monkeypatch.setattr(DownloaderClient, "job", progress)

    ready, stop = asyncio.Event(), asyncio.Event()

    async def lifespan():
        async with app.router.lifespan_context(app):
            ready.set()
            await stop.wait()

    runner = asyncio.create_task(lifespan())
    try:
        async with asyncio.timeout(5):
            await ready.wait()
        transport = httpx.ASGITransport(app=app)
        async with httpx.AsyncClient(transport=transport, base_url="http://testserver") as client:
            yield client
    finally:
        stop.set()
        await runner


async def rpc(client, key, method, params=None):
    response = await client.post(
        "/mcp/",
        headers={"Authorization": f"Bearer {key}", "Accept": "application/json, text/event-stream"},
        json={"jsonrpc": "2.0", "id": 1, "method": method, "params": params or {}},
    )
    assert response.status_code == 200, response.text
    # Streamable HTTP can reply with an SSE frame or a JSON message.
    if response.headers["Content-Type"].startswith("text/event-stream"):
        import json

        payload = next(line[6:] for line in response.text.splitlines() if line.startswith("data: "))
        return json.loads(payload)["result"]
    return response.json()["result"]


async def invoke(client, key, name, **arguments):
    return await rpc(client, key, "tools/call", {"name": name, "arguments": arguments})


async def call(client, key, name, **arguments):
    result = await invoke(client, key, name, **arguments)
    assert not result.get("isError"), result
    return result["structuredContent"]


async def finish_download(task_id, root, *, album=False):
    name = "image-1.jpeg" if album else "video.mp4"
    async with session_scope() as db:
        task = await db.get(VideoTask, uuid.UUID(task_id))
        assert task is not None and task.download_id is not None
        row = await db.get(MediaDownload, task.download_id)
        assert row is not None
        post = SimpleNamespace(
            platform=row.platform,
            content_id=row.content_id,
            author_uid="author",
            kind="image_album" if album else "video",
            web_url="https://example.invalid",
            title="Fixture",
            description="",
            platform_created_at=None,
            duration_ms=None,
            author_nickname="Author",
            music_id=None,
            music_title=None,
            tags=[],
            location=None,
            last_seen_at=datetime.now(UTC),
            media={},
        )
        await downloads.adopt(db, row, post)
        payload = downloads.job_payload(row, post, downloads.plan_for(post, max_file_bytes=4096))
        directory = root / payload["platform"] / payload["author_uid"] / payload["content_id"]
        assert directory == root / row.directory
        directory.mkdir(parents=True)
        (directory / name).write_bytes(SOURCE)
        row.state = "done"
        row.files = [
            {
                "name": name,
                "kind": "image" if album else "video",
                "state": "done",
                "sha256": DIGEST,
                "bytes": len(SOURCE),
            }
        ]
        return row.directory


async def finish_transcription(task_id, text):
    async with session_scope() as db:
        task = await db.get(VideoTask, uuid.UUID(task_id))
        assert task is not None and task.transcription_id is not None
        await transcriptions.apply_result(
            db,
            task.transcription_id,
            {
                "text": text,
                "segments": [{"start_ms": 1000, "end_ms": 2000, "text": text}],
            },
        )
        return str(task.transcription_id)


async def test_mcp_media_pipeline(mcp_client, tmp_path, monkeypatch):
    user = await support.make_user(role=UserRole.OPERATOR)
    key = await support.make_api_key(
        user,
        scopes=(
            Scope.BILIBILI_READ,
            Scope.MEDIA_READ,
            Scope.MEDIA_WRITE,
            Scope.TRANSCRIPTION_WRITE,
        ),
    )
    platform_key = await support.make_api_key(user, scopes=(Scope.BILIBILI_READ,))
    media_key = await support.make_api_key(user, scopes=(Scope.MEDIA_READ,))

    catalog = await rpc(mcp_client, key, "tools/list")
    assert [item["name"] for item in catalog["tools"]] == list(TOOL_NAMES)
    assert len(catalog["tools"]) == 13

    async def tool(name, **args):
        return await call(mcp_client, key, name, **args)

    source, duplicate = await asyncio.gather(
        tool("download_media", url=f"Share https://www.bilibili.com/video/{BVID}?p=2"),
        tool("download_media", platform="bilibili", content_id=BVID, part=2),
    )
    task_id = source["task_id"]
    assert duplicate["task_id"] == task_id
    assert source["part"] == 2 and source["download"]["state"] == "queued"
    state = await tool("get_task", task_id=task_id, wait_seconds=1)
    assert state["task_id"] == task_id and state["download"]["state"] == "queued"

    directory = await finish_download(task_id, tmp_path)
    assert (await tool("get_task", task_id=task_id))["download"]["state"] == "done"
    reused = await tool("download_media", platform="bilibili", content_id=BVID, part=2)
    assert reused["task_id"] == task_id
    assert reused["download"]["files"] == [
        {"filename": "video.mp4", "kind": "video", "state": "done"}
    ]

    video = await tool("get_video", task_id=task_id)
    result_id = video["post"]["result_id"]
    assert video["post"]["state"] == "pending" and result_id != task_id
    assert video["download"]["state"] == "done"
    assert video["download"]["sha256"] == DIGEST and video["download"]["bytes"] == len(SOURCE)
    assert (await mcp_client.get(video["download"]["download_url"])).content == SOURCE
    async with session_scope() as db:
        job = await db.get(Task, uuid.UUID(result_id))
        assert job is not None and job.params["part"] == 2
        await tasks.finish(db, job.id, result={"data": {"title": "Part two"}})
    collected = await tool("get_task", result_id=result_id, wait_seconds=1)
    assert collected == {"result_id": result_id, "state": "done", "result": {"title": "Part two"}}
    assert (await invoke(mcp_client, key, "get_task", task_id=result_id))["isError"]
    assert (await invoke(mcp_client, key, "get_task", task_id=task_id, result_id=result_id))[
        "isError"
    ]

    restricted = await call(
        mcp_client, platform_key, "get_video", platform="bilibili", content_id=BVID, part=2
    )
    assert restricted["download"] == {"state": "forbidden"} and restricted["task_id"] is None
    media_only = await call(mcp_client, media_key, "get_video", task_id=task_id)
    assert media_only["post"] == {"state": "forbidden"}
    assert media_only["download"]["sha256"] == DIGEST
    assert (await invoke(mcp_client, platform_key, "get_frames", task_id=task_id, at_ms=[0]))[
        "isError"
    ]
    assert (await invoke(mcp_client, platform_key, "get_article", content_id=DOUYIN_ID))["isError"]

    started = await tool("transcribe_video", task_id=task_id)
    assert started == await tool("transcribe_video", task_id=task_id)
    assert started["task_id"] == task_id and started["transcription"]["state"] == "queued"
    transcript_id = await finish_transcription(task_id, "First version.")
    assert (await tool("get_task", task_id=task_id, stage="transcription", wait_seconds=1))[
        "transcription"
    ]["state"] == "done"
    original = await tool("get_transcript", task_id=task_id, limit=1, format="markdown")
    assert original["text"] == "First version." and original["page"]["next_offset"] is None
    assert "00:00:01.000" in original["markdown"]
    by_transcription = await tool("get_transcript", transcription_id=transcript_id)
    assert by_transcription["segments"] == original["segments"]
    assert "task_id" not in by_transcription
    assert (await tool("transcribe_video", task_id=task_id))["task_id"] == task_id

    revision, repeat = await asyncio.gather(
        tool("transcribe_video", task_id=task_id, refresh=True),
        tool("transcribe_video", task_id=task_id, refresh=True),
    )
    new_id = revision["task_id"]
    assert new_id == repeat["task_id"] and new_id != task_id
    await finish_transcription(new_id, "Second version.")
    assert (await tool("get_transcript", task_id=new_id))["text"] == "Second version."
    assert (await tool("get_transcript", task_id=task_id, limit=1, format="markdown")) == original

    async def decode(client, path, *, sha256, size, at_ms):
        assert (path, sha256, size) == (f"{directory}/video.mp4", DIGEST, len(SOURCE))
        return [
            {"requested_ms": time, "error": "FRAME_NOT_FOUND"}
            if time > 2000
            else {
                "requested_ms": time,
                "actual_ms": time + 10,
                "jpeg_base64": base64.b64encode(JPEG).decode(),
            }
            for time in at_ms
        ]

    monkeypatch.setattr(TranscriberClient, "frames", decode)
    frames = await invoke(mcp_client, key, "get_frames", task_id=task_id, at_ms=[1000, 9999, 500])
    assert frames["structuredContent"]["frames"] == [
        {"requested_ms": 1000, "actual_ms": 1010, "content_index": 1},
        {"requested_ms": 9999, "error": "FRAME_NOT_FOUND"},
        {"requested_ms": 500, "actual_ms": 510, "content_index": 2},
    ]
    assert [base64.b64decode(image["data"]) for image in frames["content"][1:]] == [JPEG, JPEG]
    by_transcript = await tool("get_frames", transcription_id=transcript_id, at_ms=[500])
    assert by_transcript["frames"] == [{"requested_ms": 500, "actual_ms": 510, "content_index": 1}]

    refreshed = await tool(
        "download_media", platform="bilibili", content_id=BVID, part=2, refresh=True
    )
    assert refreshed["task_id"] not in (task_id, new_id)
    assert (
        await tool("download_media", platform="bilibili", content_id=BVID, part=2, refresh=True)
    )["task_id"] == refreshed["task_id"]
    new_directory = await finish_download(refreshed["task_id"], tmp_path)
    assert new_directory != directory
    assert (await mcp_client.get(video["download"]["download_url"])).content == SOURCE


async def test_gallery_and_preserved_material(mcp_client, tmp_path):
    user = await support.make_user(role=UserRole.OPERATOR)
    key = await support.make_api_key(
        user,
        scopes=(
            Scope.DOUYIN_READ,
            Scope.MEDIA_READ,
            Scope.MEDIA_WRITE,
            Scope.TRANSCRIPTION_WRITE,
        ),
    )
    archive_key = await support.make_api_key(user, scopes=(Scope.ARCHIVE_READ,))

    gallery = await call(mcp_client, key, "download_media", platform="douyin", content_id=DOUYIN_ID)
    task_id = gallery["task_id"]
    await finish_download(task_id, tmp_path, album=True)
    assert (await call(mcp_client, key, "get_task", task_id=task_id))["download"]["state"] == "done"
    assert (await call(mcp_client, key, "download_media", platform="douyin", content_id=DOUYIN_ID))[
        "task_id"
    ] == task_id
    gallery_link = (await call(mcp_client, key, "get_video", task_id=task_id))["download"]
    assert gallery_link["filename"].endswith(".jpeg")
    assert (await mcp_client.get(gallery_link["download_url"])).content == SOURCE
    denied = await invoke(mcp_client, key, "transcribe_video", task_id=task_id)
    assert denied["isError"] and "no completed video" in denied["content"][0]["text"]

    public_id, frame_id = uuid.uuid4().hex, uuid.uuid4().hex
    async with session_scope() as db:
        db.add(
            VideoTaskArchive(
                id=uuid.UUID(public_id),
                public_id=public_id,
                platform="bilibili",
                content_id=BVID,
                snapshot_sha256=DIGEST,
            )
        )
        await db.flush()
        db.add(archived_frame(public_id, frame_id, JPEG, 1000, 1010))
        db.add(
            ArchivedContent(
                platform="douyin",
                content_id=DOUYIN_ID,
                author_uid="author",
                kind="article",
                first_seen_at=datetime.now(UTC),
                last_seen_at=datetime.now(UTC),
                title="Saved article",
                web_url=f"https://www.douyin.com/note/{DOUYIN_ID}",
                raw={
                    archive.COLLECTION_ARTICLE_KEY: {
                        "article_id": "456",
                        "title": "Saved article",
                        "markdown": "# Original",
                    }
                },
            )
        )
    image = await invoke(mcp_client, key, "get_frames", task_id=public_id, frame_id=frame_id)
    assert image["structuredContent"]["frames"][0]["frame_id"] == frame_id
    assert base64.b64decode(image["content"][1]["data"]) == JPEG
    assert await call(mcp_client, archive_key, "get_article", content_id=DOUYIN_ID) == {
        "article_id": "456",
        "title": "Saved article",
        "markdown": "# Original",
    }


async def test_short_link_reuses_the_resolution_after_timeout(mcp_client):
    user = await support.make_user(role=UserRole.OPERATOR)
    key = await support.make_api_key(user, scopes=(Scope.MEDIA_WRITE,))
    url = "Share https://b23.tv/fixture?p=2"
    result = await invoke(mcp_client, key, "download_media", url=url)
    assert result["isError"] and "still being resolved" in result["content"][0]["text"]
    async with session_scope() as db:
        job = await db.scalar(select(Task).where(Task.endpoint == "parse"))
        assert job is not None
        await tasks.finish(db, job.id, result={"url": f"https://www.bilibili.com/video/{BVID}"})
    completed = await call(mcp_client, key, "download_media", url=url)
    assert completed["part"] == 2 and completed["download"]["state"] == "queued"
    async with session_scope() as db:
        resolutions = (await db.scalars(select(Task).where(Task.endpoint == "parse"))).all()
        assert len(resolutions) == 1
