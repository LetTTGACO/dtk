"""Short and full links to one Bilibili part find the same durable video task."""

from __future__ import annotations

import pytest

from dtk.core.types import Scope
from dtk.db.models import Task
from dtk.ops import capacity
from dtk.services import tasks
from tests.integration import test_api_support as support

api_app = support.api_app
pytestmark = pytest.mark.integration


async def test_short_link_keeps_the_part_when_the_redirect_drops_it(
    api_app, db_engine, redis_client, monkeypatch
):
    api_app.state.settings = api_app.state.settings.model_copy(
        update={"downloader_url": "http://downloader.invalid:9100"}
    )
    monkeypatch.setattr(capacity, "default_paths", lambda: ())
    url = "https://www.bilibili.com/video/BV1fy4y1n7m9"

    parse_ids = []

    async def finish_parse(session, identifier, _seconds):
        parse_ids.append(identifier)
        job = await session.get(Task, identifier)
        assert job is not None
        assert job.endpoint == "parse"
        assert job.params == {"url": "https://b23.tv/abc123", "video_target_only": True}
        if len(parse_ids) == 1:
            return None
        job.state = "done"
        job.result = {"url": url}
        await session.commit()
        return await tasks.get(session, identifier)

    monkeypatch.setattr(tasks, "wait_for", finish_parse)
    user = await support.make_user()
    headers = {"X-API-Key": await support.make_api_key(user, scopes=(Scope.MEDIA_WRITE,))}
    async with support.anonymous_client(api_app) as caller:
        pending = await caller.post(
            "/api/v1/video-tasks", json={"url": "Share: https://b23.tv/abc123?p=2"}, headers=headers
        )
        assert pending.json()["error"]["code"] == "QUEUE_FULL"
        assert pending.json()["error"]["details"]["reason"] == "short_link_resolution_pending"
        assert pending.headers["Retry-After"] == "2"
        short = await caller.post(
            "/api/v1/video-tasks", json={"url": "Share: https://b23.tv/abc123?p=2"}, headers=headers
        )
        canonical = await caller.post(
            "/api/v1/video-tasks", json={"url": f"{url}?p=2"}, headers=headers
        )
        first = await caller.post("/api/v1/video-tasks", json={"url": url}, headers=headers)
    assert short.status_code == canonical.status_code == first.status_code == 202
    assert len(parse_ids) == 2 and parse_ids[0] == parse_ids[1]
    second_part = short.json()["data"]
    assert second_part["part"] == 2 and first.json()["data"]["part"] == 1
    assert second_part["task_id"] == canonical.json()["data"]["task_id"]
    assert second_part["task_id"] != first.json()["data"]["task_id"]
