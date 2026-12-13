"""Native collection subscriptions and the transactional per-recipient outbox."""

from __future__ import annotations

import hashlib
import uuid
from datetime import UTC, datetime, timedelta
from typing import Any

from sqlalchemy import func, or_, select, update
from sqlalchemy.dialects.postgresql import insert
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.sql.elements import ColumnElement

from dtk.core.crypto import Cipher
from dtk.core.db import session_scope
from dtk.core.errors import InvalidParam, NotFound
from dtk.core.types import Scope
from dtk.db.models import (
    ApiKey,
    CollectionProcessing,
    CollectionSubscription,
    McpDelivery,
    McpSubscription,
)

EVENT = "collection.ready"
LIVE = ("pending", "retrying", "sending")


def valid_key(now: datetime) -> ColumnElement[bool]:
    return (
        ApiKey.revoked_at.is_(None)
        & or_(ApiKey.expires_at.is_(None), ApiKey.expires_at > now)
        & ApiKey.scopes.overlap([Scope.COLLECTION_SUBSCRIBE.value, Scope.ADMIN.value])
    )


def active(now: datetime) -> ColumnElement[bool]:
    return (
        McpSubscription.cancelled_at.is_(None) & (McpSubscription.expires_at > now) & valid_key(now)
    )


async def collections() -> dict[str, Any]:
    async with session_scope() as session:
        rows = await session.scalars(
            select(CollectionSubscription).order_by(
                CollectionSubscription.platform, CollectionSubscription.id
            )
        )
        return {
            "collections": [
                {
                    "id": str(row.id),
                    "name": row.label or row.collection_id,
                    "platform": row.platform,
                    "mode": row.mode,
                    "enabled": row.enabled,
                }
                for row in rows
            ]
        }


async def retire(session: AsyncSession, condition: ColumnElement[bool]) -> None:
    """Clear credentials and prevent an old lease from being revived on re-registration."""
    ids = list(
        await session.scalars(
            update(McpSubscription)
            .where(McpSubscription.cancelled_at.is_(None), condition)
            .values(
                cancelled_at=datetime.now(UTC),
                callback_url_encrypted=None,
                signing_secret_encrypted=None,
            )
            .returning(McpSubscription.id)
        )
    )
    if ids:
        await session.execute(
            update(McpDelivery)
            .where(McpDelivery.subscription_id.in_(ids), McpDelivery.state.in_(LIVE))
            .values(state="cancelled", lease_until=None)
        )


async def find_target(
    session: AsyncSession, key_id: uuid.UUID, folder_id: uuid.UUID, url: str
) -> uuid.UUID | None:
    return await session.scalar(
        select(McpSubscription.id).where(
            McpSubscription.api_key_id == key_id,
            McpSubscription.collection_subscription_id == folder_id,
            McpSubscription.target_digest == hashlib.sha256(url.encode()).digest(),
            McpSubscription.cancelled_at.is_(None),
            McpSubscription.expires_at > datetime.now(UTC),
        )
    )


async def register(
    session: AsyncSession,
    cipher: Cipher,
    key_id: uuid.UUID,
    folder_id: uuid.UUID,
    url: str,
    secret: str | None,
    ttl: timedelta,
    candidate: uuid.UUID,
) -> McpSubscription | None:
    # Serialize renewals for this key, including concurrent authorization changes.
    key = await session.scalar(
        select(ApiKey).where(ApiKey.id == key_id, valid_key(datetime.now(UTC))).with_for_update()
    )
    if key is None:
        raise InvalidParam("key is no longer authorized")
    folder = await session.get(CollectionSubscription, folder_id, with_for_update=True)
    if folder is None:
        raise NotFound("unknown collection subscription")
    now = datetime.now(UTC)
    digest = hashlib.sha256(url.encode()).digest()
    match = (
        (McpSubscription.api_key_id == key_id)
        & (McpSubscription.collection_subscription_id == folder_id)
        & (McpSubscription.target_digest == digest)
    )
    if secret is None:
        await retire(session, match)
        return None
    await retire(session, match & (McpSubscription.expires_at <= now))
    sub = await session.scalar(
        select(McpSubscription)
        .where(match, McpSubscription.cancelled_at.is_(None))
        .with_for_update()
    )
    if sub is None:
        if await session.get(McpSubscription, candidate) is not None:
            raise InvalidParam("subscription changed during verification")
        sub = McpSubscription(
            id=candidate,
            api_key_id=key_id,
            collection_subscription_id=folder_id,
            target_digest=digest,
            created_at=now,
        )
        session.add(sub)
    sub.renewed_at = now
    sub.expires_at = min(now + ttl, key.expires_at) if key.expires_at else now + ttl
    sub.callback_url_encrypted = cipher.encrypt(url, aad=f"{sub.id}:callback")
    sub.signing_secret_encrypted = cipher.encrypt(secret, aad=f"{sub.id}:signing")
    return sub


