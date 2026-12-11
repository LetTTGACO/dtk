"""Read saved folders and their works through the platform fetch pipeline."""

from __future__ import annotations

import uuid
from collections.abc import AsyncIterator, Mapping
from datetime import UTC, datetime
from functools import partial
from typing import TYPE_CHECKING, Any

from dtk.core.errors import IdentityLoginRequired, Internal, UpstreamChanged, UpstreamUnreachable
from dtk.core.types import Platform
from dtk.platforms.douyin import parser as douyin_parser
from dtk.platforms.paging import max_page_size
from dtk.services import collection_subscriptions
from dtk.services.fetch import FetchContext
from dtk.worker import registry
from dtk.worker.ops import identity_session

if TYPE_CHECKING:
    from sqlalchemy.ext.asyncio import AsyncSession

    from dtk.worker.ops import OperationDeps


async def _pages(
    deps: OperationDeps,
    session: AsyncSession,
    platform: Platform,
    operation: str,
    arguments: Mapping[str, Any],
    task_id: uuid.UUID,
    *,
    identity: str | None,
    allow_articles: bool = False,
) -> AsyncIterator[list[dict[str, Any]]]:
    fetch = deps.fetch
    if fetch is None:
        raise Internal("this worker was started without a fetch pipeline")
    cursors: set[str] = set()
    cursor = None
    while True:
        call = registry.resolve(
            f"{platform.value}.{operation}",
            {**arguments, "count": max_page_size(platform), "cursor": cursor},
            deps.config(),
        )
        parse = (
            partial(
                douyin_parser.parse_collection_posts,
                fetched_at=datetime.now(UTC),
                allow_articles=True,
            )
            if allow_articles
            else call.parse
        )
        try:
            result = await fetch.fetch(
                session,
                call.platform,
                call.endpoint,
                call.params,
                parse=parse,
                ctx=FetchContext(
                    task_id=task_id,
                    identity_id=identity,
                    guest_only=identity is None,
                    include_raw=allow_articles,
                ),
            )
        finally:
            # Persist request accounting and release its row locks between pages.
            await session.commit()
        page = result.payload
        yield page["items"]
        following = page.get("cursor")
        if not page["has_more"] and not following:
            return
        if not following or following in cursors:
            raise UpstreamChanged("the collection returned an invalid next-page cursor")
        cursors.add(following)
        cursor = following


async def _check_login(
    deps: OperationDeps, session: AsyncSession, platform: Platform, identity: str
) -> str | None:
    probe = await identity_session.run(
        deps, session, {"identity_id": identity, "verify_account": True}
    )
    data = probe["data"]
    if not data["logged_in"]:
        details = {"platform": platform.value, "reason": data["reason"]}
        if data["reason"] in {"refused", "unreachable"}:
            raise UpstreamUnreachable(
                "could not check the selected identity's login", details=details
            )
        raise IdentityLoginRequired("the selected identity is no longer logged in", details=details)
    # Release the account metadata update before acquiring a fetch lease.
    await session.commit()
    return data.get("account_id")


async def _read(
    deps: OperationDeps,
    session: AsyncSession,
    platform: Platform,
    collection_id: str,
    task_id: uuid.UUID,
    *,
    identity: str | None,
) -> list[dict[str, Any]]:
    if identity is not None:
        await _check_login(deps, session, platform, identity)
    items: dict[str, dict[str, Any]] = {}
    async for page in _pages(
        deps,
        session,
        platform,
        "collection_posts",
        {"collection_id": collection_id},
        task_id,
        identity=identity,
        allow_articles=platform == Platform.DOUYIN,
    ):
        for item in page:
            content_id = item["content_id"]
            entry = items.setdefault(
                content_id,
                {
                    "content_id": content_id,
                    "title": item["title"],
                    "web_url": item["web_url"],
                },
            )
            if platform == Platform.DOUYIN and douyin_parser.article_info(item.get("raw")):
                entry["kind"] = "article"
            elif item.get("kind") == "video" and "kind" not in entry:
                entry["kind"] = "video"
    return list(items.values())


async def folders(
    deps: OperationDeps, session: AsyncSession, params: Mapping[str, Any]
) -> dict[str, Any]:
    platform = Platform(params["platform"])
    identity = str(params["identity"])
    account_id = await _check_login(deps, session, platform, identity)
    arguments: dict[str, str] = {}
    if platform == Platform.BILIBILI:
        if not account_id:
            raise UpstreamChanged("data.mid", platform=platform.value)
        arguments["author_id"] = account_id
    items: dict[str, dict[str, Any]] = {}
    async for page in _pages(
        deps,
        session,
        platform,
        "author_collections",
        arguments,
        uuid.UUID(params["_task_id"]),
        identity=identity,
    ):
        for folder in page:
            items.setdefault(folder["collection_id"], folder)
    return {"items": list(items.values())}


async def preview(
    deps: OperationDeps, session: AsyncSession, params: Mapping[str, Any]
) -> dict[str, Any]:
    return {
        "items": await _read(
            deps,
            session,
            Platform(params["platform"]),
            params["collection_id"],
            uuid.UUID(params["_task_id"]),
            identity=params.get("identity"),
        )
    }


async def scan(
    deps: OperationDeps, session: AsyncSession, params: Mapping[str, Any]
) -> dict[str, Any]:
    subscription_id = uuid.UUID(params["subscription_id"])
    task_id = uuid.UUID(params["_task_id"])
    row = await collection_subscriptions.get(session, subscription_id)
    if row.completed_task_id != task_id and row.last_task_id == task_id:
        identity_id = row.identity_id
        items = await _read(
            deps,
            session,
            Platform(row.platform),
            row.collection_id,
            task_id,
            identity=str(identity_id) if identity_id is not None else None,
        )
        row = await collection_subscriptions.get(session, subscription_id, lock=True)
        if (
            row.completed_task_id != task_id
            and row.last_task_id == task_id
            and row.identity_id == identity_id
        ):
            await collection_subscriptions.record(session, row, task_id, items)
    return {"count": len(row.items), "new_count": row.new_count}
