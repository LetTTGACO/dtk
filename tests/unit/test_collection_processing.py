import json
from datetime import UTC, datetime
from types import SimpleNamespace
from unittest.mock import AsyncMock
from uuid import uuid4

import pytest

from dtk.core.config import Config
from dtk.services import (
    collection_articles,
    collection_channels,
    collection_subscriptions,
    download_requests,
    downloads,
    transcription_requests,
    transcriptions,
    video_tasks,
)
from dtk.worker.ops import collection_processing, collection_scan
from tests.replay.support import load


@pytest.mark.asyncio
@pytest.mark.parametrize("text", ["", " \n", "\u6b63\u6587"])
async def test_successful_video_completes_and_notifies_with_or_without_text(monkeypatch, text):
    row = work("transcribing", transcription_id=uuid4())
    transcript = SimpleNamespace(state="done", text=text, finished_at=datetime.now(UTC))
    monkeypatch.setattr(transcriptions, "get", AsyncMock(return_value=transcript))

    event = await finish_and_notify(monkeypatch, row)

    assert row.transcription_status == ("with_text" if text.strip() else "no_text")
    assert event["content_kind"] == "video" and event["content_id"] == row.content_id
    assert event["task_id"] == str(row.video_task_id)


async def test_known_collection_video_keeps_its_task_and_bound_transcript(monkeypatch):
    row = work("pending")
    row.content_kind = "video"
    download_id = uuid4()
    download = SimpleNamespace(id=download_id, state="running")
    material = SimpleNamespace(id=uuid4(), transcription_id=uuid4())
    transcript = SimpleNamespace(state="done", text="Existing transcript", finished_at=None)
    start_new_transcript = AsyncMock()
    register = AsyncMock(return_value=material)
    monkeypatch.setattr(download_requests, "start", AsyncMock(return_value=download))
    # DownloadStart has its own field name; the media row is loaded separately.
    download.download_id = download_id
    monkeypatch.setattr(downloads, "get", AsyncMock(return_value=download))
    monkeypatch.setattr(video_tasks, "register_collection_material", register)
    monkeypatch.setattr(video_tasks, "get", AsyncMock(return_value=material))
    monkeypatch.setattr(transcriptions, "get", AsyncMock(return_value=transcript))
    monkeypatch.setattr(transcription_requests, "start", start_new_transcript)
    deps = SimpleNamespace(config=Config.defaults, downloader=True, transcriber=True)

    await collection_processing._advance(deps, None, row, subscription())
    assert row.state == "downloading" and row.video_task_id == material.id
    download.state, download.files_removed_at, download.files = "done", None, []
    await collection_processing._advance(deps, None, row, subscription())
    assert row.state == "transcribing" and row.transcription_id == material.transcription_id
    await collection_processing._advance(deps, None, row, subscription())
    assert row.state == "notifying" and row.video_task_id == material.id
    start_new_transcript.assert_not_called()
    register.assert_awaited_once()


@pytest.mark.asyncio
async def test_downloaded_album_completes_and_notifies_without_a_transcript(monkeypatch):
    row = work("downloading")
    download = SimpleNamespace(
        state="done",
        files_removed_at=None,
        finished_at=datetime.now(UTC),
        files=[{"kind": "image", "state": "done"}, {"kind": "cover", "state": "done"}],
    )
    monkeypatch.setattr(downloads, "get", AsyncMock(return_value=download))

    event = await finish_and_notify(monkeypatch, row)

    assert row.transcription_status == "skipped_image_album"
    assert row.transcription_id is None
    assert event["content_kind"] == "image_album" and event["content_id"] == row.content_id


@pytest.mark.asyncio
@pytest.mark.parametrize(("file_kind", "work_kind"), [("video", "video"), ("image", "image_album")])
async def test_download_completion_carries_work_kind_and_id(monkeypatch, file_kind, work_kind):
    row = work("downloading")
    row.mode = "download"
    download = SimpleNamespace(
        state="done",
        files_removed_at=None,
        finished_at=datetime.now(UTC),
        files=[
            {"kind": file_kind, "state": "done", "name": "work", "sha256": "a" * 64},
            {"kind": "cover", "state": "done"},
        ],
    )
    monkeypatch.setattr(downloads, "get", AsyncMock(return_value=download))

    event = await finish_and_notify(monkeypatch, row, event_name="collection.download.completed")

    assert event["content_kind"] == work_kind
    assert event["content_id"] == row.content_id
    assert "transcription_id" not in event
    assert event.get("task_id") == (str(row.video_task_id) if work_kind == "video" else None)


@pytest.mark.asyncio
async def test_failed_download_stays_failed(monkeypatch):
    row = work("downloading")
    download = SimpleNamespace(state="failed", error="download timed out")
    monkeypatch.setattr(downloads, "get", AsyncMock(return_value=download))

    await collection_processing._advance(SimpleNamespace(), None, row, subscription())

    assert (row.state, row.failed_stage, row.error) == (
        "failed",
        "downloading",
        "download timed out",
    )
    assert row.transcription_status is None