async def enqueue(
    session: AsyncSession, folder: CollectionSubscription, works: list[CollectionProcessing]
) -> None:
    """Run only on transition to ready, never on subscribe, renew, or a periodic backfill."""
    if not works or folder.legacy_channel:
        return
    now = datetime.now(UTC)
    targets = (
        await session.scalars(
            select(McpSubscription.id)
            .join(ApiKey)
            .where(McpSubscription.collection_subscription_id == folder.id, active(now))
        )
    ).all()
    if not targets:
        return
    for work in works:
        data: dict[str, Any] = {
            "subscription_id": str(folder.id),
            "collection_name": folder.label or folder.collection_id,
            "platform": folder.platform,
            "content_kind": work.content_kind or "unknown",
            "content_id": work.content_id,
            "title": work.title,
            "mode": work.mode,
        }
        if work.video_task_id is not None:
            data["task_id"] = str(work.video_task_id)
        if work.transcription_status:
            data["transcription_status"] = work.transcription_status
        payload = {
            "name": EVENT,
            "eventId": str(work.id),
            "timestamp": now.isoformat(),
            "data": data,
            "cursor": None,
        }
        await session.execute(
            insert(McpDelivery)
            .values(
                [
                    {
                        "id": uuid.uuid4(),
                        "event_id": work.id,
                        "subscription_id": target,
                        "payload": payload,
                    }
                    for target in targets
                ]
            )
            .on_conflict_do_nothing(index_elements=["event_id", "subscription_id"])
        )


async def retry(session: AsyncSession, folder_id: uuid.UUID, delivery_id: uuid.UUID) -> None:
    folder = await session.get(CollectionSubscription, folder_id, with_for_update=True)
    if folder is None or folder.legacy_channel:
        raise NotFound("no active native delivery route")
    row = await session.scalar(
        select(McpDelivery)
        .join(McpSubscription)
        .join(ApiKey)
        .where(
            McpDelivery.id == delivery_id,
            McpSubscription.collection_subscription_id == folder_id,
            active(datetime.now(UTC)),
        )
        .with_for_update(of=McpDelivery)
    )
    if not row:
        raise NotFound("no delivery with an active subscription")
    if row.state != "failed":
        raise InvalidParam("only failed deliveries can be retried")
    row.state = "pending"
    row.next_attempt_at = datetime.now(UTC)


async def subscriptions_for(
    session: AsyncSession, ids: list[uuid.UUID]
) -> dict[uuid.UUID, list[dict[str, Any]]]:
    rows = await session.execute(
        select(McpSubscription, ApiKey.name)
        .join(ApiKey)
        .where(McpSubscription.collection_subscription_id.in_(ids), active(datetime.now(UTC)))
        .order_by(McpSubscription.created_at)
    )
    result: dict[uuid.UUID, list[dict[str, Any]]] = {}
    for sub, name in rows:
        result.setdefault(sub.collection_subscription_id, []).append(
            {
                "id": str(sub.id),
                "key_name": name,
                "expires_at": sub.expires_at.isoformat(),
            }
        )
    return result


def receipt(row: McpDelivery) -> dict[str, Any]:
    return {
        "id": str(row.id),
        "subscription_id": str(row.subscription_id),
        "state": row.state,
        "attempts": row.attempts,
        "http_status": row.http_status,
        "error": row.last_error,
        "updated_at": (row.delivered_at or row.last_attempt_at or row.created_at).isoformat(),
        "next_attempt_at": row.next_attempt_at.isoformat() if row.state == "retrying" else None,
    }


async def summary(session: AsyncSession, ids: list[uuid.UUID]) -> dict[uuid.UUID, dict[str, Any]]:

    folder = McpSubscription.collection_subscription_id
    timestamp = func.coalesce(
        McpDelivery.delivered_at, McpDelivery.last_attempt_at, McpDelivery.created_at
    )
    failures = func.count().filter(McpDelivery.state == "failed").over(partition_by=folder)
    result = await session.execute(
        select(folder, McpDelivery, failures)
        .join_from(McpDelivery, McpSubscription)
        .where(folder.in_(ids))
        .distinct(folder)
        .order_by(folder, timestamp.desc(), McpDelivery.id)
    )
    return {
        fid: {"last_delivery": receipt(row), "mcp_failures": count} for fid, row, count in result
    }


async def switch_route(session: AsyncSession, folder_id: uuid.UUID, *, native: bool) -> None:
    """Change one existing binding under the same row lock used by scheduled and manual scans."""
    from dtk.db.models import Task
    from dtk.services.collection_subscriptions import ACTIVE_STATES, get

    folder = await get(session, folder_id, lock=True)
    if not folder.channel_id:
        raise InvalidParam("no previous channel for this collection")
    if (folder.mcp_cutover_at is not None) == native:
        return
    if folder.last_task_id and await session.scalar(
        select(Task.id).where(Task.id == folder.last_task_id, Task.state.in_(ACTIVE_STATES))
    ):
        raise InvalidParam("wait for the current scan to finish")
    if await session.scalar(
        select(CollectionProcessing.id)
        .where(
            CollectionProcessing.subscription_id == folder.id,
            CollectionProcessing.state.not_in(("done", "failed")),
        )
        .limit(1)
    ):
        raise InvalidParam("wait for collection processing and notifications to finish")
    if await session.scalar(
        select(McpDelivery.id)
        .join(McpSubscription)
        .where(McpSubscription.collection_subscription_id == folder.id, McpDelivery.state.in_(LIVE))
        .limit(1)
    ):
        raise InvalidParam("resolve pending native deliveries before switching")
    if native and not await subscriptions_for(session, [folder_id]):
        raise InvalidParam("register a valid event subscription before cutover")
    folder.mcp_cutover_at = datetime.now(UTC) if native else None
