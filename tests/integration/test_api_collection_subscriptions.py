"""Collection subscriptions exercise the real API, worker queue and database."""

from __future__ import annotations

import uuid
from datetime import UTC, datetime, timedelta
from types import SimpleNamespace

import pytest

from dtk.core.config import Config
from dtk.core.db import session_scope
from dtk.core.errors import NotFound
from dtk.core.types import UserRole
from dtk.db.models import CollectionChannel, CollectionProcessing, Identity
from dtk.services import collection_channels, collection_processing, collection_subscriptions, tasks
from dtk.worker.main import DatabaseTaskStore, TaskWorker
from dtk.worker.ops import OperationRunner, identity_session
from dtk.worker.watcher import Watcher
from tests.integration import test_api_support as support
from tests.integration.test_api_support import envelope, signed_in

api_app = support.api_app
client = support.client

pytestmark = pytest.mark.integration
PATH = "/api/v1/admin/collection-subscriptions"


class Pages:
    """Only the upstream fetch is replaced. The worker resolves the real endpoints."""

    def __init__(self, identity: str | None = None) -> None:
        self.identity = identity
        self.items = [[1, 2], [2, 3]]
        self.fail_second = False
        self.requests = []

    async def fetch(self, session, platform, endpoint, params, *, parse, ctx):
        assert ctx.guest_only == (self.identity is None)
        assert ctx.identity_id == self.identity
        assert ctx.task_id
        if endpoint == f"{platform.value}.author_collections":
            assert self.identity
            assert params.get("mid") == ("12345" if platform.value == "bilibili" else None)
            return SimpleNamespace(
                payload={
                    "items": [{"collection_id": "123", "name": "Private", "is_public": False}],
                    "has_more": False,
                    "cursor": None,
                }
            )
        assert endpoint == f"{platform.value}.collection_posts"
        self.requests.append(params)
        second = len(self.requests) % 2 == 0
        if second and self.fail_second:
            raise NotFound("second page unavailable")
        return SimpleNamespace(
            payload={
                "items": [
                    {
                        "content_id": str(item),
                        "title": f"Video {item}",
                        "web_url": "https://example.test/" + str(item),
                    }
                    for item in self.items[int(second)]
                ],
                "has_more": not second,
                "cursor": None if second else "2",
            }
        )


def make_worker(pages, **kwargs):
    deps = SimpleNamespace(fetch=pages, config=Config.defaults, **kwargs)
    return TaskWorker(
        fetch=pages,
        store=DatabaseTaskStore(),
        config=Config.defaults,
        operations=OperationRunner(deps, session_scope),
    )


async def run_next(worker):
    task_id = await tasks.claim(timeout=1)
    assert task_id
    await worker._gate.acquire()
    await worker._run_one(task_id)
    return str(task_id)


async def make_identity(platform: str, *, logged_in: bool = True, note: str | None = None) -> str:
    identity = uuid.uuid4()
    async with session_scope() as session:
        session.add(
            Identity(
                id=identity,
                platform=platform,
                source="imported" if logged_in else "minted",
                authenticated=logged_in,
                state="active",
                cookies_encrypted=b"test ciphertext",
                fingerprint={},
                note=note,
            )
        )
    return str(identity)


