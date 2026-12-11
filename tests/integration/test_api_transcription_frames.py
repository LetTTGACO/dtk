"""The frame endpoint reads the download recorded by a completed transcription."""

from __future__ import annotations

import uuid

import pytest

from dtk.core.db import session_scope
from dtk.core.types import Scope
from dtk.db.models import MediaDownload, Transcription
from dtk.transcriber import TranscriberClient
from tests.integration import test_api_support as support
from tests.integration.test_api_transcriptions import transcription_key

api_app = support.api_app
pytestmark = pytest.mark.integration


async def test_bilibili_transcriptions_select_their_own_parts(
    api_app, db_engine, redis_client, monkeypatch
):
    api_app.state.settings = api_app.state.settings.model_copy(
        update={"transcriber_url": "http://transcriber.invalid:9200"}
    )
    content_id = "BV1AA1234abc"
    parts = []
    async with session_scope() as session:
        for part, suffix, checksum in ((None, "", "a" * 64), (2, "-p2", "b" * 64)):
            download_id, transcription_id = uuid.uuid4(), uuid.uuid4()
            directory = f"bilibili/author/{content_id}{suffix}"
            parts.append((download_id, transcription_id, directory, checksum, part or 1))
            session.add(
                MediaDownload(
                    id=download_id,
                    platform="bilibili",
                    content_id=content_id,
                    author_uid="author",
                    state="done",
                    part=part,
                    directory=directory,
                    files=[
                        {"name": "video.mp4", "kind": "video", "state": "done", "sha256": checksum}
                    ],
                )
            )
            await session.flush()
            session.add(
                Transcription(
                    id=transcription_id,
                    download_id=download_id,
                    platform="bilibili",
                    content_id=content_id,
                    state="done",
                    model="test-model",
                    source_name="video.mp4",
                    source_sha256=checksum,
                    source_bytes=100,
                )
            )

    async def decode(_self, path, *, sha256, size, at_ms):
        assert at_ms == 1250
        assert size == 100
        jpeg = {
            f"{directory}/video.mp4": (checksum, bytes([part]))
            for _, _, directory, checksum, part in parts
        }
        source_hash, tag = jpeg[path]
        assert sha256 == source_hash
        return b"\xff\xd8" + tag + b"\xff\xd9", 1300

    monkeypatch.setattr(TranscriberClient, "frame", decode, raising=False)
    key = await transcription_key(Scope.TRANSCRIPTION_READ, Scope.MEDIA_READ)
    other_user = await support.make_user(username="frame-wrong-scope")
    wrong_scope = await support.make_api_key(other_user, scopes=(Scope.MEDIA_READ,))
    transcript_only = await support.make_api_key(other_user, scopes=(Scope.TRANSCRIPTION_READ,))
    async with support.anonymous_client(api_app) as caller:
        for read_key in (wrong_scope, transcript_only):
            denied = await caller.get(
                f"/api/v1/transcriptions/{parts[0][1]}/frame?at_ms=1250",
                headers={"X-API-Key": read_key},
            )
            assert denied.status_code == 403
        for download_id, transcription_id, _, _, part in parts:
            response = await caller.get(
                f"/api/v1/transcriptions/{transcription_id}/frame?at_ms=1250",
                headers={"X-API-Key": key},
            )
            assert response.status_code == 200
            assert response.headers["Content-Type"] == "image/jpeg"
            assert response.headers["X-DTK-Actual-Ms"] == "1300"
            assert response.headers["X-DTK-Download-Id"] == str(download_id)
            assert response.headers["X-DTK-Part"] == str(part)
            assert response.content == b"\xff\xd8" + bytes([part]) + b"\xff\xd9"
