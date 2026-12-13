"""Schedule collection scans and commit a complete scan as one observation."""

from __future__ import annotations

import uuid
from datetime import UTC, datetime, timedelta
from random import randint
from typing import Any, Final

from sqlalchemy import or_, select, update
from sqlalchemy.dialects.postgresql import insert
from sqlalchemy.ext.asyncio import AsyncSession

from dtk.core.errors import InvalidParam, NotFound
from dtk.core.types import CollectionMode, TaskState
from dtk.db.models import (
    CollectionProcessing,
    CollectionSubscription,
    CollectionSubscriptionItem,
    Task,
)
from dtk.services import mcp_events, tasks

SCAN_ENDPOINT: Final = "collection.scan"
PREVIEW_ENDPOINT: Final = "collection.preview"
FOLDERS_ENDPOINT: Final = "collection.folders"
ACTIVE_STATES: Final = (TaskState.QUEUED.value, TaskState.RUNNING.value)
SAVING_ARTICLE: Final = "saving_article"
SCAN_JITTER_CENTISECONDS: Final = 2_000


def next_scan_at(interval_seconds: int) -> datetime:
    """Schedule the next scan with an offset in hundredths of a second."""
    offset = randint(-SCAN_JITTER_CENTISECONDS, SCAN_JITTER_CENTISECONDS)
    return datetime.now(UTC) + timedelta(seconds=interval_seconds, milliseconds=offset * 10)


async def add(
    session: AsyncSession,
    platform: str,
    collection_id: str,
    label: str | None,
    interval: int,
    *,
    mode: CollectionMode = CollectionMode.WATCH,
    channel_id: uuid.UUID | None = None,
    identity_id: uuid.UUID | None = None,
) -> CollectionSubscription:
    statement = (
        insert(CollectionSubscription)
        .values(
            platform=platform,
            collection_id=collection_id,
            label=(label or "").strip() or None,
            interval_seconds=interval,
            mode=mode.value,
            channel_id=channel_id,
            identity_id=identity_id,
            next_run_at=datetime.now(UTC),
        )
        .on_conflict_do_nothing(index_elements=["platform", "collection_id"])
        .returning(CollectionSubscription)
    )
    row = await session.scalar(statement)
    if row is None:
        raise InvalidParam("this collection is already subscribed")
    return row


async def get(
    session: AsyncSession, subscription_id: uuid.UUID, *, lock: bool = False
) -> CollectionSubscription:
    row = await session.get(
        CollectionSubscription, subscription_id, with_for_update=lock, populate_existing=lock
    )
    if row is None:
        raise NotFound("no such collection subscription")
    return row


async def start(session: AsyncSession, row: CollectionSubscription) -> tuple[uuid.UUID, bool]:
    """The caller holds the subscription row lock and publishes after commit."""
    if row.last_task_id:
        task = await session.get(Task, row.last_task_id)
        if task and task.state in ACTIVE_STATES:
            return task.id, False
    params = {"subscription_id": str(row.id)}
    if row.identity_id is not None:
        params["identity"] = str(row.identity_id)
    task_id = await tasks.create(session, SCAN_ENDPOINT, params)
    row.last_task_id = task_id
    row.next_run_at = next_scan_at(row.interval_seconds)
    return task_id, True


async def queue_due(session: AsyncSession, limit: int) -> list[uuid.UUID]:
    statement = (
        select(CollectionSubscription)
        .outerjoin(Task, Task.id == CollectionSubscription.last_task_id)
        .where(
            CollectionSubscription.enabled.is_(True),
            CollectionSubscription.next_run_at <= datetime.now(UTC),
            or_(Task.id.is_(None), Task.state.not_in(ACTIVE_STATES)),
        )
        .order_by(CollectionSubscription.next_run_at)
        .limit(limit)
        .with_for_update(of=CollectionSubscription, skip_locked=True)
    )
    queued = []
    for row in await session.scalars(statement):
        task_id, created = await start(session, row)
        if created:
            queued.append(task_id)
    return queued


