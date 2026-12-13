"""Native HTTP subscriptions with a real transaction boundary and a fake remote callback."""

import asyncio
import base64
import json
import uuid
from datetime import UTC, datetime, timedelta

import pytest
from sqlalchemy import func, select

from dtk.core.db import session_scope
from dtk.core.types import Scope
from dtk.db.models import (
    ApiKey,
    CollectionProcessing,
    CollectionSubscription,
    McpDelivery,
    McpSubscription,
)
from dtk.services import collection_subscriptions, mcp_callback
from dtk.worker import mcp_delivery
from tests.integration import test_api_support as support
from tests.integration import test_mcp_media

mcp_client = test_mcp_media.mcp_client
api_app = support.api_app
client = support.client
pytestmark = pytest.mark.integration
SECRET = "whsec_" + base64.b64encode(b"z" * 32).decode()
PATH = "/api/v1/admin/collection-subscriptions"


async def rpc(http, key, method, params=None):
    r = await http.post(
        "/mcp/",
        headers={"Authorization": "Bearer " + key, "Accept": "application/json"},
        json={"id": 1, "jsonrpc": "2.0", "method": method, "params": params or {}},
    )
    assert r.status_code == 200, r.text
    return r.json()


async def observe(folder_id, *ids):
    async with session_scope() as db:
        folder = await db.get(CollectionSubscription, folder_id, with_for_update=True)
        await collection_subscriptions.record(
            db,
            folder,
            uuid.uuid4(),
            [
                {
                    "title": f"Sample {n}",
                    "web_url": f"https://example.org/{n}",
                    "content_id": str(n),
                    "kind": "video",
                }
                for n in ids
            ],
        )


@pytest.fixture
async def fixture(monkeypatch, api_app):
    user = await support.make_user("tester")
    key = await support.make_api_key(user, scopes=(Scope.COLLECTION_SUBSCRIBE,))
    async with session_scope() as db:
        folder = await collection_subscriptions.add(db, "bilibili", "10", "Books", 600)
        fid = folder.id
    await observe(fid, 1)
    sent = []

    async def callback(url, sid, eid, data, secrets, *, read_challenge=False):
        assert secrets == [SECRET]
        if read_challenge:
            return 200, json.dumps({"challenge": data["challenge"]}).encode()
        sent.append((url, sid, eid, data))
        return (503 if url.endswith("/b") and sum(x[0] == url for x in sent) == 1 else 200), b""

    monkeypatch.setattr(mcp_callback, "send_signed", callback)
    payload = {
        "name": "collection.ready",
        "arguments": {"subscription_id": str(fid)},
        "delivery": {"mode": "webhook", "url": "https://example.org/a", "secret": SECRET},
    }
    return key, payload, fid, sent, user


async def test_discover_scope_and_encrypted_renewal(mcp_client, fixture):
    key, params, fid, _, user = fixture
    other = await support.make_api_key(user, scopes=(Scope.MEDIA_READ,))
    init = {
        "protocolVersion": "2025-06-18",
        "clientInfo": {"name": "local", "version": "1"},
        "capabilities": {},
    }
    for token, allowed in [(key, True), (other, False)]:
        info = await rpc(mcp_client, token, "initialize", init)
        assert ("events" in info["result"]["capabilities"]) == allowed
        response = await rpc(mcp_client, token, "events/list")
        assert ("result" in response) == allowed
    assert response["error"]["code"] == -32003
    found = await rpc(mcp_client, key, "tools/call", {"name": "list_collections", "arguments": {}})
    assert found["result"]["structuredContent"]["collections"] == [
        {"id": str(fid), "name": "Books", "enabled": True, "mode": "watch", "platform": "bilibili"}
    ]
    for name in ("list_collections", "get_article"):
        bad = await rpc(
            mcp_client,
            other if name == "list_collections" else key,
            "tools/call",
            {
                "name": name,
                "arguments": {} if name == "list_collections" else {"content_id": "123"},
            },
        )
        assert "FORBIDDEN" in str(bad)
    one, two = await asyncio.gather(
        *(rpc(mcp_client, key, "events/subscribe", params) for _ in range(2))
    )
    assert one["result"]["id"] == two["result"]["id"]
    async with session_scope() as db:
        sub = (await db.scalars(select(McpSubscription))).one()
        assert (
            SECRET.encode() not in sub.signing_secret_encrypted
            and b"example" not in sub.callback_url_encrypted
        )
    bad = await rpc(
        mcp_client, key, "events/subscribe", {**params, "arguments": {"collection_id": "10"}}
    )
    assert bad["error"]["code"] == -32602
    different = await support.make_api_key(user, scopes=(Scope.COLLECTION_SUBSCRIBE,))
    await rpc(mcp_client, different, "events/unsubscribe", params)
    await observe(fid, 1, 2)
    await rpc(mcp_client, key, "events/unsubscribe", params)
    again = await rpc(mcp_client, key, "events/subscribe", params)
    assert again["result"]["id"] != one["result"]["id"]
    async with session_scope() as db:
        assert (await db.scalars(select(McpDelivery))).one().state == "cancelled"


