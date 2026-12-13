"""Platform queries and durable media operations exposed by DTK MCP.

Platform queries wait briefly for a response and return a result_id on timeout.
Media submissions return a durable task_id that can also open saved material.
"""

from __future__ import annotations

import asyncio
import json
import uuid
from collections.abc import Awaitable
from datetime import UTC, datetime, timedelta
from typing import Annotated, Any, Final, Literal

from mcp.server.mcpserver import Context
from mcp.server.mcpserver.exceptions import ToolError
from mcp.shared.exceptions import MCPError
from mcp.types import CallToolResult, ImageContent, TextContent
from pydantic import Field

from dtk.core.errors import (
    DtkError,
    ErrorCode,
    ForbiddenScope,
    Internal,
    InvalidParam,
    InvalidUrl,
    NotConfigured,
    NotFound,
    QueueFull,
    TaskNotFound,
)
from dtk.core.logging import get_logger
from dtk.core.types import PLATFORM_READ_SCOPES, Platform, Scope, TaskState, UserRole
from dtk.mcp import prose, routing
from dtk.mcp.context import EndpointHealth, McpContext, PoolSnapshot, TaskOutcome
from dtk.mcp.materials import ServiceMaterials
from dtk.platforms.paging import MAX_PAGE_SIZE
from dtk.services import download_requests
from dtk.transcriber import MAX_FRAME_BATCH
from dtk.urls import bilibili_part, first_url, identify, require_content_id

log = get_logger(__name__)

#: Failures whose explanation is incomplete without the endpoint's health: an
#: agent needs to know whether the endpoint is tripped and when it last worked.
_HEALTH_CODES: Final[frozenset[ErrorCode]] = frozenset(
    {
        ErrorCode.ENDPOINT_CIRCUIT_OPEN,
        ErrorCode.IDENTITY_POOL_EXHAUSTED,
        ErrorCode.UPSTREAM_RISK_CONTROL,
        ErrorCode.SIGNING_FAILED,
        # Split out of INTERNAL, which already carried the health; whether the
        # endpoint worked a minute ago is what tells one dead egress from a
        # platform this host cannot reach at all.
        ErrorCode.UPSTREAM_UNREACHABLE,
        ErrorCode.INTERNAL,
    }
)

#: Default window for a metric history query.
HISTORY_DEFAULT_DAYS: Final = 30
#: Ceiling on returned points. A year of five-minute snapshots would drown the
#: agent's context for no gain.
HISTORY_MAX_POINTS: Final = 500
TaskIdArg = Annotated[str, Field(description="Durable media task ID.")]
OptionalTaskIdArg = Annotated[str | None, Field(description="Durable media task ID.")]
TranscriptionIdArg = Annotated[str | None, Field(description="ID of a stored transcription.")]
OptionalPlatformArg = Annotated[str | None, Field(description="douyin, tiktok, or bilibili.")]
ContentIdArg = Annotated[str | None, Field(description="Platform post ID as a string.")]
UrlArg = Annotated[
    str | None, Field(min_length=1, max_length=4096, description="Link or share text.")
]
PartArg = Annotated[int | None, Field(ge=1, le=2**31 - 1, description="Bilibili part number.")]
RefreshArg = Annotated[
    bool, Field(description="Start a fresh revision when no matching work is active.")
]
FrameTime = Annotated[int, Field(ge=0, le=2**53 - 1, strict=True)]

PlatformArg = Annotated[
    str,
    Field(description="Platform to query: 'douyin', 'tiktok' or 'bilibili'."),
]
CursorArg = Annotated[
    str | None,
    Field(
        default=None,
        description=(
            "Opaque cursor from the previous page's 'cursor' field. Omit for the first page; "
            "pass it back unchanged, never parse it."
        ),
    ),
]
#: The platforms whose own ceiling is below the tool set's, as an agent reads them.
_LOWER_CEILINGS = "; ".join(
    f"at most {ceiling} on {platform.value}"
    for platform, ceiling in MAX_PAGE_SIZE.items()
    if ceiling < routing.MAX_COUNT
)

CountArg = Annotated[
    int | None,
    Field(
        default=None,
        description=(
            f"Items per page, {routing.MIN_COUNT}-{routing.MAX_COUNT}; {_LOWER_CEILINGS}. "
            "Omit to use the platform's own default."
        ),
    ),
]


SortArg = Annotated[
    str | None,
    Field(
        default=None,
        description=(
            "'hot' (the default) or 'new'. Only bilibili offers 'new'; douyin and tiktok "
            "rank comments their own way and refuse it. Pass the same value with a later "
            "page's cursor."
        ),
    ),
]


