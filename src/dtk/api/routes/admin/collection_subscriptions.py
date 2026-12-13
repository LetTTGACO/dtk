"""Operator management for collection subscriptions."""

from __future__ import annotations

import uuid
from datetime import UTC, datetime
from typing import Annotated, Any, Literal

from fastapi import APIRouter, Depends, Path, Query, Request
from pydantic import Field
from sqlalchemy import func, select

from dtk.api.deps import Principal
from dtk.api.routes import operations
from dtk.api.routes.openapi import I18N_KEY
from dtk.api.routes.schemas import Body
from dtk.api.routes.support import (
    admin_only,
    audit,
    handles_credentials,
    manage_pool,
    ok,
    read_admin,
    resolve_request_identity,
)
from dtk.core.errors import InvalidParam, NotConfigured, NotFound
from dtk.core.types import CollectionMode, Platform, TaskState
from dtk.db.models import CollectionProcessing, CollectionSubscription, Identity, Task
from dtk.services import (
    collection_channels,
    collection_processing,
    download_requests,
    mcp_events,
    tasks,
)
from dtk.services import collection_subscriptions as subscriptions

router = APIRouter(prefix="/collection-subscriptions")
CollectionId = Annotated[
    str, Field(pattern=r"^[0-9]{1,32}$", description="The numeric platform collection ID.")
]
SubscriptionId = Annotated[uuid.UUID, Path(description="The subscription ID.")]
ChannelId = Annotated[uuid.UUID, Path(description="The notification channel ID.")]
EventId = Annotated[uuid.UUID, Path(description="The completion event ID.")]
CollectionPlatform = Annotated[
    Literal["douyin", "bilibili"], Field(description="The platform hosting the collection.")
]


class CollectionTarget(Body):
    platform: CollectionPlatform
    collection_id: CollectionId
    identity: uuid.UUID | None = Field(
        default=None, description="Use this logged-in identity, or read as a guest if omitted."
    )


class FolderLookup(Body):
    platform: CollectionPlatform
    identity: uuid.UUID = Field(description="The logged-in identity whose folders to list.")


class SubscriptionCreate(CollectionTarget):
    mode: CollectionMode = Field(
        default=CollectionMode.WATCH, description="What to do with newly discovered works."
    )
    channel_id: uuid.UUID | None = Field(
        default=None, description="The optional completion channel."
    )
    label: str | None = Field(default=None, max_length=200, description="An optional display name.")
    interval_seconds: int | None = Field(
        default=None,
        ge=1,
        le=2_147_483_647,
        description="The time between scheduled scans, in seconds.",
    )


class SubscriptionUpdate(Body):
    identity: uuid.UUID | None = Field(
        default=None, description="A replacement logged-in identity for this subscription."
    )
    mode: CollectionMode | None = Field(
        default=None, description="What to do with future discoveries."
    )
    channel_id: uuid.UUID | None = Field(
        default=None, description="The completion channel, or null to stop sending."
    )
    label: str | None = Field(default=None, max_length=200, description="An optional display name.")
    interval_seconds: int | None = Field(
        default=None,
        ge=1,
        le=2_147_483_647,
        description="The time between scheduled scans, in seconds.",
    )
    enabled: bool | None = Field(default=None, description="Whether to run scheduled scans.")


class ChannelCreate(Body):
    name: str = Field(min_length=1, max_length=120, description="The display name of the channel.")
    url: str = Field(min_length=1, max_length=4096, description="The HTTP or HTTPS receiver URL.")


class ChannelUpdate(Body):
    name: str = Field(min_length=1, max_length=120, description="The display name of the channel.")
    url: str | None = Field(
        default=None,
        min_length=1,
        max_length=4096,
        description="The new receiver URL, if changing it.",
    )


def _check_mode(request: Request, mode: CollectionMode) -> None:
    settings = request.app.state.settings
    if mode is not CollectionMode.WATCH:
        download_requests.ensure_configured(
            config=request.app.state.config,
            downloader_configured=bool(settings.downloader_url),
        )
    if mode is CollectionMode.TRANSCRIBE and not settings.transcriber_url:
        raise NotConfigured("the transcriber is not configured")


def _interval(request: Request, requested: int | None) -> int:
    config = request.app.state.config
    floor = int(config.get("watchlist.collection_min_interval_seconds"))
    if requested is None:
        return max(floor, int(config.get("watchlist.collection_default_interval_seconds")))
    if requested < floor:
        raise InvalidParam(
            f"interval must be at least {floor} seconds",
            details={"minimum_seconds": floor},
        )
    return requested


def _default_form_mode(request: Request) -> CollectionMode:
    try:
        _check_mode(request, CollectionMode.TRANSCRIBE)
    except NotConfigured:
        return CollectionMode.WATCH
    return CollectionMode.TRANSCRIBE