@pytest.mark.parametrize("platform", ["douyin", "bilibili"])
async def test_private_folder_lookup_preview_and_scheduled_scan_use_the_pin(
    client, api_app, platform, monkeypatch
):
    await signed_in(client, role=UserRole.OPERATOR)
    identity = await make_identity(platform, note="Collection test account")
    pages = Pages(identity)
    worker = make_worker(pages)
    live = True

    async def check_session(deps, session, params):
        assert params == {"identity_id": pages.identity, "verify_account": True}
        return {
            "data": {
                "logged_in": live,
                "account_id": "12345" if live else None,
                "reason": "live" if live else "expired",
            }
        }

    monkeypatch.setattr(identity_session, "run", check_session)
    lookup = {"platform": platform, "identity": identity}
    response = await client.post(PATH + "/folders", json=lookup)
    assert response.status_code == 202
    folders_id = await run_next(worker)
    folders = envelope(await client.get(f"/api/v1/tasks/{folders_id}"))["data"]
    assert folders["data"]["items"] == [
        {"collection_id": "123", "name": "Private", "is_public": False}
    ]

    target = {**lookup, "collection_id": "123"}
    assert (await client.post(PATH + "/preview", json=target)).status_code == 202
    preview_id = await run_next(worker)
    preview = envelope(await client.get(f"/api/v1/tasks/{preview_id}"))["data"]
    assert [item["content_id"] for item in preview["data"]["items"]] == ["1", "2", "3"]

    response = await client.post(PATH, json=target)
    assert response.status_code == 201
    saved = envelope(response)["data"]
    assert saved["identity"] == identity
    path = f"{PATH}/{saved['id']}"
    assert envelope(await client.get(PATH))["data"]["items"][0]["identity_note"] == (
        "Collection test account"
    )
    monkeypatch.setenv("DTK_SECRET_KEY", support.TEST_SECRET_KEY)
    config = Config({**Config.defaults().as_dict(), "archive.recheck_after_days": 0})
    await Watcher(config=config).tick_collections()
    await run_next(worker)
    first = envelope(await client.get(path))["data"]
    assert first["baseline_at"] and first["item_count"] == 3 and first["new_count"] == 0
    assert first["identity_note"] == "Collection test account"

    live = False
    await client.post(path + "/scan")
    await run_next(worker)
    failed = envelope(await client.get(path))["data"]
    assert failed["scan_error"]["code"] == "IDENTITY_LOGIN_REQUIRED"
    assert failed["items"] == first["items"]
    assert len(pages.requests) == 4
    assert (await client.patch(path, json={"identity": None})).status_code == 400

    pages.identity = await make_identity(platform)
    live = True
    assert (await client.patch(path, json={"identity": pages.identity})).status_code == 200
    await Watcher(config=config).tick_collections()
    await run_next(worker)
    updated = envelope(await client.get(path))["data"]
    assert updated["identity"] == pages.identity and updated["baseline_at"] == first["baseline_at"]
    assert updated["identity_note"] is None
    assert updated["scan_state"] == "done" and updated["new_count"] == 0

    async with support.anonymous_client(api_app) as viewer:
        await signed_in(viewer, username="viewer", role=UserRole.VIEWER)
        assert envelope(await viewer.get(PATH))["data"]["items"] == []
        assert (await viewer.get(path)).status_code == 404
        assert (await viewer.get(f"/api/v1/tasks/{folders_id}")).status_code == 403
        assert (await viewer.get(f"/api/v1/tasks/{preview_id}")).status_code == 403


async def test_collection_subscription_rejects_guest_and_cross_platform_pins(client):
    await signed_in(client)
    guest = await make_identity("douyin", logged_in=False)
    wrong_platform = await make_identity("bilibili")
    for identity in (guest, wrong_platform):
        response = await client.post(
            PATH, json={"platform": "douyin", "collection_id": "123", "identity": identity}
        )
        assert response.status_code == 400
        assert envelope(response)["error"]["details"]["field"] == "identity"


@pytest.mark.parametrize("signed_in_scan", [False, True])
async def test_collection_subscription_can_set_a_five_minute_interval(client, signed_in_scan):
    await signed_in(client)
    listing = envelope(await client.get(PATH))["data"]
    assert listing["min_interval_seconds"] == 300
    assert listing["default_interval_seconds"] == 600

    target = {"platform": "bilibili", "collection_id": "123"}
    if signed_in_scan:
        target["identity"] = await make_identity("bilibili")
    rejected = await client.post(PATH, json={**target, "interval_seconds": 299})
    assert rejected.status_code == 400
    assert envelope(rejected)["error"]["details"]["minimum_seconds"] == 300
    created = await client.post(PATH, json={**target, "interval_seconds": 300})
    assert created.status_code == 201
    subscription = envelope(created)["data"]
    assert subscription["interval_seconds"] == 300

    path = f"{PATH}/{subscription['id']}"
    assert (await client.patch(path, json={"interval_seconds": 299})).status_code == 400
    updated = await client.patch(path, json={"interval_seconds": 600})
    assert updated.status_code == 200
    assert envelope(updated)["data"]["interval_seconds"] == 600