class ToolSet:
    """The tool implementations, bound to one :class:`McpContext`.

    Methods are registered with the MCP server as-is, so their signatures and
    docstrings are the schema and the description an agent sees. The trailing
    ``context`` parameter is the SDK's own handle on the call; it is excluded
    from the schema an agent sees, and it is how a tool reaches the caller the
    transport authenticated.
    """

    def __init__(self, context: McpContext) -> None:
        self._ctx = context

    # -- shared plumbing ---------------------------------------------------

    def _authorize(self, platform: Platform, context: Context | None) -> None:
        """Refuse a platform this caller's key was not granted.

        The transport guard can only check that a key has *some* read scope: the
        platform is inside the JSON-RPC body, not in the headers. Without this
        second check a key scoped to one platform would read the other through
        MCP, which ``/api/v1/{platform}/...`` refuses.
        """
        self._ctx.authorize(platform, _caller(context))

    def _require(
        self,
        context: Context | None,
        *scopes: Scope,
        role: UserRole = UserRole.VIEWER,
    ) -> Any | None:
        from dtk.api.routes.support import ROLE_RANK

        caller = _caller(context)
        if caller is None:
            return None
        caller.require(*scopes)
        if ROLE_RANK[caller.role] < ROLE_RANK[role]:
            raise ForbiddenScope(
                "this operation requires a higher role", details=caller.denial(roles=[role])
            )
        return caller

    def _materials(self) -> ServiceMaterials:
        if self._ctx.materials is None:
            raise NotConfigured("durable media services are not configured")
        return self._ctx.materials

    async def _health(self, endpoint: str | None) -> EndpointHealth | None:
        if not endpoint:
            return None
        try:
            return await self._ctx.pool.endpoint(endpoint)
        except Exception as exc:  # reporting must never mask the failure it explains
            log.warning("mcp.health_lookup_failed", endpoint=endpoint, error=repr(exc))
            return None

    async def _snapshot(self) -> PoolSnapshot | None:
        try:
            return await self._ctx.pool.snapshot()
        except Exception as exc:  # reporting must never mask the failure it explains
            log.warning("mcp.pool_snapshot_failed", error=repr(exc))
            return None

    async def _guarded(self, work: Awaitable[dict[str, Any]]) -> dict[str, Any]:
        """Convert any failure into prose the agent can act on.

        A domain error carries its own code and advice. Anything else is a bug
        or an outage: the SDK would hand the agent a bare "Error executing tool
        X" with nothing to decide on, so it becomes an INTERNAL sentence here.
        The exception itself is logged rather than sent - it may name a host, a
        query or a header, and none of that belongs in a model's context.
        """
        try:
            return await work
        except DtkError as exc:
            endpoint = exc.details.get("endpoint") if exc.details else None
            health = await self._health(endpoint if exc.code in _HEALTH_CODES else None)
            raise ToolError(prose.describe_error(exc, endpoint=endpoint, health=health)) from None
        except (ToolError, MCPError):
            # ToolError already carries prose; MCPError is a protocol-level
            # message the kernel has to answer itself, not a tool failure.
            raise
        except Exception as exc:
            log.exception("mcp.tool_crashed", error=repr(exc))
            raise ToolError(
                prose.describe(
                    ErrorCode.INTERNAL,
                    "the request failed inside dtk rather than at the platform",
                )
            ) from None

    async def _settle(self, outcome: TaskOutcome, endpoint: str) -> dict[str, Any]:
        """Unwrap a finished task, or raise its failure as prose."""
        where = outcome.endpoint or endpoint
        if outcome.state is TaskState.FAILED or outcome.error is not None:
            code_text = str((outcome.error or {}).get("code") or ErrorCode.INTERNAL.value)
            try:
                code = ErrorCode(code_text)
            except ValueError:
                code = ErrorCode.INTERNAL
            health = await self._health(where if code in _HEALTH_CODES else None)
            raise ToolError(prose.describe_task_error(outcome.error, endpoint=where, health=health))
        if outcome.expired:
            # An empty success would read as "this post has no data".
            raise ToolError(prose.expired_result_message(outcome.task_id, where or None))
        return outcome.result or {}

    async def _run(
        self, endpoint: str, params: dict[str, Any], *, is_demo: bool = False
    ) -> tuple[dict[str, Any] | None, str, float]:
        """Submit, then wait.

        Returns ``(payload, task_id, timeout)``; payload is ``None`` only when
        the wait timed out and the work is still going. The timeout travels back
        with it so the message quotes the wait that actually happened, not the
        one a hot reload installed in the meantime.
        """
        task_id = await self._ctx.tasks.submit(endpoint, params, is_demo=is_demo)
        timeout = self._ctx.tool_timeout
        outcome = await self._ctx.tasks.wait(task_id, timeout)
        if outcome is None or not outcome.settled:
            log.info("mcp.tool_timeout", endpoint=endpoint, task_id=task_id, timeout=timeout)
            return None, task_id, timeout
        return await self._settle(outcome, endpoint), task_id, timeout

    async def _pending(self, task_id: str, endpoint: str, timeout: float) -> dict[str, Any]:
        snapshot = await self._snapshot()
        return {
            "status": "pending",
            "result_id": task_id,
            "message": prose.timeout_message(task_id, timeout, snapshot, endpoint=endpoint),
        }

    async def _fetch(
        self,
        endpoint: str,
        params: dict[str, Any],
        extra: dict[str, Any],
        *,
        context: Context | None = None,
    ) -> dict[str, Any]:
        # A demo key reaches these tools too. Unmarked, its tasks were archived
        # and logged like an operator's and outlived the demo retention window,
        # which the REST routes and the media tools already mark.
        is_demo = getattr(_caller(context), "role", None) is UserRole.DEMO
        payload, task_id, timeout = await self._run(endpoint, params, is_demo=is_demo)
        if payload is None:
            return await self._pending(task_id, endpoint, timeout)
        data, meta = _unwrap(payload)
        answer = {"status": "ok", **extra, "data": data}
        if endpoint == routing.PARSE_ENDPOINT and isinstance(meta.get("parsed_url"), dict):
            parsed = meta["parsed_url"]
            self._authorize(routing.coerce_platform(parsed["platform"]), context)
            answer.update(parsed)
        if meta.get("cached") is not None:
            # Worth one word: a cached answer may be minutes old, and an agent
            # comparing two calls should know which one cost a real request.
            answer["cached"] = bool(meta["cached"])
        if meta.get("guest_fallback"):
            # An agent reading an author's feed takes the first item to be the
            # newest post; from a guest, on Douyin, it is not. On Bilibili's
            # comments a guest sees three.
            answer["guest_fallback"] = True
            answer["note"] = prose.guest_fallback_note(endpoint)
        return answer

    # -- tools -------------------------------------------------------------

    async def parse_url(
        self,
        url: Annotated[
            str,
            Field(
                description=(
                    "A Douyin, TikTok or Bilibili link, or the share text containing one. Short links "
                    "(v.douyin.com, vm.tiktok.com, b23.tv) are followed automatically."
                )
            ),
        ],
        context: Context | None = None,
    ) -> dict[str, Any]:
        """Fetch whatever a Douyin, TikTok or Bilibili link points at.

        The entry point to use when you have a link rather than an id: it works
        out the platform and the resource type itself and returns the normalized
        post or author - or, for a link to one, the sound, the hashtag or the
        live room (with its pull URLs while it is on). Short links are expanded
        server-side.
        """
        return await self._guarded(self._parse_url(url, context))

    async def _parse_url(self, url: str, context: Context | None = None) -> dict[str, Any]:
        candidate = first_url(url or "")
        if candidate is None:
            raise InvalidUrl(
                "no URL was found in the input",
                details={"reason": "no_url"},
            )
        kind = identify(candidate)
        if not kind.allowed or kind.platform is None:
            raise InvalidUrl(
                "that link is not a supported Douyin, TikTok or Bilibili URL",
                details={"reason": "host_not_allowed"},
            )
        self._authorize(kind.platform, context)

        endpoint, params = routing.route_url(kind)
        params["describe_url"] = True
        return await self._fetch(
            endpoint,
            params,
            {
                "platform": kind.platform.value,
                "resource": kind.resource.value,
                "url": kind.url,
            },
            context=context,
        )

    async def get_video(
        self,
        platform: OptionalPlatformArg = None,
        content_id: ContentIdArg = None,
        task_id: OptionalTaskIdArg = None,
        part: PartArg = None,
        context: Context | None = None,
    ) -> dict[str, Any]:
        """Get post details, platform CDN video URLs and any saved DTK file link.

        Pass task_id alone or platform and content_id with an optional Bilibili part.
        With platform read access, check post.data.media.video.url for direct playback
        and post.data.media.video.urls for mirrors. No prior DTK download or transcript
        is needed. CDN links expire. Send post.data.media.access.referer as the Referer
        header when present. If post.data.media.access.session_bound is true, the CDN
        may require the original session.

        If post.state is pending, pass post.result_id to get_task as result_id.
        Separately, download.download_url is a temporary link to a file already
        saved in DTK, available with media read access.
        """
        return await self._guarded(self._get_video(platform, content_id, task_id, part, context))

    async def _get_video(
        self,
        platform: str | None,
        content_id: str | None,
        task_id: str | None,
        part: int | None,
        context: Context | None,
    ) -> dict[str, Any]:
        caller = _caller(context)
        can_read_media = caller is None or caller.permits(Scope.MEDIA_READ)
        reference = None
        if task_id is not None:
            if any(value is not None for value in (platform, content_id, part)):
                raise InvalidParam(
                    "provide task_id or platform and content_id, with optional Bilibili part"
                )
            reference, platform, content_id, part = await self._materials().reference(
                _uuid(task_id, "task_id")
            )

        if platform is None or content_id is None:
            raise InvalidParam("provide task_id or platform and content_id")
        target = routing.coerce_platform(platform)
        try:
            self._authorize(target, context)
        except ForbiddenScope:
            if caller is None or not can_read_media:
                raise
            can_read_post = False
        else:
            can_read_post = True
        identifier = require_content_id(content_id, platform=target, field="content_id")
        if target is not Platform.BILIBILI and task_id is not None:
            part = None
        selected = download_requests.resolve_part(target, part, None)

        download = {"state": "forbidden"}
        if can_read_media:
            download = {"state": "not_saved"}
            if self._ctx.materials is not None:
                if reference is None:
                    reference = await self._ctx.materials.find_reference(
                        target, identifier, selected
                    )
                request = _request(context)
                download = await self._ctx.materials.saved_download(
                    _uuid(reference, "task_id") if reference else None,
                    target,
                    identifier,
                    selected,
                    base_url=str(request.base_url).rstrip("/") if request is not None else "",
                )
        post = (
            await self._video_post(target, identifier, selected, context)
            if can_read_post
            else {"state": "forbidden"}
        )
        return {
            "platform": target.value,
            "content_id": identifier,
            "part": (selected or 1) if target is Platform.BILIBILI else None,
            "task_id": reference,
            "post": post,
            "download": download,
        }

    async def _video_post(
        self,
        platform: Platform,
        content_id: str,
        part: int | None,
        context: Context | None,
    ) -> dict[str, Any]:
        endpoint, params = routing.build_task(
            platform, routing.Capability.CONTENT_DETAIL, content_id
        )
        if part is not None:
            params["part"] = part
        try:
            result = await self._guarded(self._fetch(endpoint, params, {}, context=context))
        except ToolError as exc:
            return {"state": "failed", "error": str(exc)}
        state = "pending" if result.pop("status") == "pending" else "done"
        return {"state": state, **result}

    async def get_user(
        self,
        platform: PlatformArg,
        uid: Annotated[
            str,
            Field(
                description=(
                    "Douyin: the sec_user_id (starts with 'MS4wLjAB'). TikTok: the secUid, or "
                    "the @handle if that is all you have. Bilibili: the numeric mid."
                )
            ),
        ],
        context: Context | None = None,
    ) -> dict[str, Any]:
        """Get an author profile.

        The returned 'uid' is the stable key for that author; pass it to
        list_user_posts. A TikTok @handle can change, so prefer the uid from
        this result over the handle for any follow-up call.
        """
        return await self._guarded(self._get_user(platform, uid, context))

    async def _get_user(
        self, platform: str, uid: str, context: Context | None = None
    ) -> dict[str, Any]:
        target = routing.coerce_platform(platform)
        self._authorize(target, context)
        identifier = routing.require_text(uid, "uid")
        endpoint, params = routing.build_task(target, routing.Capability.AUTHOR_PROFILE, identifier)
        result = await self._fetch(endpoint, params, {}, context=context)
        if result["status"] == "ok":
            result.update(_profile(target, result["data"], asked_uid=identifier))
        return result

    async def list_user_posts(
        self,
        platform: PlatformArg,
        uid: Annotated[
            str,
            Field(
                description=(
                    "The author's stable id: Douyin sec_user_id, TikTok secUid, Bilibili mid. "
                    "A TikTok @handle is not accepted here - call get_user first to obtain the "
                    "uid."
                )
            ),
        ],
        cursor: CursorArg = None,
        count: CountArg = None,
        context: Context | None = None,
    ) -> dict[str, Any]:
        """List an author's posts, one page at a time.

        The result carries 'cursor' and 'has_more'; pass the cursor back
        unchanged for the next page. Stop when 'has_more' is false.
        """
        return await self._guarded(self._list_user_posts(platform, uid, cursor, count, context))

    async def _list_user_posts(
        self,
        platform: str,
        uid: str,
        cursor: str | None,
        count: int | None,
        context: Context | None = None,
    ) -> dict[str, Any]:
        target = routing.coerce_platform(platform)
        self._authorize(target, context)
        identifier = routing.require_text(uid, "uid")
        endpoint, params = routing.build_task(
            target, routing.Capability.AUTHOR_POSTS, identifier, cursor=cursor, count=count
        )
        return await self._fetch(
            endpoint, params, {"platform": target.value, "uid": identifier}, context=context
        )

    async def list_comments(
        self,
        platform: PlatformArg,
        content_id: Annotated[
            str, Field(description="The post id whose top-level comments you want.")
        ],
        cursor: CursorArg = None,
        count: CountArg = None,
        sort: SortArg = "hot",
        context: Context | None = None,
    ) -> dict[str, Any]:
        """List the top-level comments on a post, one page at a time.

        The result carries 'cursor' and 'has_more'; pass the cursor back
        unchanged for the next page.
        """
        return await self._guarded(
            self._list_comments(platform, content_id, cursor, count, sort, context)
        )

    async def _list_comments(
        self,
        platform: str,
        content_id: str,
        cursor: str | None,
        count: int | None,
        sort: str | None = None,
        context: Context | None = None,
    ) -> dict[str, Any]:
        target = routing.coerce_platform(platform)
        self._authorize(target, context)
        identifier = routing.require_text(content_id, "content_id")
        endpoint, params = routing.build_task(
            target,
            routing.Capability.COMMENTS,
            identifier,
            cursor=cursor,
            count=count,
            sort=routing.coerce_sort(sort),
        )
        return await self._fetch(
            endpoint, params, {"platform": target.value, "content_id": identifier}, context=context
        )

    async def get_content_history(
        self,
        platform: PlatformArg,
        content_id: Annotated[
            str,
            Field(
                description=(
                    "A post id, or an author id for follower history. Only ids this instance "
                    "has fetched before have any history."
                )
            ),
        ],
        since: Annotated[
            str | None,
            Field(
                default=None,
                description=(
                    "ISO 8601 date or timestamp, for example '2026-01-15' or "
                    f"'2026-01-15T00:00:00Z'. Defaults to the last {HISTORY_DEFAULT_DAYS} days."
                ),
            ),
        ] = None,
        context: Context | None = None,
    ) -> dict[str, Any]:
        """Read the recorded metric history for one post or author.

        Answers "how did this grow" from snapshots already stored locally: it
        makes no upstream request and costs no identity quota. Metrics the
        platform did not report are null, never zero - a null is missing data,
        a zero is a real measurement. Points come back oldest first; when there
        are more than fit, the most recent ones are kept and 'truncated' is
        true, so widen 'since' only if you need the earlier part of the curve.
        """
        return await self._guarded(self._get_content_history(platform, content_id, since, context))

    async def _get_content_history(
        self, platform: str, content_id: str, since: str | None, context: Context | None = None
    ) -> dict[str, Any]:
        target = routing.coerce_platform(platform)
        self._authorize(target, context)
        identifier = routing.require_text(content_id, "content_id")
        start = _parse_since(since)
        points = await self._ctx.history.history(
            target, identifier, since=start, limit=HISTORY_MAX_POINTS + 1
        )
        count = len(points)
        points = points[-HISTORY_MAX_POINTS:]
        return {
            "status": "ok",
            "platform": target.value,
            "content_id": identifier,
            "since": start.isoformat(),
            "point_count": len(points),
            "truncated": count > HISTORY_MAX_POINTS,
            "points": [point.as_dict() for point in points],
        }

    async def pool_status(self, context: Context | None = None) -> dict[str, Any]:
        """Report identity-pool and endpoint health.

        Call this when a request failed or timed out and you need to decide
        whether to wait, to try a different platform, or to stop. It reports
        counts and circuit states only; no credential is ever exposed.
        """
        return await self._guarded(self._pool_status(context))

    async def _pool_status(self, context: Context | None = None) -> dict[str, Any]:
        caller = _caller(context)
        if caller is not None and not caller.permits(*PLATFORM_READ_SCOPES):
            raise ForbiddenScope(
                "this credential lacks platform read access",
                details=caller.denial(scopes=PLATFORM_READ_SCOPES),
            )
        snapshot = await self._ctx.pool.snapshot()
        return {
            "status": "ok",
            "observed_at": snapshot.observed_at.isoformat(),
            "identities": {
                platform: dict(states) for platform, states in snapshot.identities.items()
            },
            "usable_identities": snapshot.usable(),
            "endpoints": [
                {
                    "endpoint": entry.endpoint,
                    "state": entry.state,
                    "retry_after_seconds": entry.retry_after_seconds,
                    "reason": entry.reason,
                    "requests_recent": entry.total,
                    "ok_recent": entry.ok,
                    "risk_control_recent": entry.risk,
                    "last_success_at": (
                        entry.last_success_at.isoformat() if entry.last_success_at else None
                    ),
                }
                for entry in snapshot.endpoints
            ],
            "summary": prose.summarize_pool(snapshot),
        }

    async def download_media(
        self,
        url: UrlArg = None,
        platform: OptionalPlatformArg = None,
        content_id: ContentIdArg = None,
        part: PartArg = None,
        refresh: RefreshArg = False,
        context: Context | None = None,
    ) -> dict[str, Any]:
        """Store a video or image album and return its durable task_id."""
        return await self._guarded(
            self._download_media(url, platform, content_id, part, refresh, context)
        )

    async def _download_media(
        self,
        url: str | None,
        platform: str | None,
        content_id: str | None,
        part: int | None,
        refresh: bool,
        context: Context | None,
    ) -> dict[str, Any]:
        caller = self._require(context, Scope.MEDIA_WRITE, role=UserRole.OPERATOR)
        if url is not None and (platform is not None or content_id is not None):
            raise InvalidParam("provide url or platform and content_id")
        if url is not None:
            url, linked_part = await self._download_url(
                url,
                requested_by=caller.api_key_id if caller else None,
            )
            if part is None:
                part = linked_part or bilibili_part(url)
        target, identifier = download_requests.resolve_target(
            url=url,
            platform=routing.coerce_platform(platform) if platform is not None else None,
            content_id=content_id,
        )
        if target is Platform.BILIBILI:
            identifier = require_content_id(identifier, platform=target)
        selected = download_requests.resolve_part(target, part, None)
        return await self._materials().download(
            target,
            identifier,
            selected,
            refresh=refresh,
            requested_by=caller.api_key_id if caller else None,
        )

    async def _download_url(
        self, url: str, *, requested_by: uuid.UUID | None
    ) -> tuple[str, int | None]:
        kind = identify(first_url(url) or url)
        link_part = bilibili_part(url) if kind.platform is Platform.BILIBILI else None
        if not kind.needs_expansion or not kind.url:
            return url, link_part
        result_id = await self._ctx.tasks.submit_short_link(
            kind.url,
            config=self._ctx.config(),
            requested_by=requested_by,
        )
        outcome = await self._ctx.tasks.wait(result_id, min(20, self._ctx.tool_timeout))
        if outcome is None or not outcome.settled:
            raise QueueFull(
                "the short link is still being resolved; retry the submission", retry_after=2
            )
        data, _ = _unwrap(await self._settle(outcome, routing.PARSE_ENDPOINT))
        if not isinstance(data, dict) or not isinstance(data.get("url"), str):
            raise Internal("the short-link worker returned no video URL")
        return data["url"], link_part

    async def transcribe_video(
        self,
        task_id: TaskIdArg,
        refresh: RefreshArg = False,
        context: Context | None = None,
    ) -> dict[str, Any]:
        """Transcribe a saved video. Refresh returns a new task_id for the new revision."""
        return await self._guarded(self._transcribe_video(task_id, refresh, context))

    async def _transcribe_video(
        self,
        task_id: str,
        refresh: bool,
        context: Context | None,
    ) -> dict[str, Any]:
        caller = self._require(context, Scope.TRANSCRIPTION_WRITE, role=UserRole.OPERATOR)
        status = await self._materials().transcribe(
            _uuid(task_id, "task_id"),
            refresh=refresh,
            requested_by=caller.api_key_id if caller else None,
        )
        return {name: status[name] for name in ("task_id", "transcription")}

    async def get_task(
        self,
        task_id: OptionalTaskIdArg = None,
        result_id: Annotated[
            str | None, Field(description="Result ID from a pending platform query.")
        ] = None,
        wait_seconds: Annotated[
            int, Field(ge=0, le=45, description="Maximum seconds to wait.")
        ] = 0,
        stage: Annotated[
            Literal["download", "transcription"], Field(description="Durable stage to wait for.")
        ] = "download",
        context: Context | None = None,
    ) -> dict[str, Any]:
        """Check or wait for a durable media task, or collect a pending platform result."""
        return await self._guarded(self._get_task(task_id, result_id, wait_seconds, stage, context))

    async def _get_task(
        self,
        task_id: str | None,
        result_id: str | None,
        wait_seconds: int,
        stage: str,
        context: Context | None,
    ) -> dict[str, Any]:
        if (task_id is None) == (result_id is None):
            raise InvalidParam("provide exactly one of task_id or result_id")
        if result_id is not None:
            if stage != "download":
                raise InvalidParam("stage is available with task_id")
            return await self._get_result(result_id, wait_seconds, context)
        self._require(context, Scope.MEDIA_READ, Scope.MEDIA_WRITE)
        identifier = _uuid(task_id, "task_id")
        materials = self._materials()
        if wait_seconds == 0:
            return await materials.status(identifier)
        latest = await materials.status(identifier, progress=False)
        try:
            async with asyncio.timeout(wait_seconds):
                while latest[stage]["state"] in ("queued", "running"):
                    await asyncio.sleep(0.5)
                    latest = await materials.status(identifier)
        except TimeoutError:
            final = await materials.status(identifier, progress=False)
            for name in ("download", "transcription"):
                if final[name]["state"] == latest[name]["state"] and "progress" in latest[name]:
                    final[name]["progress"] = latest[name]["progress"]
            return final
        return latest

    async def _get_result(
        self,
        result_id: str,
        wait_seconds: int,
        context: Context | None,
    ) -> dict[str, Any]:
        outcome = await self._ctx.tasks.result(result_id)
        platform = _platform_of(outcome.endpoint)
        if platform is not None:
            self._authorize(platform, context)
        self._authorize_task(outcome.endpoint, context)
        if outcome.endpoint == routing.PARSE_ENDPOINT and isinstance(outcome.source_url, str):
            source = identify(outcome.source_url)
            if source.platform is not None:
                self._authorize(source.platform, context)
        if outcome.pinned:
            self._authorize_pinned(context)
        caller = _caller(context)
        if caller is not None and caller.role is UserRole.DEMO and not outcome.is_demo:
            raise TaskNotFound("no such task, or its result has expired")
        if not outcome.settled and wait_seconds > 0:
            waited = None
            try:
                async with asyncio.timeout(wait_seconds):
                    waited = await self._ctx.tasks.wait(result_id, wait_seconds)
            except TimeoutError:
                pass
            outcome = waited or await self._ctx.tasks.result(result_id)
        answer = {"result_id": result_id, "state": outcome.state.value}
        if not outcome.settled:
            return answer
        if outcome.state is TaskState.FAILED:
            return {**answer, "error": _task_error(outcome)}
        payload = await self._settle(outcome, "")
        data, meta = _unwrap(payload)
        if outcome.endpoint == routing.PARSE_ENDPOINT:
            parsed = meta.get("parsed_url")
            if isinstance(parsed, dict):
                self._authorize(routing.coerce_platform(parsed["platform"]), context)
                data = {**parsed, "data": data}
            elif isinstance(meta.get("platform"), str):
                self._authorize(routing.coerce_platform(meta["platform"]), context)
        platform = _platform_of(outcome.endpoint)
        if (
            platform is not None
            and outcome.endpoint
            and outcome.endpoint.endswith(".author_profile")
        ):
            data = _profile(platform, data)
        return {**answer, "result": data}

    def _authorize_task(self, endpoint: str | None, context: Context | None) -> None:
        from dtk.api.routes.operations import role_for_task, scopes_for_task

        self._require(context, *scopes_for_task(endpoint or ""), role=role_for_task(endpoint or ""))

    def _authorize_pinned(self, context: Context | None) -> None:
        caller = _caller(context)
        if caller is None:
            return
        from dtk.api.routes.support import POOL_ROLE, POOL_SCOPES, handles_credentials

        if not handles_credentials(caller):
            raise ForbiddenScope(
                "reading this task requires a higher role",
                details=caller.denial(scopes=POOL_SCOPES, roles=[POOL_ROLE]),
            )

    async def get_transcript(
        self,
        task_id: OptionalTaskIdArg = None,
        transcription_id: TranscriptionIdArg = None,
        start_ms: Annotated[
            int | None, Field(ge=0, le=2**53 - 1, description="Window start in ms.")
        ] = None,
        end_ms: Annotated[
            int | None, Field(gt=0, le=2**53 - 1, description="Window end in ms, exclusive.")
        ] = None,
        offset: Annotated[
            int | None, Field(ge=0, le=2**53 - 1, description="Matching segments to skip.")
        ] = None,
        limit: Annotated[
            int | None, Field(ge=1, le=200, description="Matching segments per page.")
        ] = None,
        format: Annotated[
            Literal["json", "markdown"],
            Field(description="Include timestamped Markdown when selected."),
        ] = "json",
        context: Context | None = None,
    ) -> dict[str, Any]:
        """Read transcript text and timed segments. Continue a page with page.next_offset."""
        return await self._guarded(
            self._get_transcript(
                task_id,
                transcription_id,
                context,
                start_ms=start_ms,
                end_ms=end_ms,
                offset=offset,
                limit=limit,
                format=format,
            )
        )

    async def _get_transcript(
        self,
        task_id: str | None,
        transcription_id: str | None,
        context: Context | None,
        **options: Any,
    ) -> dict[str, Any]:
        self._require(context, Scope.TRANSCRIPTION_READ, Scope.TRANSCRIPTION_WRITE)
        task, transcript = _material_ids(task_id, transcription_id)
        return await self._materials().transcript(task, transcript, **options)

    async def get_frames(
        self,
        task_id: OptionalTaskIdArg = None,
        transcription_id: TranscriptionIdArg = None,
        at_ms: Annotated[
            list[FrameTime] | None,
            Field(
                min_length=1,
                max_length=MAX_FRAME_BATCH,
                description="Playback times in milliseconds, in order.",
            ),
        ] = None,
        frame_id: Annotated[
            str | None, Field(description="Original archived frame ID. Requires task_id.")
        ] = None,
        context: Context | None = None,
    ) -> CallToolResult:
        """Read up to six JPEGs. Each successful frame has a content_index in the response."""
        metadata = await self._guarded(
            self._get_frames(task_id, transcription_id, at_ms, frame_id, context)
        )
        images: list[ImageContent] = []
        for item in metadata["frames"]:
            jpeg = item.pop("jpeg_base64", None)
            if jpeg is not None:
                item["content_index"] = len(images) + 1
                images.append(ImageContent(data=jpeg, mime_type="image/jpeg", type="image"))
        return CallToolResult(
            content=[TextContent(text=json.dumps(metadata), type="text"), *images],
            structured_content=metadata,
        )

    async def _get_frames(
        self,
        task_id: str | None,
        transcription_id: str | None,
        at_ms: list[int] | None,
        frame_id: str | None,
        context: Context | None,
    ) -> dict[str, Any]:
        self._require(context, Scope.MEDIA_READ)
        task, transcript = _material_ids(task_id, transcription_id)
        if (at_ms is None) == (frame_id is None) or (frame_id is not None and task is None):
            raise InvalidParam("provide at_ms, or task_id with an archived frame_id")
        if transcript is not None:
            self._require(context, Scope.TRANSCRIPTION_READ, Scope.TRANSCRIPTION_WRITE)
        return await self._materials().frames(
            task,
            transcript,
            at_ms=at_ms,
            frame_id=_uuid(frame_id, "frame_id") if frame_id is not None else None,
        )

    async def list_collections(self, context: Context | None = None) -> dict[str, Any]:
        """List configured DTK collections. Match platform and name, then use id as subscription_id in collection.ready. Ask if several match."""
        return await self._guarded(self._list_collections(context))

    async def _list_collections(self, context: Context | None) -> dict[str, Any]:
        from dtk.services.mcp_events import collections

        self._require(context, Scope.COLLECTION_SUBSCRIBE)
        return await collections()

    async def get_article(
        self,
        content_id: Annotated[
            str, Field(pattern=r"^[0-9]{1,32}$", description="Saved Douyin article content ID.")
        ],
        context: Context | None = None,
    ) -> dict[str, Any]:
        """Read original Markdown of a saved Douyin article."""
        return await self._guarded(self._get_article(content_id, context))

    async def _get_article(self, content_id: str, context: Context | None) -> dict[str, Any]:
        self._require(context, Scope.ARCHIVE_READ)
        return await self._materials().article(content_id)