async def _resolve_login(
    request: Request, principal: Principal, platform: str, identity: uuid.UUID | None
) -> str | None:
    return await resolve_request_identity(
        request,
        principal,
        str(identity) if identity is not None else None,
        platform=Platform(platform),
        require_login=True,
    )


@router.get(
    "",
    summary="List collection subscriptions",
    openapi_extra={I18N_KEY: "collection_subscription_list"},
)
async def list_subscriptions(request: Request, principal: Principal = Depends(read_admin)) -> Any:
    """Show the subscriptions, their recent scan status, and the configured scan interval defaults."""
    session = request.state.db
    delivery_failures = (
        select(CollectionProcessing.subscription_id, func.count().label("count"))
        .where(
            CollectionProcessing.state == "failed", CollectionProcessing.failed_stage == "notifying"
        )
        .group_by(CollectionProcessing.subscription_id)
        .subquery()
    )
    statement = (
        select(
            CollectionSubscription, Task, Identity.note, func.coalesce(delivery_failures.c.count, 0)
        )
        .outerjoin(Task, Task.id == CollectionSubscription.last_task_id)
        .outerjoin(Identity, Identity.id == CollectionSubscription.identity_id)
        .outerjoin(
            delivery_failures, delivery_failures.c.subscription_id == CollectionSubscription.id
        )
        .order_by(CollectionSubscription.platform, CollectionSubscription.collection_id)
    )
    if not handles_credentials(principal):
        statement = statement.where(CollectionSubscription.identity_id.is_(None))
    rows = (await session.execute(statement)).all()
    ids = [row.id for row, _, _, _ in rows]
    receivers = await mcp_events.subscriptions_for(session, ids)
    summaries = await mcp_events.summary(session, ids)
    config = request.app.state.config
    return ok(
        request,
        {
            "items": [
                {
                    **subscriptions.as_dict(row, task),
                    "identity_note": note,
                    "delivery_failures": failures,
                    "mcp_count": len(receivers.get(row.id, [])),
                    "legacy": bool(row.legacy_channel),
                    **summaries.get(row.id, {"last_delivery": None, "mcp_failures": 0}),
                }
                for row, task, note, failures in rows
            ],
            "min_interval_seconds": int(config.get("watchlist.collection_min_interval_seconds")),
            "default_interval_seconds": _interval(request, None),
            "default_mode": _default_form_mode(request).value,
            "scheduled": bool(config.get("watchlist.enabled")),
            "channels": await collection_channels.listing(session),
        },
    )


@router.post(
    "/folders",
    status_code=202,
    summary="List a logged-in identity's collections",
    openapi_extra={I18N_KEY: "collection_subscription_folders"},
)
async def folders(
    request: Request, body: FolderLookup, principal: Principal = Depends(manage_pool)
) -> Any:
    """Queue a lookup of the selected account's public and private folders."""
    identity = await _resolve_login(request, principal, body.platform, body.identity)
    return await operations.submit_and_wait(
        request,
        principal,
        endpoint=subscriptions.FOLDERS_ENDPOINT,
        params={"platform": body.platform},
        identity=identity,
        wait=0,
        coalesce=False,
    )


@router.post(
    "/preview",
    status_code=202,
    summary="Read all works in a collection",
    openapi_extra={I18N_KEY: "collection_subscription_preview"},
)
async def preview(
    request: Request, body: CollectionTarget, principal: Principal = Depends(manage_pool)
) -> Any:
    """Queue a read across every page using the selected identity, or as a guest."""
    identity = await _resolve_login(request, principal, body.platform, body.identity)
    return await operations.submit_and_wait(
        request,
        principal,
        endpoint=subscriptions.PREVIEW_ENDPOINT,
        params={"platform": body.platform, "collection_id": body.collection_id},
        identity=identity,
        wait=0,
        coalesce=False,
    )


@router.post(
    "",
    status_code=201,
    summary="Subscribe to a collection",
    openapi_extra={I18N_KEY: "collection_subscription_create"},
)
async def add_subscription(
    request: Request, body: SubscriptionCreate, principal: Principal = Depends(manage_pool)
) -> Any:
    """Save the collection and mark its first scheduled scan due. The first complete scan records the baseline."""
    session = request.state.db
    _check_mode(request, body.mode)
    identity = await _resolve_login(request, principal, body.platform, body.identity)
    if body.channel_id:
        await collection_channels.get(session, body.channel_id)
    row = await subscriptions.add(
        session,
        body.platform,
        body.collection_id,
        body.label,
        _interval(request, body.interval_seconds),
        mode=body.mode,
        channel_id=body.channel_id,
        identity_id=uuid.UUID(identity) if identity is not None else None,
    )
    await audit(
        request,
        principal,
        "collection_subscription.added",
        target_type="collection_subscription",
        target_id=str(row.id),
    )
    await session.commit()
    return ok(request, subscriptions.as_dict(row, None), status_code=201)