async def test_outbox_retry_is_per_receiver(mcp_client, fixture, api_app):
    key, params, fid, sent, _ = fixture
    await observe(fid, 1, 2)
    for target in ("a", "b"):
        params["delivery"]["url"] = "https://example.org/" + target
        assert "result" in await rpc(mcp_client, key, "events/subscribe", params)
    await observe(fid, 1, 2, 3)
    await observe(fid, 1, 2, 3)
    await asyncio.gather(
        mcp_delivery.tick(api_app.state.cipher), mcp_delivery.tick(api_app.state.cipher)
    )
    async with session_scope() as db:
        assert await db.scalar(select(func.count()).select_from(CollectionProcessing)) == 2
        works = (await db.scalars(select(CollectionProcessing))).all()
        assert all(w.state == "done" for w in works)
        deliveries = (await db.scalars(select(McpDelivery))).all()
        assert sorted(d.state for d in deliveries) == ["delivered", "retrying"]
        retry = next(d for d in deliveries if d.state == "retrying")
        retry.next_attempt_at = datetime.now(UTC) - timedelta(seconds=1)
    await mcp_delivery.tick(api_app.state.cipher)
    assert len(sent) == 3 and sent[-1][0].endswith("/b")
    assert len({s[2] for s in sent}) == 1
    assert all(s[3]["data"]["content_id"] == "3" for s in sent)
    assert sent[-1] == next(s for s in sent if s[0].endswith("/b"))


async def test_lease_and_revocation(mcp_client, fixture, api_app):
    key, params, fid, sent, _ = fixture
    await rpc(mcp_client, key, "events/subscribe", params)
    await observe(fid, 2)
    [(did, until)] = await mcp_delivery.claim()
    async with session_scope() as db:
        row = await db.get(McpDelivery, did)
        row.next_attempt_at = row.lease_until = datetime.now(UTC) - timedelta(seconds=1)
    [(new_id, new_until)] = await mcp_delivery.claim()
    assert new_id == did and new_until != until
    await mcp_delivery.send(api_app.state.cipher, did, until)
    async with session_scope() as db:
        keyrow = await db.scalar(select(ApiKey))
        keyrow.revoked_at = datetime.now(UTC)
    await mcp_delivery.send(api_app.state.cipher, did, new_until)
    await mcp_delivery.tick(api_app.state.cipher)
    assert not sent
    async with session_scope() as db:
        assert (await db.get(McpDelivery, did)).state == "cancelled"
        assert (await db.scalar(select(McpSubscription))).signing_secret_encrypted is None


async def test_console_and_manual_retry(client, fixture, mcp_client, api_app):
    key, params, fid, sent, _ = fixture
    await support.signed_in(client)
    await rpc(mcp_client, key, "events/subscribe", params)
    await observe(fid, 3)
    async with session_scope() as db:
        row = await db.scalar(select(McpDelivery))
        row.attempts = 7
        row.state = "failed"
        row.http_status = 503
        did = row.id
    listing = support.envelope(await client.get(PATH))["data"]["items"][0]
    assert listing["mcp_count"] == listing["mcp_failures"] == 1
    assert listing["last_delivery"]["state"] == "failed"
    log = support.envelope(await client.get(PATH + "/activity?search=Books&failed=true"))["data"][
        "items"
    ]
    assert log[0]["deliveries"][0]["retryable"]
    detail = support.envelope(await client.get(f"{PATH}/{fid}"))["data"]
    assert len(detail["receivers"]) == 1 and "example.org" not in str(detail["receivers"])
    retry_path = f"{PATH}/{fid}/deliveries/{did}/retry"
    assert (await client.post(retry_path)).status_code == 200
    assert (await client.post(retry_path)).status_code == 400
    await mcp_delivery.tick(api_app.state.cipher)
    assert len(sent) == 1
    assert not support.envelope(await client.get(PATH + "/activity?failed=true"))["data"]["items"]
    async with session_scope() as db:
        assert (await db.get(McpDelivery, did)).attempts == 8


