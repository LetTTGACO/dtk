"""An archived video task keeps its original materials when its source is transcribed again."""

from __future__ import annotations

import asyncio
import hashlib
import json
import uuid

import pytest
from sqlalchemy import select

from dtk.core.db import session_scope
from dtk.core.types import Scope
from dtk.db.models import MediaDownload, Task, VideoTaskArchive, VideoTaskArchiveFrame
from dtk.services import transcriptions
from tests.integration import test_api_support as support

api_app = support.api_app
pytestmark = pytest.mark.integration


def archived_frame(task_id, frame_id, jpeg, requested_ms, actual_ms):
    return VideoTaskArchiveFrame(
        task_id=uuid.UUID(task_id),
        id=uuid.UUID(frame_id),
        position=0,
        requested_ms=requested_ms,
        actual_ms=actual_ms,
        sha256=hashlib.sha256(jpeg).hexdigest(),
        jpeg=jpeg,
    )


async def test_legacy_originals_survive_retranscription(api_app, tmp_path, monkeypatch):
    media_root = tmp_path / "media"
    media_root.mkdir()
    monkeypatch.setattr(transcriptions, "MEDIA_PATH", media_root)
    api_app.state.settings = api_app.state.settings.model_copy(
        update={"transcriber_url": "http://transcriber.invalid:9200"}
    )
    original_id, frame_id = uuid.uuid4().hex, uuid.uuid4().hex
    source, jpeg = b"original-video", b"\xff\xd8original-image\xff\xd9"
    relative_dir = f"demo-archive/{original_id}"
    directory = media_root / relative_dir
    directory.mkdir(parents=True)
    (directory / "source.mp4").write_bytes(source)
    source_sha256 = hashlib.sha256(source).hexdigest()
    transcript = json.dumps(
        {
            "text": "Original transcript.\n",
            "duration": 5.2,
            "timestamp_kind": "VAD_interval",
            "segments": [{"start": 1.2, "end": 4.5, "text": "Original transcript."}],
        }
    ).encode()
    async with session_scope() as session:
        download = MediaDownload(
            platform="bilibili",
            content_id="BV1AA1234abc",
            part=2,
            author_uid="1001",
            directory=relative_dir,
            state="done",
            pinned=True,
            bytes_total=len(source),
            file_count=1,
            files=[
                {
                    "kind": "video",
                    "name": "source.mp4",
                    "state": "done",
                    "sha256": source_sha256,
                    "bytes": len(source),
                    "content_type": "video/mp4",
                }
            ],
        )
        session.add(download)
        await session.flush()
        session.add(
            VideoTaskArchive(
                id=uuid.UUID(original_id),
                public_id=original_id,
                platform="bilibili",
                content_id="BV1AA1234abc",
                part=2,
                source_url="https://example.invalid/bilibili/video/BV1AA1234abc?p=2",
                transcript_json=transcript,
                transcript_data={
                    "text": "Original transcript.\n",
                    "duration_ms": 5200,
                    "timestamp_kind": "VAD_interval",
                    "segments": [
                        {"start_ms": 1200, "end_ms": 4500, "text": "Original transcript."}
                    ],
                },
                snapshot_sha256=hashlib.sha256(transcript + jpeg).hexdigest(),
                retained_source_sha256=source_sha256,
                download_id=download.id,
            )
        )
        await session.flush()
        session.add(archived_frame(original_id, frame_id, jpeg, 2000, 2017))

    user = await support.make_user()
    reader = {
        "X-API-Key": await support.make_api_key(
            user, scopes=(Scope.MEDIA_READ, Scope.TRANSCRIPTION_READ)
        )
    }
    writer = {
        "X-API-Key": await support.make_api_key(
            user, scopes=(Scope.TRANSCRIPTION_WRITE, Scope.MEDIA_READ)
        )
    }
    path = f"/api/v1/video-tasks/{original_id}"
    async with support.anonymous_client(api_app) as client:
        old_text = support.envelope(await client.get(path + "/transcript", headers=reader))["data"]
        assert old_text["task_id"] == original_id and old_text["text"] == "Original transcript.\n"
        assert old_text["original_sha256"] == hashlib.sha256(transcript).hexdigest()
        assert old_text["segments"][0]["start_ms"] == 1200
        for query in ("at_ms=2000", "at_ms=2017", "at_ms=2020", f"frame_id={frame_id}"):
            old_frame = await client.get(f"{path}/frame?{query}", headers=reader)
            assert old_frame.content == jpeg and old_frame.headers["X-DTK-Frame-Id"] == frame_id
        assert (await client.post(path + "/retranscription", headers=reader)).status_code == 403
        revisions = await asyncio.gather(
            *(client.post(path + "/retranscription", headers=writer) for _ in range(2))
        )
        assert all(response.status_code == 202 for response in revisions)
        new, joined = [support.envelope(response)["data"] for response in revisions]
        assert new["task_id"] == joined["task_id"] and new["task_id"] != original_id
        assert new["previous_task_id"] == original_id
        async with session_scope() as session:
            job = (
                await session.execute(select(Task).where(Task.endpoint == "media.transcribe"))
            ).scalar_one()
            transcription_id = uuid.UUID(job.params["transcription_id"])
            await transcriptions.apply_result(
                session,
                transcription_id,
                {
                    "text": "A new transcription.",
                    "segments": [
                        {"start_ms": 1000, "end_ms": 5000, "text": "A new transcription."}
                    ],
                },
            )
        fresh = await client.get(f"/api/v1/video-tasks/{new['task_id']}/transcript", headers=reader)
        assert support.envelope(fresh)["data"]["text"] == "A new transcription."
        assert (
            support.envelope(await client.get(path + "/transcript", headers=reader))["data"]
            == old_text
        )
        assert (
            await client.get(f"{path}/frame?frame_id={frame_id}", headers=reader)
        ).content == jpeg


