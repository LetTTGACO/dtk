"""A material task survives the disappearance of the jobs that ran it."""

from __future__ import annotations

import asyncio
import uuid

import pytest
from sqlalchemy import delete, select

from dtk.core.db import session_scope
from dtk.core.types import Scope
from dtk.db.models import MediaDownload, Task
from dtk.ops import capacity
from dtk.services import transcriptions, video_tasks
from dtk.transcriber import TranscriberClient
from tests.integration import test_api_support as support

api_app = support.api_app
pytestmark = pytest.mark.integration


async def test_collection_material_reuses_id_and_preserves_versions(api_app, db_engine):
    async with session_scope() as session:
        download = MediaDownload(
            platform="bilibili",
            content_id="BV1AA1234abc",
            author_uid="42",
            part=2,
            state="done",
            directory="bilibili/42/BV1AA1234abc-p2",
            files=[{"kind": "video", "state": "done", "name": "video.mp4", "sha256": "a" * 64}],
        )
        session.add(download)
        await session.flush()
        download_id = download.id
        first = await video_tasks.register_collection_material(session, download, None)
        public_id = first.id

    async def bind(transcript_id):
        async with session_scope() as session:
            source = await session.get(MediaDownload, download_id)
            assert source is not None
            return (
                await video_tasks.register_collection_material(session, source, transcript_id)
            ).id

    original_text, revised_text = uuid.uuid4(), uuid.uuid4()
    assert await asyncio.gather(bind(original_text), bind(original_text)) == [public_id, public_id]
    later_id = await bind(revised_text)
    assert later_id != public_id
    assert await bind(revised_text) == later_id
    assert await bind(original_text) == public_id
    async with session_scope() as session:
        for identifier, transcript_id in ((public_id, original_text), (later_id, revised_text)):
            row = await video_tasks.get(session, identifier)
            assert (row.download_id, row.transcription_id, row.part) == (
                download_id,
                transcript_id,
                2,
            )


async def test_video_task_reads_the_same_source_before_and_after_transcription(
    api_app, db_engine, redis_client, tmp_path, monkeypatch
):
    api_app.state.settings = api_app.state.settings.model_copy(
        update={
            "downloader_url": "http://downloader.invalid:9100",
            "transcriber_url": "http://transcriber.invalid:9200",
        }
    )
    monkeypatch.setattr(transcriptions, "MEDIA_PATH", tmp_path)
    monkeypatch.setattr(capacity, "default_paths", lambda: ())
    checksum = "a" * 64
    directory = "bilibili/author/BV1AA1234abc-p2"
    source = tmp_path / directory / "video.mp4"
    source.parent.mkdir(parents=True)
    source.write_bytes(b"video")

    async def decode(_client, path, *, sha256, size, at_ms):
        assert (path, sha256, size, at_ms) == (f"{directory}/video.mp4", checksum, 5, 1250)
        return b"\xff\xd8frame\xff\xd9", 1300

    monkeypatch.setattr(TranscriberClient, "frame", decode)
    user = await support.make_user()
    write = {
        "X-API-Key": await support.make_api_key(
            user, scopes=(Scope.MEDIA_WRITE, Scope.TRANSCRIPTION_WRITE)
        )
    }
    read = {
        "X-API-Key": await support.make_api_key(
            user, scopes=(Scope.MEDIA_READ, Scope.TRANSCRIPTION_READ)
        )
    }
    url = "Share: https://www.bilibili.com/video/BV1AA1234abc?p=2"
    collection = "/api/v1/video-tasks"
    async with support.anonymous_client(api_app) as caller:
        submissions = await asyncio.gather(
            *(caller.post(collection, json={"url": url}, headers=write) for _ in range(2))
        )
        assert all(response.status_code in (200, 202) for response in submissions)
        submitted, duplicate = [response.json()["data"] for response in submissions]
        task_id = submitted["task_id"]
        assert duplicate["task_id"] == task_id
        assert submitted["download"]["state"] == "queued"
        assert submitted["part"] == 2
        material = f"{collection}/{task_id}"
        download_id = uuid.UUID(submitted["download"]["download_id"])
        async with session_scope() as session:
            row = await session.get(MediaDownload, download_id)
            assert row is not None and row.task_id is not None
            download_job = row.task_id
            row.state = "done"
            row.directory = directory
            row.files = [
                {
                    "name": "video.mp4",
                    "kind": "video",
                    "state": "done",
                    "sha256": checksum,
                    "bytes": 5,
                },
            ]

        assert (await caller.post(f"{material}/transcription", headers=read)).status_code == 403
        assert (await caller.get(f"{material}/transcript", headers=read)).status_code == 404
        frame_url = f"{material}/frame?at_ms=1250"
        before = await caller.get(frame_url, headers=read)
        assert before.status_code == 200
        assert before.headers["X-DTK-Part"] == "2"
        assert before.headers["X-DTK-Actual-Ms"] == "1300"
        assert before.headers["X-DTK-Source-SHA256"] == checksum

        starts = await asyncio.gather(
            *(caller.post(f"{material}/transcription", headers=write) for _ in range(2))
        )
        assert all(response.status_code == 202 for response in starts)
        assert all(response.json()["data"]["task_id"] == task_id for response in starts)
        async with session_scope() as session:
            job = (
                await session.execute(select(Task).where(Task.endpoint == "media.transcribe"))
            ).scalar_one()
            transcription_job = job.id
            transcription_id = uuid.UUID(job.params["transcription_id"])
            segments = [
                {"start_ms": 1000, "end_ms": 2000, "text": "First line."},
                {"start_ms": 2000, "end_ms": 3000, "text": "Second line."},
                {"start_ms": 3000, "end_ms": 4000, "text": "Outside the window."},
            ]
            await transcriptions.apply_result(
                session,
                transcription_id,
                {"text": "First line.\nSecond line.\nOutside the window.", "segments": segments},
            )

        async with session_scope() as session:
            await session.execute(
                delete(Task).where(Task.id.in_((download_job, transcription_job)))
            )
        status = (await caller.get(material, headers=read)).json()["data"]
        assert status["task_id"] == task_id
        assert status["transcription"]["state"] == "done"
        assert status["transcript_available"] and status["frame_available"]
        transcript = (await caller.get(f"{material}/transcript", headers=read)).json()["data"]
        assert transcript["task_id"] == task_id
        assert transcript["segments"] == segments
        assert transcript["text"] == "First line.\nSecond line.\nOutside the window."
        assert "page" not in transcript
        window = {"start_ms": 1500, "end_ms": 3000, "limit": 1, "format": "markdown"}
        page1 = await caller.get(f"{material}/transcript", params=window, headers=read)
        sliced = page1.json()["data"]
        assert sliced["segments"] == segments[:1]
        assert sliced["page"]["total"] == 2
        assert "00:00:01.000" in sliced["markdown"]
        page2 = await caller.get(
            f"/api/v1/transcriptions/{transcription_id}",
            params={**window, "offset": sliced["page"]["next_offset"]},
            headers=read,
        )
        last = page2.json()["data"]
        assert last["segments"] == segments[1:2]
        assert last["text"] == "Second line."
        assert last["page"]["next_offset"] is None
        invalid = await caller.get(
            f"{material}/transcript", params={"start_ms": 3000, "end_ms": 3000}, headers=read
        )
        assert invalid.status_code == 400
        after = await caller.get(frame_url, headers=read)
        assert after.status_code == 200
        assert after.content == before.content
        assert after.headers["X-DTK-Source-SHA256"] == before.headers["X-DTK-Source-SHA256"]
