"""MCP Events on the same authenticated HTTP transport as the DTK tools."""

from __future__ import annotations

import json
import secrets
from collections.abc import Callable
from datetime import timedelta
from typing import Any, Literal
from uuid import UUID, uuid4

from mcp.server.extension import Extension, MethodBinding
from mcp.shared.exceptions import MCPError
from mcp.types import RequestParams
from pydantic import BaseModel, ConfigDict, Field, ValidationError

from dtk.core.crypto import Cipher
from dtk.core.db import session_scope
from dtk.core.errors import DtkError
from dtk.core.types import Scope, UserRole
from dtk.db.models import CollectionSubscription
from dtk.services import mcp_callback, mcp_events


class Source(BaseModel):
    model_config = ConfigDict(extra="forbid")
    subscription_id: UUID = Field(
        description="Use the id returned by list_collections for this DTK collection, not the platform folder ID."
    )


class Target(BaseModel):
    mode: Literal["webhook"]
    url: str = Field(min_length=1, max_length=4096, repr=False)
    secret: str | None = Field(default=None, max_length=100, repr=False)


class Registration(BaseModel):
    name: Literal["collection.ready"]
    arguments: Source
    delivery: Target
    ttl_ms: int = Field(default=86400000, gt=0, le=2**53 - 1, alias="ttlMs", strict=True)
    cursor: None = None


class EventData(BaseModel):
    subscription_id: UUID
    collection_name: str
    platform: str
    content_kind: str
    content_id: str
    title: str
    mode: str
    task_id: UUID | None = None
    transcription_status: str | None = None


def authorized(ctx: Any) -> bool:
    principal = getattr(getattr(ctx.request, "state", None), "principal", None)
    return bool(
        principal
        and principal.api_key_id
        and principal.role != UserRole.DEMO
        and principal.permits(Scope.COLLECTION_SUBSCRIBE)
    )


async def advertise(ctx: Any, call_next: Any) -> Any:
    result = await call_next(ctx)
    if ctx.method not in ("initialize", "server/discover") or not authorized(ctx):
        return result
    body = (
        result if isinstance(result, dict) else result.model_dump(by_alias=True, exclude_none=True)
    )
    return {**body, "capabilities": {**body["capabilities"], "events": {}}}


async def verify(url: str, secret: str, subscription_id: str) -> None:
    challenge = secrets.token_urlsafe(32)
    mcp_callback.signing_key(secret)
    status, body = await mcp_callback.send_signed(
        url,
        subscription_id,
        "msg_verification_" + secrets.token_hex(16),
        {"type": "verification", "challenge": challenge},
        [secret],
        read_challenge=True,
    )
    if 200 <= status < 300:
        reply = json.loads(body)
        if isinstance(reply, dict) and reply.get("challenge") == challenge:
            return
    raise mcp_callback.CallbackError("challenge_failed")


class CollectionEvents(Extension):
    identifier = "dev.dtk/collection-events"

    def __init__(self, cipher: Callable[[], Cipher]) -> None:
        self._cipher = cipher

    def methods(self) -> list[MethodBinding]:
        return [
            MethodBinding(method, RequestParams, self.handle)
            for method in ("events/list", "events/subscribe", "events/unsubscribe")
        ]

    async def handle(self, ctx: Any, params: Any) -> dict[str, Any]:
        if not authorized(ctx):
            raise MCPError(-32003, "collection:subscribe required")
        if ctx.method == "events/list":
            return {
                "events": [
                    {
                        "name": mcp_events.EVENT,
                        "delivery": ["webhook"],
                        "description": "A new item reached the configured stage. Call list_collections first and match platform and name. Read video material by task_id or saved article by content_id. Watch-only events have metadata only.",
                        "inputSchema": Source.model_json_schema(),
                        "payloadSchema": EventData.model_json_schema(),
                    }
                ]
            }
        key_id = ctx.request.state.principal.api_key_id
        try:
            request = Registration.model_validate(ctx.params)
            folder_id = request.arguments.subscription_id
            url = request.delivery.url
            secret = request.delivery.secret if ctx.method == "events/subscribe" else None
            mcp_callback.callback_url(url)
            cipher: Cipher = self._cipher()
            candidate = uuid4()
            if ctx.method == "events/subscribe":
                if not secret:
                    raise MCPError(-32602, "missing signing secret")
                async with session_scope() as session:
                    if await session.get(CollectionSubscription, folder_id) is None:
                        raise MCPError(-32602, "unknown collection subscription")
                    current = await mcp_events.find_target(session, key_id, folder_id, url)
                if current is not None:
                    candidate = current
                await verify(url, secret, str(candidate))
            async with session_scope() as session:
                sub = await mcp_events.register(
                    session,
                    cipher,
                    key_id,
                    folder_id,
                    url,
                    secret,
                    timedelta(milliseconds=min(request.ttl_ms, 86400000)),
                    candidate,
                )
            if sub is None:
                return {}
            return {
                "id": str(sub.id),
                "refreshBefore": sub.expires_at.isoformat(),
                "cursor": None,
                "truncated": False,
            }
        except mcp_callback.CallbackError as exc:
            raise MCPError(-32015, "Callback verification failed", {"reason": exc.reason}) from None
        except (ValidationError, ValueError, DtkError, RecursionError):
            raise MCPError(-32602, "Invalid collection event parameters") from None