async def test_one_folder_cutover_and_rollback(fixture, mcp_client, api_app, client):
    from dtk.core.errors import InvalidParam
    from dtk.services import collection_channels, mcp_events

    key, params, fid, sent, _ = fixture
    async with session_scope() as db:
        channel = await collection_channels.save(
            db, api_app.state.cipher, name="local", url="https://example.org/old"
        )
        original = await db.get(CollectionSubscription, fid)
        original.channel_id = channel.id
        other = await collection_subscriptions.add(
            db, "douyin", "30", "Other", 300, channel_id=channel.id
        )
        with pytest.raises(InvalidParam):
            await mcp_events.switch_route(db, fid, native=True)
    await rpc(mcp_client, key, "events/subscribe", params)
    async with session_scope() as db:
        await mcp_events.switch_route(db, fid, native=True)
        assert (await db.get(CollectionSubscription, other.id)).legacy_channel == channel.id
    await support.signed_in(client)
    patch = await client.patch(f"{PATH}/{fid}", json={"channel_id": None})
    assert patch.status_code == 400
    await observe(fid, 4)
    async with session_scope() as db:
        with pytest.raises(InvalidParam):
            await mcp_events.switch_route(db, fid, native=False)
    await mcp_delivery.tick(api_app.state.cipher)
    assert len(sent) == 1
    async with session_scope() as db:
        await mcp_events.switch_route(db, fid, native=False)
    await observe(fid, 4, 5)
    async with session_scope() as db:
        last = await db.scalar(
            select(CollectionProcessing).where(CollectionProcessing.content_id == "5")
        )
        assert last.channel_id == channel.id and last.state == "notifying"
        with pytest.raises(InvalidParam):
            await mcp_events.switch_route(db, fid, native=True)
        assert await db.scalar(select(func.count()).select_from(McpDelivery)) == 1


async def test_rollback_and_scope_removal(fixture, mcp_client, client, api_app):
    key, params, fid, sent, _ = fixture
    await support.signed_in(client)
    await rpc(mcp_client, key, "events/subscribe", params)
    async with session_scope() as db:
        folder = await db.get(CollectionSubscription, fid)
        await collection_subscriptions.record(
            db, folder, uuid.uuid4(), [{"title": "Draft", "content_id": "9", "web_url": ""}]
        )
        assert await db.scalar(select(func.count()).select_from(McpDelivery)) == 1
        await db.rollback()
    async with session_scope() as db:
        assert not await db.scalar(select(CollectionProcessing))
        assert not await db.scalar(select(McpDelivery))
        kid = await db.scalar(select(ApiKey.id))
    await observe(fid, 9)
    result = await client.patch(f"/api/v1/admin/api-keys/{kid}", json={"scopes": ["media:read"]})
    assert result.status_code == 200
    await mcp_delivery.tick(api_app.state.cipher)
    assert not sent
    async with session_scope() as db:
        sub = await db.scalar(select(McpSubscription))
        assert sub.callback_url_encrypted is None and sub.cancelled_at
        assert (await db.scalar(select(McpDelivery))).state == "cancelled"