async def test_new_collection_subscription_form_defaults(client, api_app):
    await signed_in(client)
    listing = envelope(await client.get(PATH))["data"]
    assert listing["default_mode"] == "watch"
    api_app.state.settings = api_app.state.settings.model_copy(
        update={
            "downloader_url": "http://downloader.test",
            "transcriber_url": "http://transcriber.test",
        }
    )
    listing = envelope(await client.get(PATH))["data"]
    assert listing["default_mode"] == "transcribe"
    assert listing["default_interval_seconds"] == 600
    created = await client.post(
        PATH,
        json={"platform": "bilibili", "collection_id": "123", "mode": listing["default_mode"]},
    )
    assert created.status_code == 201
    subscription = envelope(created)["data"]
    assert subscription["mode"] == "transcribe"
    assert subscription["interval_seconds"] == 600


async def test_collection_defaults_only_apply_to_new_subscriptions(client, api_app):
    await signed_in(client)
    original = api_app.state.config.as_dict()
    target = {"platform": "douyin", "collection_id": "100"}
    saved = envelope(await client.post(PATH, json={**target, "interval_seconds": 3600}))["data"]

    api_app.state.config = Config(
        {**original, "watchlist.collection_default_interval_seconds": 1200}
    )
    listing = envelope(await client.get(PATH))["data"]
    assert listing["default_interval_seconds"] == 1200
    assert listing["items"][0]["interval_seconds"] == 3600
    created = await client.post(PATH, json={**target, "collection_id": "101"})
    assert envelope(created)["data"]["interval_seconds"] == 1200

    api_app.state.config = Config({**original, "watchlist.collection_min_interval_seconds": 900})
    assert envelope(await client.get(PATH))["data"]["default_interval_seconds"] == 900
    unchanged = await client.patch(f"{PATH}/{saved['id']}", json={"enabled": False})
    assert envelope(unchanged)["data"]["interval_seconds"] == 3600


@pytest.mark.parametrize("offset", [-2_000, 237, 2_000])
async def test_collection_scan_schedule_preserves_the_random_offset(client, monkeypatch, offset):
    await signed_in(client)
    monkeypatch.setenv("DTK_SECRET_KEY", support.TEST_SECRET_KEY)
    now = datetime.now(UTC)

    class Clock(datetime):
        @classmethod
        def now(cls, tz=None):
            return now

    def sample(lower, upper):
        assert (lower, upper) == (-2_000, 2_000)
        return offset

    monkeypatch.setattr(collection_subscriptions, "datetime", Clock)
    monkeypatch.setattr(collection_subscriptions, "randint", sample)
    identity = await make_identity("bilibili")
    watcher = Watcher(config=Config.defaults())
    async with session_scope() as session:
        guest = await collection_subscriptions.add(session, "bilibili", "101", None, 900)
        pinned = await collection_subscriptions.add(
            session, "bilibili", "102", None, 900, identity_id=uuid.UUID(identity)
        )
    paths = [f"{PATH}/{row.id}" for row in (guest, pinned)]
    await watcher.tick_collections()
    expected = now + timedelta(seconds=900, milliseconds=offset * 10)
    for path in paths:
        scheduled = envelope(await client.get(path))["data"]
        assert scheduled["scan_state"] == "queued"
        assert datetime.fromisoformat(scheduled["next_run_at"]) == expected

    expected = now + timedelta(hours=1, milliseconds=offset * 10)
    for path in paths:
        saved = envelope(await client.patch(path, json={"interval_seconds": 3600}))["data"]
        assert datetime.fromisoformat(saved["next_run_at"]) == expected