def _uuid(value: str | None, field: str) -> uuid.UUID:
    try:
        return uuid.UUID(value or "")
    except ValueError:
        raise InvalidParam(f"{field} must be a valid UUID") from None


def _material_ids(
    task_id: str | None,
    transcription_id: str | None,
) -> tuple[uuid.UUID | None, uuid.UUID | None]:
    if (task_id is None) == (transcription_id is None):
        raise InvalidParam("provide exactly one of task_id or transcription_id")
    return (
        _uuid(task_id, "task_id") if task_id is not None else None,
        _uuid(transcription_id, "transcription_id") if transcription_id is not None else None,
    )


def _task_error(outcome: TaskOutcome) -> dict[str, Any]:
    error = outcome.error or {}
    return {
        "code": str(error.get("code") or ErrorCode.INTERNAL.value),
        "message": prose.describe_task_error(outcome.error, endpoint=outcome.endpoint),
    }


def _profile(platform: Platform, data: Any, asked_uid: str | None = None) -> dict[str, Any]:
    profile = data if isinstance(data, dict) else {}
    uid = profile.get("sec_uid" if platform is Platform.TIKTOK else "uid")
    if not uid and asked_uid is not None and not asked_uid.startswith("@"):
        uid = asked_uid
    if not isinstance(uid, str) or not uid:
        raise NotFound("the platform returned no stable author uid")
    return {"platform": platform.value, "uid": uid, "data": data}