@pytest.mark.parametrize(
    ("original_status", "segments", "expected_state", "compact_id"),
    [
        ("completed", ["one", "two"], "done", True),
        ("completed", None, "not_requested", True),
        ("failed", None, "failed", True),
        ("completed", ["one", "two"], "done", False),
    ],
)
async def test_archive_partial_history_and_v1_transcripts(
    api_app, original_status, segments, expected_state, compact_id
):
    identifier = uuid.uuid4()
    task_id = identifier.hex if compact_id else str(identifier)
    frame_id = uuid.uuid4().hex
    jpeg = b"\xff\xd8saved-frame\xff\xd9"
    original_transcript = None
    transcript_data = None
    if segments is not None:
        original_transcript = json.dumps(
            {
                "duration": 2,
                "segments": [
                    {"start": index, "end": index + 1, "text": body}
                    for index, body in enumerate(segments)
                ],
            }
        ).encode()
        transcript_data = {
            "text": "\n".join(segments),
            "duration_ms": 2000,
            "timestamp_kind": None,
            "segments": [
                {"start_ms": index * 1000, "end_ms": (index + 1) * 1000, "text": body}
                for index, body in enumerate(segments)
            ],
        }
        if not compact_id:
            original_transcript = json.dumps(transcript_data).encode()
    async with session_scope() as session:
        session.add(
            VideoTaskArchive(
                id=identifier,
                public_id=task_id,
                platform="bilibili",
                content_id="BV1AA1234abc",
                part=2,
                source_url="https://b23.tv/short",
                transcript_json=original_transcript,
                transcript_data=transcript_data,
                original_status=original_status,
                snapshot_sha256=hashlib.sha256((original_transcript or b"") + jpeg).hexdigest(),
            )
        )
        await session.flush()
        session.add(archived_frame(task_id, frame_id, jpeg, 1000, 1020))

    user = await support.make_user()
    reader = {
        "X-API-Key": await support.make_api_key(
            user, scopes=(Scope.MEDIA_READ, Scope.TRANSCRIPTION_READ)
        )
    }
    path = f"/api/v1/video-tasks/{task_id}"
    async with support.anonymous_client(api_app) as client:
        status = support.envelope(await client.get(path, headers=reader))["data"]
        assert status["task_id"] == task_id and status["part"] == 2
        assert status["content_id"] == "BV1AA1234abc"
        assert status["transcription"]["state"] == expected_state
        assert status["transcript_available"] is (segments is not None)
        assert status["frame_available"]
        response = await client.get(path + "/transcript", headers=reader)
        if segments is None:
            assert response.status_code == 404
        else:
            assert original_transcript is not None
            transcript = support.envelope(response)["data"]
            assert transcript["text"] == "\n".join(segments)
            assert transcript["original_sha256"] == hashlib.sha256(original_transcript).hexdigest()
        frame = await client.get(f"{path}/frame?frame_id={frame_id}", headers=reader)
        assert frame.content == jpeg and frame.headers["X-DTK-Actual-Ms"] == "1020"