@pytest.mark.parametrize("platform", ["douyin", "bilibili"])
async def test_preview_baseline_incremental_scan_and_worker_restart(client, platform, monkeypatch):
    await signed_in(client)
    pages = Pages()
    worker = make_worker(pages)
    target = {"platform": platform, "collection_id": "401"}
    preview = await client.post(PATH + "/preview", json=target)
    assert preview.status_code == 202, preview.text
    preview_id = await run_next(worker)
    preview_result = envelope(await client.get(f"/api/v1/tasks/{preview_id}"))["data"]
    assert [item["content_id"] for item in preview_result["data"]["items"]] == ["1", "2", "3"]

    response = await client.post(PATH, json=target)
    assert response.status_code == 201, response.text
    path = f"{PATH}/{envelope(response)['data']['id']}"
    listed = envelope(await client.get(PATH))["data"]["items"][0]
    assert listed["identity"] is None and listed["identity_note"] is None
    assert (await client.post(PATH, json=target)).status_code == 400

    monkeypatch.setenv("DTK_SECRET_KEY", support.TEST_SECRET_KEY)
    config = Config({**Config.defaults().as_dict(), "archive.recheck_after_days": 0})
    await Watcher(config=config).tick_collections()
    active = await client.post(path + "/scan")
    assert envelope(active)["data"]["task_id"] == await run_next(worker)
    first = envelope(await client.get(path))["data"]
    assert first["baseline_at"] and first["item_count"] == 3 and first["new_count"] == 0
    assert len(pages.requests) == 4

    pages.items = [[4, 1], [2, 3]]
    worker = make_worker(pages)
    response = await client.post(path + "/scan")
    assert response.status_code == 202
    await run_next(worker)
    second = envelope(await client.get(path))["data"]
    assert second["baseline_at"] == first["baseline_at"]
    assert [item["content_id"] for item in second["items"]] == ["4", "1", "2", "3"]
    assert second["new_count"] == 1
    assert [item["content_id"] for item in second["items"] if item["is_new"]] == ["4"]

    for expected in ([[5, 1], [2, 3]], [[4, 1], [2, 3]]):
        pages.items = expected
        await client.post(path + "/scan")
        await run_next(worker)
        data = envelope(await client.get(path))["data"]
        assert data["new_count"] == int(expected[0][0] == 5)


async def test_failed_page_never_commits_a_partial_scan(client):
    await signed_in(client)
    pages = Pages()
    worker = make_worker(pages)
    response = await client.post(PATH, json={"platform": "douyin", "collection_id": "123"})
    path = f"{PATH}/{envelope(response)['data']['id']}"
    pages.fail_second = True
    await client.post(path + "/scan")
    await run_next(worker)
    failed = envelope(await client.get(path))["data"]
    assert not failed["baseline_at"] and not failed["items"]
    assert failed["scan_state"] == "failed" and failed["scan_error"]["code"] == "NOT_FOUND"

    pages.fail_second = False
    await client.post(path + "/scan")
    await run_next(worker)
    first = envelope(await client.get(path))["data"]
    assert first["baseline_at"] and first["item_count"] == 3 and first["new_count"] == 0

    pages.items = [[4, 1], [2, 3]]
    pages.fail_second = True
    await client.post(path + "/scan")
    await run_next(worker)
    failed = envelope(await client.get(path))["data"]
    assert failed["items"] == first["items"]
    assert failed["last_scan_at"] == first["last_scan_at"]

    pages.fail_second = False
    await client.post(path + "/scan")
    await run_next(worker)
    assert envelope(await client.get(path))["data"]["new_count"] == 1