async def test_event_materials_on_the_same_connection(
    mcp_client, fixture, api_app, tmp_path, monkeypatch
):
    """Exercise actual processing, signed delivery targets, and readback through one scoped key."""
    from types import SimpleNamespace

    from dtk.core.config import Config
    from dtk.transcriber import TranscriberClient
    from dtk.worker.ops import collection_processing
    from tests.unit.test_collection_processing import article_payload

    _, params, fid, sent, user = fixture
    key = await support.make_api_key(
        user,
        scopes=(
            Scope.COLLECTION_SUBSCRIBE,
            Scope.ARCHIVE_READ,
            Scope.MEDIA_READ,
            Scope.TRANSCRIPTION_READ,
        ),
    )
    writer = await support.make_api_key(user, scopes=(Scope.MEDIA_WRITE, Scope.TRANSCRIPTION_WRITE))
    async with session_scope() as db:
        folder = await db.get(CollectionSubscription, fid)
        folder.mode = "transcribe"
        article = await collection_subscriptions.add(db, "douyin", "55", "Reading", 600)
        article.mode = "transcribe"
        await collection_subscriptions.record(db, article, uuid.uuid4(), [])
    for folder_id in [fid, article.id]:
        params["arguments"]["subscription_id"] = str(folder_id)
        assert "result" in await rpc(mcp_client, key, "events/subscribe", params)

    source = await test_mcp_media.call(
        mcp_client, writer, "download_media", platform="bilibili", content_id=test_mcp_media.BVID
    )
    video_id = source["task_id"]
    await test_mcp_media.finish_download(video_id, tmp_path)
    await test_mcp_media.call(mcp_client, writer, "transcribe_video", task_id=video_id)
    tid = await test_mcp_media.finish_transcription(video_id, "A saved transcript.")
    raw = article_payload(has_more=False)
    content_id = raw["aweme_detail"]["aweme_id"]

    async def fetch(session, platform, endpoint, params, *, parse, ctx):
        return SimpleNamespace(payload=parse(raw).model_dump(mode="json"))

    deps = SimpleNamespace(config=Config.defaults, fetch=SimpleNamespace(fetch=fetch))
    for folder_id, kind, item in [
        (fid, "video", test_mcp_media.BVID),
        (article.id, "article", content_id),
    ]:
        async with session_scope() as db:
            folder = await db.get(CollectionSubscription, folder_id)
            await collection_subscriptions.record(
                db,
                folder,
                uuid.uuid4(),
                [
                    {
                        "title": "Test",
                        "web_url": "https://example.org",
                        "kind": kind,
                        "content_id": item,
                    }
                ],
            )
            work = await db.scalar(
                select(CollectionProcessing).where(
                    CollectionProcessing.subscription_id == folder_id
                )
            )
            work.task_id = uuid.uuid4()
            if kind == "video":
                work.state = "transcribing"
                work.video_task_id = uuid.UUID(video_id)
                work.transcription_id = uuid.UUID(tid)
            result = await collection_processing.run(
                deps, db, {"event_id": str(work.id), "_task_id": str(work.task_id)}
            )
            assert result["state"] == "done"
    await mcp_delivery.tick(api_app.state.cipher)
    assert len(sent) == 2
    payloads = {r[3]["data"]["content_kind"]: r[3]["data"] for r in sent}
    task_id = payloads["video"]["task_id"]
    assert task_id == video_id
    assert (await test_mcp_media.call(mcp_client, key, "get_transcript", task_id=task_id))[
        "text"
    ] == "A saved transcript."

    async def frames(client, path, *, sha256, size, at_ms):
        return [
            {
                "requested_ms": 1000,
                "actual_ms": 1000,
                "jpeg_base64": base64.b64encode(test_mcp_media.JPEG).decode(),
            }
        ]

    monkeypatch.setattr(TranscriberClient, "frames", frames)
    images = await test_mcp_media.invoke(
        mcp_client, key, "get_frames", task_id=task_id, at_ms=[1000]
    )
    assert base64.b64decode(images["content"][1]["data"]) == test_mcp_media.JPEG
    assert "task_id" not in payloads["article"]
    saved = await test_mcp_media.call(
        mcp_client, key, "get_article", content_id=payloads["article"]["content_id"]
    )
    assert saved["markdown"] == "# Article\n\nOriginal body."


async def test_expiry_does_not_replay_or_revive_old_delivery(fixture, mcp_client, api_app):
    key, params, fid, sent, _ = fixture
    first = await rpc(mcp_client, key, "events/subscribe", params)
    await observe(fid, 6)
    async with session_scope() as db:
        sub = await db.scalar(select(McpSubscription))
        sub.expires_at = datetime.now(UTC) - timedelta(seconds=1)
    await observe(fid, 6, 7)
    second = await rpc(mcp_client, key, "events/subscribe", params)
    assert first["result"]["id"] != second["result"]["id"]
    await observe(fid, 6, 7, 8)
    await mcp_delivery.tick(api_app.state.cipher)
    assert [row[3]["data"]["content_id"] for row in sent] == ["8"]
    async with session_scope() as db:
        assert sorted(await db.scalars(select(McpDelivery.state))) == ["cancelled", "delivered"]