def article_payload(*, has_more):
    payload = load("douyin", "video_normal")
    entry = payload["aweme_detail"]
    entry.pop("video")
    entry["article_info"] = {
        "article_id": "123456",
        "article_title": "Article title",
        "has_more": has_more,
        "article_content": json.dumps({"markdown": "# Article\n\nOriginal body."}),
    }
    return payload


@pytest.mark.asyncio
async def test_collection_recognizes_article_without_video_and_keeps_raw_out_of_preview():
    entry = article_payload(has_more=True)["aweme_detail"]
    page = {"status_code": 0, "has_more": 0, "aweme_list": [entry]}

    async def fetch(session, platform, endpoint, params, *, parse, ctx):
        assert ctx.guest_only and ctx.include_raw
        return SimpleNamespace(payload=parse(page).model_dump(mode="json"))

    deps = SimpleNamespace(fetch=SimpleNamespace(fetch=fetch), config=Config.defaults)
    result = await collection_scan.preview(
        deps,
        SimpleNamespace(commit=AsyncMock()),
        {"platform": "douyin", "collection_id": "123", "_task_id": str(uuid4())},
    )

    [item] = result["items"]
    assert item["kind"] == "article" and item["title"] == "Article title"
    assert "raw" not in item


@pytest.mark.asyncio
@pytest.mark.parametrize("has_more", [False, True])
@pytest.mark.parametrize("mode", ["download", "transcribe"])
async def test_only_complete_articles_are_saved_and_notified(monkeypatch, has_more, mode):
    payload = article_payload(has_more=has_more)

    async def fetch(session, platform, endpoint, params, *, parse, ctx):
        assert ctx.guest_only and ctx.include_raw
        return SimpleNamespace(payload=parse(payload).model_dump(mode="json"))

    row = work(collection_subscriptions.SAVING_ARTICLE)
    row.mode = mode
    row.content_id = payload["aweme_detail"]["aweme_id"]
    row.download_id = None
    deps = SimpleNamespace(fetch=SimpleNamespace(fetch=fetch), config=Config.defaults, cipher=None)
    save = AsyncMock()
    monkeypatch.setattr(collection_articles, "save", save)
    monkeypatch.setattr(collection_channels, "get", AsyncMock(return_value=object()))
    deliver = AsyncMock(return_value=collection_channels.Delivery())
    monkeypatch.setattr(collection_channels, "deliver", deliver)

    await collection_processing._advance(deps, None, row, subscription())
    if has_more:
        assert row.state == collection_subscriptions.SAVING_ARTICLE
        assert row.attempts == 1 and row.ready_at is None
        save.assert_not_awaited()
        deliver.assert_not_awaited()
        return

    assert row.state == "notifying" and row.attempts == 0
    assert save.call_args.args[2]["markdown"] == "# Article\n\nOriginal body."
    await collection_processing._advance(deps, None, row, subscription())
    event = deliver.call_args.args[2]
    assert event["event"] == "collection.download.completed"
    assert event["content_kind"] == "article" and event["content_id"] == row.content_id
    assert "download_id" not in event and "transcription_id" not in event
    assert row.state == "done"


def work(state, *, transcription_id=None):
    return SimpleNamespace(
        state=state,
        mode="transcribe",
        id=uuid4(),
        subscription_id=uuid4(),
        download_id=uuid4(),
        transcription_id=transcription_id,
        transcription_status=None,
        content_id="test",
        title="test",
        web_url="https://example.test/test",
        channel_id=uuid4(),
        task_id=uuid4(),
        video_task_id=None,
        ready_at=None,
        attempts=0,
    )


def subscription():
    return SimpleNamespace(platform="douyin", collection_id="123")


async def finish_and_notify(monkeypatch, row, *, event_name="collection.transcript.completed"):
    deps = SimpleNamespace(cipher=None)
    target = subscription()
    monkeypatch.setattr(collection_channels, "get", AsyncMock(return_value=object()))
    deliver = AsyncMock(return_value=collection_channels.Delivery())
    monkeypatch.setattr(collection_channels, "deliver", deliver)
    if row.state == "transcribing":
        monkeypatch.setattr(downloads, "get", AsyncMock(return_value=object()))
    monkeypatch.setattr(
        video_tasks,
        "register_collection_material",
        AsyncMock(return_value=SimpleNamespace(id=uuid4())),
    )

    await collection_processing._advance(deps, None, row, target)
    assert row.state == "notifying"
    await collection_processing._advance(deps, None, row, target)

    body = deliver.call_args.args[2]
    assert row.state == "done" and row.error is None
    assert body["event"] == event_name
    assert body.get("transcription_status") == row.transcription_status
    assert body.get("transcription_id") == (
        str(row.transcription_id) if row.transcription_id else None
    )
    return body
