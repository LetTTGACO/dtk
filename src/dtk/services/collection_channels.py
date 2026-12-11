"""Operator-configured Webhook destinations for collection completion events."""

from __future__ import annotations

import asyncio
import uuid
from dataclasses import dataclass
from typing import Any, Final
from urllib.parse import urlsplit

import httpx
from sqlalchemy import func, select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncSession

from dtk.core.crypto import Cipher
from dtk.core.errors import InvalidParam, NotFound
from dtk.db.models import CollectionChannel, CollectionSubscription

TIMEOUT_SECONDS: Final = 10.0


def _address(value: str) -> tuple[str, str]:
    value = value.strip()
    try:
        parts = urlsplit(value)
        valid_port = parts.port is None or parts.port > 0
        if (
            parts.scheme in ("http", "https")
            and parts.hostname
            and parts.username is None
            and parts.password is None
            and not any(char.isspace() or ord(char) < 32 for char in value)
            and valid_port
        ):
            url = httpx.URL(value)
            if url.host:
                return str(url), f"{parts.scheme}://{parts.netloc}"
    except (ValueError, httpx.InvalidURL):
        pass
    raise InvalidParam("provide a complete HTTP or HTTPS URL without embedded credentials")


async def save(
    session: AsyncSession,
    cipher: Cipher,
    *,
    name: str,
    url: str | None,
    channel_id: uuid.UUID | None = None,
) -> CollectionChannel:
    name = name.strip()
    if not name:
        raise InvalidParam("a notification channel needs a name")
    destination = _address(url) if url is not None else None
    if channel_id is None:
        if destination is None:
            raise InvalidParam("a notification channel needs a URL")
        row = CollectionChannel(id=uuid.uuid4(), name=name)
        session.add(row)
    else:
        row = await get(session, channel_id)
        row.name = name
    if destination is not None:
        address, row.origin = destination
        row.url_encrypted = cipher.encrypt(address, aad=str(row.id))
    try:
        await session.flush()
    except IntegrityError as exc:
        await session.rollback()
        raise InvalidParam("a notification channel with that name already exists") from exc
    return row


async def get(session: AsyncSession, channel_id: uuid.UUID) -> CollectionChannel:
    row = await session.get(CollectionChannel, channel_id)
    if row is None:
        raise NotFound("no such collection notification channel")
    return row


def summary(row: CollectionChannel, usage: int = 0) -> dict[str, Any]:
    return {"id": str(row.id), "name": row.name, "origin": row.origin, "usage": usage}


async def listing(session: AsyncSession) -> list[dict[str, Any]]:
    result = await session.execute(
        select(CollectionChannel, func.count(CollectionSubscription.id))
        .outerjoin(
            CollectionSubscription, CollectionSubscription.channel_id == CollectionChannel.id
        )
        .group_by(CollectionChannel.id)
        .order_by(CollectionChannel.name)
    )
    return [summary(row, usage) for row, usage in result.tuples()]


@dataclass(frozen=True, slots=True)
class Delivery:
    error: str | None = None
    retryable: bool = False


async def deliver(cipher: Cipher, channel: CollectionChannel, payload: dict[str, Any]) -> Delivery:
    """Send one POST. The destination may be reachable only inside the worker network."""
    url = cipher.decrypt(channel.url_encrypted, aad=str(channel.id))
    try:
        async with (
            asyncio.timeout(TIMEOUT_SECONDS),
            httpx.AsyncClient(
                timeout=TIMEOUT_SECONDS, follow_redirects=False, trust_env=False
            ) as client,
            client.stream(
                "POST", url, json=payload, headers={"X-DTK-Event-ID": payload["event_id"]}
            ) as response,
        ):
            status = response.status_code
    except (httpx.HTTPError, TimeoutError):
        return Delivery("could not reach the notification receiver", retryable=True)
    if 200 <= status < 300:
        return Delivery()
    return Delivery(
        f"notification receiver returned HTTP {status}", retryable=status == 429 or status >= 500
    )