def _request(context: Context | None) -> Any | None:
    """The principal the transport authenticated, when there is one.

    Over streamable-http the SDK carries the Starlette request on the call
    context, and :class:`dtk.mcp.http.ApiKeyGuard` has already put the resolved
    principal on its state. On stdio there is no request and no principal, and
    the authorizer treats that as the local process owner.
    """
    if context is None:
        return None
    try:
        request = context.request_context.request
    except (AttributeError, ValueError):  # no request context on this transport
        return None
    return request


def _caller(context: Context | None) -> Any | None:
    return getattr(getattr(_request(context), "state", None), "principal", None)


def _platform_of(endpoint: str | None) -> Platform | None:
    """The platform an endpoint name belongs to, if it names one.

    ``douyin.author_posts`` does; the logical ``parse`` endpoint does not,
    because which platform it touches is only settled once the URL is followed.
    """
    if not endpoint or "." not in endpoint:
        return None
    try:
        return Platform(endpoint.split(".", 1)[0])
    except ValueError:
        return None


def _unwrap(payload: dict[str, Any]) -> tuple[Any, dict[str, Any]]:
    """Separate the model from the task envelope.

    The worker stores ``{"data": ..., "meta": {...}}``. An agent wants the model;
    handing it a result nested one level deeper than the schema describes is a
    reliable way to make it give up. A payload without that shape is passed
    through unchanged.
    """
    if isinstance(payload, dict) and "data" in payload:
        meta = payload.get("meta")
        return payload["data"], meta if isinstance(meta, dict) else {}
    return payload, {}


def _parse_since(since: str | None) -> datetime:
    if since is None or not since.strip():
        return datetime.now(UTC) - timedelta(days=HISTORY_DEFAULT_DAYS)
    text = since.strip().replace("Z", "+00:00")
    try:
        parsed = datetime.fromisoformat(text)
    except ValueError:
        raise InvalidParam(
            "since must be an ISO 8601 date or timestamp, for example '2026-01-15'",
            details={"field": "since", "value": since},
        ) from None
    return parsed if parsed.tzinfo is not None else parsed.replace(tzinfo=UTC)


#: Tool name -> the :class:`ToolSet` method implementing it. The registry is
#: explicit so a method added to the class does not silently become a tool.
TOOL_METHODS: Final[tuple[str, ...]] = (
    "parse_url",
    "get_video",
    "get_user",
    "list_user_posts",
    "list_comments",
    "get_content_history",
    "pool_status",
    "download_media",
    "transcribe_video",
    "get_task",
    "get_transcript",
    "get_frames",
    "get_article",
    "list_collections",
)


__all__ = [
    "HISTORY_DEFAULT_DAYS",
    "HISTORY_MAX_POINTS",
    "TOOL_METHODS",
    "ToolSet",
]
