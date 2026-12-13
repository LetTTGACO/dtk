"""Deliver committed collection events outside database transactions."""

from __future__ import annotations

import asyncio
import uuid
from datetime import UTC, datetime, timedelta

from cryptography.exceptions import InvalidTag
from sqlalchemy import select, update

from dtk.core.crypto import Cipher
from dtk.core.db import session_scope
from dtk.db.models import ApiKey, CollectionSubscription, McpDelivery, McpSubscription
from dtk.services import mcp_callback, mcp_events

RETRY_SECONDS = (15, 60, 300, 1800, 7200, 21600)
LEASE = timedelta(seconds=60)
BATCH = 20
CONCURRENCY = 5


async def claim() -> list[tuple[uuid.UUID, datetime]]:
    now = datetime.now(UTC)
    until = now + LEASE
    async with session_scope() as session:
        due = (
            select(McpDelivery)
            .where(McpDelivery.state.in_(mcp_events.LIVE), McpDelivery.next_attempt_at <= now)
            .order_by(McpDelivery.next_attempt_at, McpDelivery.id)
            .limit(BATCH)
            .with_for_update(skip_locked=True)
        )
        rows = (await session.scalars(due)).all()
        for row in rows:
            row.state = "sending"
            row.lease_until = until
            row.next_attempt_at = until
        return [(row.id, until) for row in rows]


async def send(cipher: Cipher, delivery_id: uuid.UUID, until: datetime) -> None:
    owned = (
        (McpDelivery.id == delivery_id)
        & (McpDelivery.state == "sending")
        & (McpDelivery.lease_until == until)
    )
    now = datetime.now(UTC)
    if now >= until:
        return
    async with session_scope() as session:
        row = (
            await session.execute(
                select(McpDelivery, McpSubscription)
                .join(McpSubscription)
                .join(ApiKey)
                .join(
                    CollectionSubscription,
                    CollectionSubscription.id == McpSubscription.collection_subscription_id,
                )
                .where(
                    owned,
                    mcp_events.active(now),
                    (
                        CollectionSubscription.channel_id.is_(None)
                        | CollectionSubscription.mcp_cutover_at.is_not(None)
                    ),
                )
                .with_for_update(of=McpDelivery)
            )
        ).one_or_none()
        if row is None:
            await session.execute(
                update(McpDelivery).where(owned).values(state="cancelled", lease_until=None)
            )
            return
        delivery, sub = row
        delivery.attempts += 1
        delivery.last_attempt_at = now
    status = None
    retryable = False
    error = None
    try:
        if not sub.callback_url_encrypted or not sub.signing_secret_encrypted:
            raise ValueError("missing callback credentials")
        url = cipher.decrypt(sub.callback_url_encrypted, aad=f"{sub.id}:callback")
        secret = cipher.decrypt(sub.signing_secret_encrypted, aad=f"{sub.id}:signing")
        status, _ = await mcp_callback.send_signed(
            url, str(sub.id), str(delivery.event_id), delivery.payload, [secret]
        )
        if not 200 <= status < 300:
            error = f"HTTP {status}"
            retryable = status in (408, 429) or status >= 500
    except mcp_callback.CallbackError as exc:
        error = exc.reason
        retryable = exc.retryable
    except (InvalidTag, ValueError):
        error = "invalid_callback_credentials"

    completed = datetime.now(UTC)
    retry = retryable and delivery.attempts <= len(RETRY_SECONDS)
    state = "delivered" if error is None else "retrying" if retry else "failed"
    next_attempt = (
        completed + timedelta(seconds=RETRY_SECONDS[delivery.attempts - 1]) if retry else completed
    )
    # A late reply cannot overwrite a cancellation or another worker's lease.
    async with session_scope() as session:
        await session.execute(
            update(McpDelivery)
            .where(owned)
            .values(
                state=state,
                lease_until=None,
                last_error=error,
                http_status=status,
                next_attempt_at=next_attempt,
                delivered_at=completed if error is None else None,
            )
        )


async def tick(cipher: Cipher) -> None:
    async with session_scope() as session:
        now = datetime.now(UTC)
        invalid = (McpSubscription.expires_at <= now) | ~McpSubscription.api_key_id.in_(
            select(ApiKey.id).where(mcp_events.valid_key(now))
        )
        await mcp_events.retire(session, invalid)
    limit = asyncio.Semaphore(CONCURRENCY)

    async def run(item: tuple[uuid.UUID, datetime]) -> None:
        async with limit:
            await send(cipher, *item)

    await asyncio.gather(*(run(item) for item in await claim()))