async def record(
    session: AsyncSession,
    row: CollectionSubscription,
    task_id: uuid.UUID,
    items: list[dict[str, Any]],
) -> None:
    """Register only complete observations and preserve the first sighting."""
    now = datetime.now(UTC)
    baseline = row.baseline_at is None
    discovered: set[str] = set()
    for offset in range(0, len(items), 1000):
        values = [
            {
                "subscription_id": row.id,
                "content_id": item["content_id"],
                "first_seen_at": now,
                "in_baseline": baseline,
            }
            for item in items[offset : offset + 1000]
        ]
        statement = (
            insert(CollectionSubscriptionItem)
            .values(values)
            .on_conflict_do_nothing()
            .returning(CollectionSubscriptionItem.content_id)
        )
        discovered.update(await session.scalars(statement))
    if baseline:
        row.baseline_at = now
    elif discovered or row.mode != CollectionMode.WATCH.value:
        monitor_only = row.mode == CollectionMode.WATCH.value
        article_ids = {item["content_id"] for item in items if item.get("kind") == "article"}
        if article_ids and not monitor_only:
            # A previously misclassified article may already have a failed media job.
            # Reuse that processing record and its event ID on the next complete scan.
            await session.execute(
                update(CollectionProcessing)
                .where(
                    CollectionProcessing.subscription_id == row.id,
                    CollectionProcessing.content_id.in_(article_ids),
                    CollectionProcessing.state == "failed",
                    CollectionProcessing.failed_stage.in_(("pending", "downloading")),
                    CollectionProcessing.ready_at.is_(None),
                    CollectionProcessing.mode != CollectionMode.WATCH.value,
                )
                .values(
                    state=SAVING_ARTICLE,
                    content_kind="article",
                    error=None,
                    failed_stage=None,
                    finished_at=None,
                    task_id=None,
                    video_task_id=None,
                    download_id=None,
                    attempts=0,
                    next_run_at=now,
                )
            )
        ready = monitor_only and row.legacy_channel is None
        records = [
            CollectionProcessing(
                id=uuid.uuid4(),
                subscription_id=row.id,
                content_id=item["content_id"],
                content_kind=item.get("kind"),
                title=item["title"],
                web_url=item["web_url"],
                mode=row.mode,
                channel_id=row.legacy_channel,
                finished_at=now if ready else None,
                state=(
                    "done"
                    if ready
                    else "notifying"
                    if monitor_only
                    else SAVING_ARTICLE
                    if item["content_id"] in article_ids
                    else "pending"
                ),
                ready_at=now if monitor_only else None,
                next_run_at=now,
            )
            for item in items
            if item["content_id"] in discovered
        ]
        session.add_all(records)
        if ready and records:
            await session.flush()
            await mcp_events.enqueue(session, row, records)
    row.items = [
        {**item, "is_new": not baseline and item["content_id"] in discovered} for item in items
    ]
    row.new_count = 0 if baseline else len(discovered)
    row.last_scan_at = now
    row.completed_task_id = task_id


def as_dict(
    row: CollectionSubscription, task: Task | None, *, detail: bool = False
) -> dict[str, Any]:
    result: dict[str, Any] = {
        "id": str(row.id),
        "platform": row.platform,
        "collection_id": row.collection_id,
        "identity": str(row.identity_id) if row.identity_id is not None else None,
        "label": row.label,
        "interval_seconds": row.interval_seconds,
        "mode": row.mode,
        "channel_id": str(row.channel_id) if row.channel_id else None,
        "enabled": row.enabled,
        "last_scan_at": row.last_scan_at.isoformat() if row.last_scan_at else None,
        "baseline_at": row.baseline_at.isoformat() if row.baseline_at else None,
        "next_run_at": row.next_run_at.isoformat(),
        "item_count": len(row.items),
        "new_count": row.new_count,
        "scan_state": task.state if task else None,
        "scan_error": task.error if task and task.state == TaskState.FAILED.value else None,
    }
    if detail:
        result["items"] = row.items
    return result