async def test_collection_channels_are_admin_configured_and_masked(client, api_app):
    await signed_in(client, username="operator", role=UserRole.OPERATOR)
    private = {"name": "Test relay", "url": "http://10.0.0.42:8080/hooks?key=example"}
    assert (await client.post(PATH + "/channels", json=private)).status_code == 403
    await signed_in(client)
    wrong = await client.post(
        PATH + "/channels", json={**private, "url": "http://user:password@localhost"}
    )
    assert wrong.status_code == 400
    response = await client.post(PATH + "/channels", json=private)
    assert response.status_code == 201
    channel = envelope(response)["data"]
    assert channel["origin"] == "http://10.0.0.42:8080"
    assert "/hooks" not in response.text and "example" not in response.text
    async with session_scope() as session:
        row = await session.get(CollectionChannel, uuid.UUID(channel["id"]))
        assert row and b"example" not in row.url_encrypted
        assert api_app.state.cipher.decrypt(row.url_encrypted, aad=channel["id"]) == private["url"]
    response = await client.patch(PATH + "/channels/" + channel["id"], json={"name": "Agent"})
    assert response.status_code == 200
    rejected = await client.patch(
        PATH + "/channels/" + channel["id"], json={"name": "Broken", "url": "file:///tmp/hook"}
    )
    assert rejected.status_code == 400
    listing = envelope(await client.get(PATH))["data"]["channels"]
    assert listing == [{**channel, "name": "Agent"}]


async def test_collection_completion_retries_the_same_durable_event(client, api_app, monkeypatch):
    await signed_in(client)
    bodies = []
    outcomes = iter(
        [
            collection_channels.Delivery("HTTP 503", retryable=True),
            collection_channels.Delivery("HTTP 400"),
            collection_channels.Delivery(),
        ]
    )

    async def receiver(cipher, channel, payload):
        bodies.append(payload)
        return next(outcomes)

    monkeypatch.setattr(collection_channels, "deliver", receiver)
    channel = envelope(
        await client.post(
            PATH + "/channels",
            json={
                "name": "Dot",
                "url": "http://127.0.0.1:8080/receive",
            },
        )
    )["data"]
    sub = envelope(
        await client.post(
            PATH,
            json={
                "platform": "douyin",
                "collection_id": "123",
                "channel_id": channel["id"],
            },
        )
    )["data"]
    path = f"{PATH}/{sub['id']}"
    pages = Pages()
    worker = make_worker(pages, cipher=api_app.state.cipher)
    await client.post(path + "/scan")
    await run_next(worker)
    assert not envelope(await client.get(path))["data"]["processing"]

    pages.items = [[4, 1], [2, 3]]
    await client.post(path + "/scan")
    await run_next(worker)
    event = envelope(await client.get(path))["data"]["processing"][0]
    assert event["state"] == "notifying" and event["content_id"] == "4"
    await collection_processing.tick(Config.defaults())
    await run_next(worker)
    event = envelope(await client.get(path))["data"]["processing"][0]
    assert event["state"] == "notifying" and event["attempts"] == 1
    await collection_processing.tick(Config.defaults())
    assert await tasks.claim(timeout=1) is None

    worker = make_worker(pages, cipher=api_app.state.cipher)
    async with session_scope() as session:
        row = await session.get(CollectionProcessing, uuid.UUID(event["event_id"]))
        assert row
        row.next_run_at = datetime.now(UTC) - timedelta(seconds=1)
    await collection_processing.tick(Config.defaults())
    await run_next(worker)
    event = envelope(await client.get(path))["data"]["processing"][0]
    assert event["state"] == "failed" and event["failed_stage"] == "notifying"
    assert envelope(await client.get(PATH))["data"]["items"][0]["delivery_failures"] == 1
    response = await client.post(f"{path}/processing/{event['event_id']}/retry")
    assert response.status_code == 200
    await collection_processing.tick(Config.defaults())
    await run_next(worker)
    event = envelope(await client.get(path))["data"]["processing"][0]
    assert event["state"] == "done" and event["error"] is None
    assert envelope(await client.get(PATH))["data"]["items"][0]["delivery_failures"] == 0
    assert len(bodies) == 3 and all(body == bodies[0] for body in bodies)
    assert bodies[0]["event_id"] == event["event_id"]
    assert bodies[0]["event"] == "collection.item.discovered"