@router.post(
    "/channels",
    status_code=201,
    summary="Add a collection notification channel",
    openapi_extra={I18N_KEY: "collection_channel_create"},
)
async def add_channel(
    request: Request,
    body: ChannelCreate,
    principal: Principal = Depends(admin_only),
) -> Any:
    """Save a reusable Webhook destination for collection completion events."""
    session = request.state.db
    row = await collection_channels.save(
        session, request.app.state.cipher, name=body.name, url=body.url
    )
    await audit(
        request,
        principal,
        "collection_channel.added",
        target_type="collection_channel",
        target_id=str(row.id),
    )
    await session.commit()
    return ok(request, collection_channels.summary(row), status_code=201)


@router.patch(
    "/channels/{channel_id}",
    summary="Edit a collection notification channel",
    openapi_extra={I18N_KEY: "collection_channel_update"},
)
async def update_channel(
    request: Request,
    channel_id: ChannelId,
    body: ChannelUpdate,
    principal: Principal = Depends(admin_only),
) -> Any:
    """Rename a channel or replace its Webhook destination."""
    session = request.state.db
    await collection_channels.save(
        session,
        request.app.state.cipher,
        name=body.name,
        url=body.url,
        channel_id=channel_id,
    )
    await audit(
        request,
        principal,
        "collection_channel.updated",
        target_type="collection_channel",
        target_id=str(channel_id),
    )
    await session.commit()
    return ok(request, {"id": str(channel_id)})


@router.post(
    "/channels/{channel_id}/test",
    status_code=202,
    summary="Test a collection notification channel",
    openapi_extra={I18N_KEY: "collection_channel_test"},
)
async def test_channel(
    request: Request,
    channel_id: ChannelId,
    principal: Principal = Depends(admin_only),
) -> Any:
    """Send a synthetic test event to the saved receiver."""
    await collection_channels.get(request.state.db, channel_id)
    await audit(
        request,
        principal,
        "collection_channel.tested",
        target_type="collection_channel",
        target_id=str(channel_id),
    )
    return await operations.submit_and_wait(
        request,
        principal,
        endpoint=collection_processing.TEST_ENDPOINT,
        params={"channel_id": str(channel_id)},
        wait=0,
        coalesce=False,
    )


@router.get(
    "/activity",
    summary="Review collection processing and delivery",
    openapi_extra={I18N_KEY: "collection_activity"},
)
async def activity(
    request: Request,
    principal: Principal = Depends(read_admin),
    search: str = Query("", max_length=200, description="Match a work title or folder name."),
    platform: CollectionPlatform | None = Query(
        None, description="Limit to one collection platform."
    ),
    failed: bool = Query(False, description="Only show work with failed deliveries."),
    offset: int = Query(0, ge=0, description="Rows to skip."),
) -> Any:
    """Search recent work and its individual delivery receipts across visible folders."""
    items = await collection_processing.recent(
        request.state.db,
        include_private=handles_credentials(principal),
        failed=failed,
        search=search,
        platform=platform,
        offset=offset,
    )
    return ok(request, {"items": items})


@router.post(
    "/{subscription_id}/deliveries/{delivery_id}/retry",
    summary="Retry one failed MCP delivery",
    openapi_extra={I18N_KEY: "mcp_delivery_retry"},
)
async def retry_mcp(
    request: Request,
    subscription_id: SubscriptionId,
    delivery_id: Annotated[uuid.UUID, Path(description="The individual delivery ID.")],
    principal: Principal = Depends(manage_pool),
) -> Any:
    """Retry only the failed recipient while the original subscription remains valid."""
    session = request.state.db
    await mcp_events.retry(session, subscription_id, delivery_id)
    await audit(
        request,
        principal,
        "mcp_delivery.retried",
        target_type="mcp_delivery",
        target_id=str(delivery_id),
    )
    await session.commit()
    return ok(request, {"id": str(delivery_id)})


@router.get(
    "/{subscription_id}",
    summary="Read a subscription and its last complete scan",
    openapi_extra={I18N_KEY: "collection_subscription_detail"},
)
async def detail(
    request: Request, subscription_id: SubscriptionId, principal: Principal = Depends(read_admin)
) -> Any:
    """Return the last complete set of works together with the status of the newest scan."""
    session = request.state.db
    row = await subscriptions.get(session, subscription_id)
    if row.identity_id is not None and not handles_credentials(principal):
        raise NotFound("no such collection subscription")
    task = await session.get(Task, row.last_task_id) if row.last_task_id else None
    result = subscriptions.as_dict(row, task, detail=True)
    result["identity_note"] = (
        await session.scalar(select(Identity.note).where(Identity.id == row.identity_id))
        if row.identity_id is not None
        else None
    )
    result["receivers"] = (await mcp_events.subscriptions_for(session, [row.id])).get(row.id, [])
    result["processing"] = await collection_processing.recent(session, row.id)
    return ok(request, result)