async def test_modern_discovery_and_bad_challenge(fixture, mcp_client, monkeypatch):
    key, params, _, _, _ = fixture
    version = "2026-07-28"
    response = await mcp_client.post(
        "/mcp/",
        headers={
            "Authorization": "Bearer " + key,
            "Accept": "application/json",
            "Mcp-Protocol-Version": version,
            "Mcp-Method": "server/discover",
        },
        json={
            "id": 1,
            "jsonrpc": "2.0",
            "method": "server/discover",
            "params": {
                "_meta": {
                    "io.modelcontextprotocol/protocolVersion": version,
                    "io.modelcontextprotocol/clientCapabilities": {},
                }
            },
        },
    )
    assert response.json()["result"]["capabilities"]["events"] == {}

    async def invalid(*args, **kwargs):
        return 200, b'{"challenge":"wrong"}'

    monkeypatch.setattr(mcp_callback, "send_signed", invalid)
    response = await rpc(mcp_client, key, "events/subscribe", params)
    assert response["error"]["code"] == -32015
    assert SECRET not in str(response)
    async with session_scope() as db:
        assert not await db.scalar(select(McpSubscription))


async def test_private_and_future_folders_share_names_not_credentials(fixture, mcp_client, client):
    from tests.integration.test_api_collection_subscriptions import make_identity

    key, params, fid, _, _ = fixture
    identity = await make_identity("bilibili", note="sensitive account")
    async with session_scope() as db:
        private = await collection_subscriptions.add(
            db, "bilibili", "22", "Books", 600, identity_id=uuid.UUID(identity)
        )
    result = await rpc(mcp_client, key, "tools/call", {"name": "list_collections", "arguments": {}})
    rows = result["result"]["structuredContent"]["collections"]
    assert {row["id"] for row in rows} == {str(fid), str(private.id)}
    assert all(
        set(row) == {"id", "name", "platform", "mode", "enabled"} and row["name"] == "Books"
        for row in rows
    )
    assert identity not in str(result) and "sensitive account" not in str(result)
    params["arguments"]["subscription_id"] = str(private.id)
    assert "result" in await rpc(mcp_client, key, "events/subscribe", params)
    denied = await client.patch(
        f"{PATH}/{private.id}", headers={"Authorization": "Bearer " + key}, json={"enabled": False}
    )
    assert denied.status_code == 403


async def test_timeout_does_not_affect_other_key_or_revive_after_unsubscribe(
    fixture, mcp_client, api_app, monkeypatch
):
    key, params, fid, sent, user = fixture
    second_key = await support.make_api_key(user, scopes=(Scope.COLLECTION_SUBSCRIBE,))
    first = (await rpc(mcp_client, key, "events/subscribe", params))["result"]["id"]
    second = (await rpc(mcp_client, second_key, "events/subscribe", params))["result"]["id"]
    assert first != second
    original = mcp_callback.send_signed

    async def timeout(url, sid, *args, **kwargs):
        if sid == first:
            raise mcp_callback.CallbackError("timeout", retryable=True)
        return await original(url, sid, *args, **kwargs)

    monkeypatch.setattr(mcp_callback, "send_signed", timeout)
    await observe(fid, 1, 2)
    await mcp_delivery.tick(api_app.state.cipher)
    async with session_scope() as db:
        retry = await db.scalar(
            select(McpDelivery).where(McpDelivery.subscription_id == uuid.UUID(first))
        )
        assert retry.state == "retrying" and retry.last_error == "timeout"
    await rpc(mcp_client, key, "events/unsubscribe", params)
    await observe(fid, 1, 2, 3)
    await mcp_delivery.tick(api_app.state.cipher)
    assert [msg[1] for msg in sent] == [second, second]
    async with session_scope() as db:
        assert (await db.get(McpDelivery, retry.id)).state == "cancelled"