@router.patch(
    "/{subscription_id}",
    summary="Edit or pause a collection subscription",
    openapi_extra={I18N_KEY: "collection_subscription_update"},
)
async def update(
    request: Request,
    subscription_id: SubscriptionId,
    body: SubscriptionUpdate,
    principal: Principal = Depends(manage_pool),
) -> Any:
    """Change the identity, display name, scan interval, or whether scheduled scans run."""
    session = request.state.db
    row = await subscriptions.get(session, subscription_id, lock=True)
    interval = (
        _interval(request, body.interval_seconds) if body.interval_seconds is not None else None
    )
    if body.mode is not None and body.mode.value != row.mode:
        _check_mode(request, body.mode)
    if "channel_id" in body.model_fields_set and body.channel_id != row.channel_id:
        raise InvalidParam("use collection-route to switch delivery after draining in-flight work")
    if body.mode is not None:
        row.mode = body.mode.value
    if "label" in body.model_fields_set:
        row.label = (body.label or "").strip() or None
    if interval is not None:
        row.interval_seconds = interval
        row.next_run_at = subscriptions.next_scan_at(interval)
    if body.enabled is not None and body.enabled != row.enabled:
        row.enabled = body.enabled
        if row.enabled:
            row.next_run_at = datetime.now(UTC)
    if "identity" in body.model_fields_set:
        identity = await _resolve_login(request, principal, row.platform, body.identity)
        if identity is None:
            raise InvalidParam("select a replacement identity", details={"field": "identity"})
        replacement = uuid.UUID(identity)
        if row.identity_id != replacement:
            row.identity_id = replacement
            row.next_run_at = datetime.now(UTC)
    task = await session.get(Task, row.last_task_id) if row.last_task_id else None
    await audit(
        request,
        principal,
        "collection_subscription.updated",
        target_type="collection_subscription",
        target_id=str(row.id),
    )
    await session.commit()
    return ok(request, subscriptions.as_dict(row, task))


@router.delete(
    "/{subscription_id}",
    summary="Remove a collection subscription",
    openapi_extra={I18N_KEY: "collection_subscription_remove"},
)
async def remove(
    request: Request, subscription_id: SubscriptionId, principal: Principal = Depends(manage_pool)
) -> Any:
    """Remove the subscription and its discovery history."""
    session = request.state.db
    row = await subscriptions.get(session, subscription_id, lock=True)
    await session.delete(row)
    await audit(
        request,
        principal,
        "collection_subscription.removed",
        target_type="collection_subscription",
        target_id=str(row.id),
    )
    await session.commit()
    return ok(request, {"removed": True})


@router.post(
    "/{subscription_id}/scan",
    status_code=202,
    summary="Scan a collection now",
    openapi_extra={I18N_KEY: "collection_subscription_scan"},
)
async def scan(
    request: Request, subscription_id: SubscriptionId, principal: Principal = Depends(manage_pool)
) -> Any:
    """Queue a scan immediately or return the task for the scan already in progress."""
    await tasks.refuse_when_queue_full(
        request.app.state.config, endpoint=subscriptions.SCAN_ENDPOINT
    )
    session = request.state.db
    row = await subscriptions.get(session, subscription_id, lock=True)
    task_id, created = await subscriptions.start(session, row)
    task = await session.get(Task, task_id)
    state = TaskState(task.state) if task else TaskState.QUEUED
    await session.commit()
    if created:
        await tasks.enqueue(task_id, endpoint=subscriptions.SCAN_ENDPOINT)
    return operations.accepted(request, task_id, state)


@router.post(
    "/{subscription_id}/processing/{event_id}/retry",
    summary="Retry a collection completion notification",
    openapi_extra={I18N_KEY: "collection_delivery_retry"},
)
async def retry_delivery(
    request: Request,
    subscription_id: SubscriptionId,
    event_id: EventId,
    principal: Principal = Depends(manage_pool),
) -> Any:
    """Schedule another attempt for the same event using its saved channel."""
    session = request.state.db
    await collection_processing.retry_delivery(session, subscription_id, event_id)
    await audit(
        request,
        principal,
        "collection_delivery.retried",
        target_type="collection_processing",
        target_id=str(event_id),
    )
    await session.commit()
    return ok(request, {"event_id": str(event_id)})
