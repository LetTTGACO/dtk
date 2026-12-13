# MCP and AI agents

> **[DTK](https://github.com/LetTTGACO/dtk)** —
> a self-hosted Douyin, TikTok and Bilibili data API: REST, MCP and a web
> console, with an identity pool that maintains itself.
> [All docs](../README.md) · [中文](../zh/12-mcp.md)

This page shows you how to point an AI client — Claude Code, Claude Desktop, Codex CLI, Cherry Studio, or anything else that speaks MCP — at your own instance, what the 14 tools do, and how to read what comes back. After this you should be able to configure a client, verify the connection with `curl`, and recognise the two mistakes that account for most failed connections.

## What the MCP endpoint is

This guide covers the built-in MCP service at `/mcp/`. It runs inside the API process. REST, MCP and the CLI share the service layer, so tool calls go straight to the scheduler, the identity pool and the response cache.

The practical consequences:

- A tool call spends the identity pool exactly as the equivalent REST call would. It is metered by the same per-key rate limit, it lands in the same request log, and it is subject to the same circuit breaker.
- A cached answer is served from the same cache. If your agent asks for a post that a console user fetched two minutes ago, no upstream request happens.
- Changing a runtime setting (for example `api.mcp_tool_timeout`) reaches the MCP server without a restart, because the tools read the config through a hot-reloaded callable.

The default [Docker Compose deployment](./02-installation.md) includes all 14 tools at `/mcp/`. Enable the downloader and transcriber profiles to run download and transcription jobs. The two write tools, `download_media` and `transcribe_video`, each require their own write scope. `pool_status` reports aggregate health, without exposing identities, cookies or proxy credentials.

## The endpoint address

| Property | Value |
| --- | --- |
| Transport | streamable-http |
| Path | `/mcp/` — mounted on the API process, beside `/api/v1` |
| URL with the default compose binding | `http://127.0.0.1:8000/mcp/` |
| Session mode | stateless: no `Mcp-Session-Id` to keep, no `initialize` handshake required before a call |
| Authentication | an API key, in `Authorization: Bearer …` or `X-API-Key: …` |
| Required `Accept` | `application/json` |
| Server name / version | `dtk` / the installed package version |
| Tools | 14; `download_media` and `transcribe_video` are the write tools |
| Language of tool text | always English |

**Keep the trailing slash.** `/mcp/` is the endpoint; `/mcp` answers `307 Temporary Redirect` to it. A well-behaved client re-sends the POST body on a 307 and never notices, but a client that follows the redirect with a GET, or that does not follow it at all, fails with something that reads like an authentication problem. Configure the slash and the question never comes up.

The endpoint does not appear in the OpenAPI document, so you will not find it in `/swagger`. The console has a page for it at `/mcp-guide` (nav: **MCP**), which fills in the address from the URL your browser reached it on and shows the same client snippets as this page.

**Tool text is always English.** The console and REST error messages follow `api.default_language` and the caller's `Accept-Language`; MCP does not, because an MCP client never sends a language and the model on the other end reads English. Setting `api.default_language` to `zh` does not change what a tool returns.

## Authentication

The endpoint accepts an API key and nothing else.

- **Header:** either `Authorization: Bearer dtk_…` or `X-API-Key: dtk_…`. Both are checked before the JSON-RPC body is looked at.
- **The console session cookie is refused.** A cookie is presented automatically by a browser; a key is presented deliberately by a program. Accepting the cookie here would make the MCP endpoint reachable by anything able to make a request from inside a signed-in browser.
- **A key needs a scope used by an MCP tool.** The endpoint accepts platform-read, media, transcription, `archive:read`, `collection:subscribe` or `admin`.
- **Rate limiting is the same limiter as REST**, keyed on the API key: `api.default_rate_limit_per_min` (default **120** requests per minute) unless the key carries its own limit. Note that each JSON-RPC call is one HTTP request, so `initialize`, `tools/list` and every `tools/call` each count.
- **Opening endpoints to anonymous callers does not open MCP.** The "endpoint access" feature applies to REST paths; the MCP guard requires a real key regardless.

Failures use the REST envelope, so one error handler covers both surfaces:

```json
{ "success": false, "error": { "code": "UNAUTHENTICATED", "message": "…" } }
```

A 401 also carries `WWW-Authenticate: Bearer realm="dtk"`.

Create one key under **Access → API keys** in the console, or via `POST /api/v1/admin/api-keys`. Grant the [scopes](#scopes-as-they-apply-to-an-agent) for the tools you plan to call.

## The tools

| Tool | What it does | Task endpoint it queues |
| --- | --- | --- |
| `parse_url` | Fetch whatever a link points at | `parse` |
| `get_video` | Get post details, platform CDN URLs and saved DTK file links | `{platform}.content_detail` |
| `get_user` | One author profile | `{platform}.author_profile` |
| `list_user_posts` | An author's posts, one page at a time | `{platform}.author_posts` |
| `list_comments` | Top-level comments on a post, one page | `{platform}.comments` |
| `get_content_history` | Recorded metric history for a post or author | none — reads the local database |
| `pool_status` | Identity-pool and endpoint health | none — reads Redis and the local database |
| `download_media` | Store a post's media on this instance | `media.download` |
| `transcribe_video` | Transcribe a completed downloaded video | `media.transcribe` |
| `get_task` | Check a durable task or collect a background result | none |
| `get_transcript` | Read text and timed segments | none |
| `get_frames` | Read JPEG frames | none |
| `get_article` | Read a saved Douyin article | none |
| `list_collections` | List configured collections for MCP Events | none |

The endpoint names in the third column are the same keys the scheduler, the circuit breaker, the health board and the request log use, so a tool call an agent made is straightforward to find in [Operations](./10-operations.md).

`platform` is `douyin`, `tiktok` or `bilibili`. **All ids are strings**, never numbers: Douyin and TikTok ids exceed the JavaScript safe integer range and a client that parses them as numbers will silently corrupt them. A Bilibili video is a bvid such as `BV1xx411c7mD` — an av number (`av170001` or bare `170001`) is accepted and converted, and results always carry the bvid — and a Bilibili author is the numeric `mid`. The full Bilibili detail is in the [REST API guide](./11-api.md#bilibili).

### `parse_url`

| Argument | Required | Meaning |
| --- | --- | --- |
| `url` | yes | A Douyin, TikTok or Bilibili link, or the share text containing one. Short links (`v.douyin.com`, `vm.tiktok.com`, `b23.tv`, `bili2233.cn`) are followed server-side. |

The entry point to use when you have a link rather than an id: it works out the platform and the resource type itself. Share text with a link buried in it is accepted — the first URL in the string is used. Besides posts and profiles it answers a link to a sound (Douyin `/music/<id>`, TikTok `/music/<title>-<id>`), a hashtag (Douyin `/hashtag/<id>`, TikTok `/tag/<name>`) and a live room (`live.douyin.com/<id>`, a Douyin app share link to a broadcast, TikTok `/@<handle>/live`, `live.bilibili.com/<id>`) with what the REST endpoints of the same name return — a live room with its pull URLs while it is on.

Returns `platform`, `resource`, the resolved `url`, and `data`. A pending query returns `result_id`.

Refused without spending any quota: a link on a host that is not Douyin, TikTok or Bilibili (`INVALID_URL`) — `bilibili.tv` included, which is a different service; a link on a supported host that points at nothing fetchable — a feed, a settings screen (`UNSUPPORTED_CONTENT`); and a link to a mix or a search result, which this tool set has no endpoint for (`UNSUPPORTED_CONTENT`). The REST API reads both: `/mix/posts` and `/search/posts`.

### `get_video`

Pass a durable `task_id`, or pass `platform` and `content_id`. With a Bilibili post ID, `part` selects the part and defaults to 1.

The response contains `platform`, `content_id`, `part`, `task_id` (nullable), `post`, and `download`. The post needs the platform's read scope and returns `post.state: "forbidden"` for a media reader without that scope. Read `post.data` when `post.state` is `done`. When it is `pending`, pass `post.result_id` to `get_task`.

**Stream from the platform.** When available, `post.data.media.video.url` points to the platform CDN. You can fetch it without a prior DTK download or transcription. If `parse_url` already returned `data.media.video.url` for the same video, reuse it.

In either response, check the corresponding `media` object. Send `access.referer` as the HTTP `Referer` header when present. If `access.session_bound` is true, the link may require the original session. Check `video.urls` for mirrors. CDN links expire, so keep the post URL for future reference. See [Using media links directly](./11-api.md#using-media-links-directly).

**Read a file saved in DTK.** With `media:read` and a saved video or gallery image, `download.download_url` links to the file. The `download` object also includes `expires_at`, `filename`, `bytes`, and `sha256`. For a gallery, the link opens the first available image. The link grants access for 15 minutes. Call `get_video` again to issue a fresh link. Other download states include `not_saved`, `not_ready`, `unavailable`, and `forbidden`. This call starts a post query and checks the stored file. Use `download_media` to save the media.

### `get_user`

| Argument | Required | Meaning |
| --- | --- | --- |
| `platform` | yes | `douyin`, `tiktok` or `bilibili` |
| `uid` | yes | Douyin: the `sec_user_id` (starts with `MS4wLjAB`). TikTok: the `secUid`, or the `@handle` if that is all you have. Bilibili: the numeric `mid`. |

The `uid` in the result is the stable key for that author. A TikTok `@handle` can change, so an agent should carry the `uid` from this result into follow-up calls rather than the handle.

Only TikTok's profile endpoint accepts a handle. On Douyin a handle is refused with a sentence telling the agent to pass a profile link to `parse_url` instead, which resolves it — that is the only path from a Douyin handle to an id. Bilibili has no handles at all.

### `list_user_posts`

| Argument | Required | Meaning |
| --- | --- | --- |
| `platform` | yes | `douyin`, `tiktok` or `bilibili` |
| `uid` | yes | The author's stable id (on Bilibili, the `mid`). A TikTok `@handle` is **not** accepted here — call `get_user` first. |
| `cursor` | no | The opaque `cursor` from the previous page. Omit for the first page; pass it back unchanged and never parse it. |
| `count` | no | Items per page, **1–50**, and no more than the platform serves: **35 on TikTok, 20 on Bilibili**. Omit to use the platform's own default. |

The page under `data` contains `items`, `cursor`, and `has_more`. Stop when `has_more` is false.

`count` is capped at 50 because Douyin and TikTok silently cap larger values, which would hand the agent fewer items than it asked for with no indication that anything was trimmed. The platform's own ceiling is checked too, as the REST routes check it: TikTok answers a page above 35 as if the author had no posts, and Bilibili refuses one above 20, so either is an `INVALID_PARAM` here before any request is made. Before 5.1.6 MCP checked only the 50. Asking for more per page is not a way to fetch a large account faster — page with the cursor.

A Bilibili uploader's video list is the endpoint Bilibili guards hardest: a burst of requests from one egress gets HTTP 412 for a few minutes, which arrives as `UPSTREAM_RISK_CONTROL`. An agent walking a Bilibili author should page slowly rather than retry fast; see [Troubleshooting](./14-troubleshooting.md#http-412-on-a-bilibili-uploaders-video-list).

### `list_comments`

| Argument | Required | Meaning |
| --- | --- | --- |
| `platform` | yes | `douyin`, `tiktok` or `bilibili` |
| `content_id` | yes | The post id whose top-level comments you want |
| `cursor` | no | As above |
| `count` | no | As above. Ignored on Bilibili, whose comment endpoint takes no page size, though a value above 20 is still refused there |
| `sort` | no | `hot` (the default) or `new`. Only Bilibili offers `new`; Douyin and TikTok rank comments their own way and answer it with `INVALID_PARAM`. Pass the same value with a later page's cursor |

On Bilibili a guest identity is given the three hottest comments (the three newest with `sort: new`) and told that is the last page. So the first page prefers a signed-in Bilibili identity and falls back to a guest, marked `guest_fallback` (see [Reading a result](#reading-a-result)); later pages need a signed-in one and answer `IDENTITY_LOGIN_REQUIRED` when there is none.

Top-level comments only. Replies under a comment are a separate capability that this tool set does not expose — that is one of the small-tool-set trade-offs. If an agent needs them, fetch them over REST from `/api/v1/{platform}/video/comments/replies`.

### `get_content_history`

| Argument | Required | Meaning |
| --- | --- | --- |
| `platform` | yes | `douyin`, `tiktok` or `bilibili` |
| `content_id` | yes | A post id, or an author id for follower history |
| `since` | no | ISO 8601 date or timestamp, e.g. `2026-01-15` or `2026-01-15T00:00:00Z`. Defaults to the last **30 days**. |

Answers "how did this grow" from snapshots already stored locally. It makes **no upstream request** and costs no identity quota, which makes it the cheapest tool in the set — and the only one that returns nothing useful for an id this instance has never fetched. A snapshot is written as a side effect of every successful parse, deduplicated to one row per `snapshot.min_interval_seconds` (default **300 s**); a [watchlist](./08-downloads-and-library.md) entry is how you get a regular curve rather than an accidental one.

Returns:

| Field | Meaning |
| --- | --- |
| `since` | The window start actually used, as ISO 8601 |
| `point_count` | Number of points returned |
| `truncated` | True when the ceiling of **500** points was hit; the most recent points are kept, so widen `since` only if you need the earlier part of the curve |
| `points` | Oldest first. Each has `ts`, `play_count`, `digg_count`, `comment_count`, `share_count`, `collect_count`, `follower_count` |

A metric the platform did not report is `null`, never `0`. A null is missing data; a zero is a real measurement — do not let an agent average them together.

### `pool_status`

No arguments. Call it when a request failed or timed out and you need to decide whether to wait, to try another platform, or to stop.

Returns:

| Field | Meaning |
| --- | --- |
| `observed_at` | When the snapshot was taken |
| `identities` | Per platform, a count per state: `minting`, `active`, `cooling`, `degraded`, `retired` |
| `usable_identities` | Total `active` identities across platforms |
| `endpoints` | One entry per known endpoint (see below) |
| `summary` | One English sentence describing the pool and any tripped endpoints |

Each endpoint entry carries `endpoint`, `state` (`closed` or `tripped`), `retry_after_seconds`, `reason`, `requests_recent`, `ok_recent`, `risk_control_recent` and `last_success_at`. The three `_recent` counters are over the circuit breaker's rolling **300-second** window; `last_success_at` is looked up over the last **30 days** — bounded in practice by `retention.request_log_days` (**14** by default), because the lookup reads `request_log` — and is `null` if nothing succeeded inside that window.

No credential, identity id, cookie, fingerprint or proxy address appears anywhere in this result.

### `download_media`

Pass either `url` (a link, short link, or share text) or `platform` plus `content_id`. For Bilibili, `part` selects a part. When omitted, DTK uses the link's `?p=` or part 1. Returns the durable `task_id`, the post identifiers, and `download.state` and `download.files`. The files list reports filenames, media types, and save states for a video or image album.

Repeat submissions join active work or reuse available files. Pass `refresh: true` to request a fresh download when no matching work is active. The key needs `media:write` and an operator or administrator account.

### `transcribe_video`

Pass `task_id` from a completed video download. Returns `task_id` and `transcription.state`. DTK reuses active and completed transcriptions by default. Pass `refresh: true` after completion to start a new transcription under a fresh `task_id`. Both versions remain readable. The key needs `transcription:write` and an operator or administrator account.

### `get_task`

Pass one of these IDs:

- `task_id` from a download or transcription. The response contains both stages' states and any available progress or error. With `wait_seconds`, DTK waits for the selected `stage`: `download` by default, or `transcription`.
- `result_id` from a pending platform query. The response contains `state` and, on success, `result`. A failed operation returns `error`.

`wait_seconds` defaults to 0 and accepts up to 45. When the wait expires, DTK returns the latest state. Pending query payloads are kept for `retention.task_result_hours` (24 hours by default).

The `task_id` in video collection notifications also works with the media tools. See [Collection notifications and reading saved material](./08-downloads-and-library.md#collection-notifications-and-reading-saved-material).

### `get_transcript`

Pass either `task_id` or `transcription_id`. The response includes `text` and timed `segments`. Optional `start_ms` and `end_ms` filter to the overlapping segments. Use `limit` (1–200) and `offset` to read pages. Keep the same window and pass back `page.next_offset`. Without page parameters the full matching text is returned. Use `format: "markdown"` to include a timestamped `markdown` field.

### `get_frames`

Pass `task_id` or `transcription_id` with `at_ms` containing one to six playback times in milliseconds. To open an original archived JPEG by ID, pass `task_id` and `frame_id`. Results stay in request order. Each successful frame includes `actual_ms` and `content_index`, the index of its JPEG image in the MCP response's `content` array. Failed frames carry their own `error`.

### `get_article`

Pass a saved Douyin article's numeric string `content_id`. Returns `article_id`, `title`, and the original `markdown`. The key needs `archive:read`.

### `list_collections`

Connect to `/mcp/` over HTTP with a key that has `collection:subscribe`. This read-only tool takes no arguments. Match `platform` and `name`, clarify ambiguous matches and ask the user to add missing collections in the console. `enabled` describes scanning and `mode` describes processing.

An MCP Events client discovers `collection.ready` via `events/list`. For `events/subscribe`, use the selected DTK row's `id` as `arguments.subscription_id`. The client supplies a public HTTPS callback and signing secret, answers the verification challenge and renews before `refreshBefore`. Each registration lasts up to 24 hours. Cancel via `events/unsubscribe`. Manage prompts and task schedules in the client.

Grant `transcription:read` for transcripts, `media:read` for frames and `archive:read` for articles. See [Collection notifications and reading saved material](./08-downloads-and-library.md#collection-notifications-and-reading-saved-material).

Refresh the client’s tool list if it was cached before the upgrade. In ChatGPT, refresh tools in the plugin settings, then create an event-triggered task. To share instructions across collections, add one `collection.ready` trigger per collection, each with its own `subscription_id`, and join them with OR. For existing bindings, also [switch the delivery route](./08-downloads-and-library.md#switching-an-existing-webhook).

## Reading a result

Platform queries typically return `data`. A page contains `items`, `cursor`, and `has_more`. Some results include `cached`, or `guest_fallback` and a `note` explaining limits on a page fetched as a guest.

Reuse an existing `task_id` for frames or transcripts. To save a new video in DTK, follow these steps.

1. Call `download_media` with the link and save the returned `task_id`.
2. Call `get_task` with that ID and `wait_seconds: 45`. If the download is still queued or running, check again with the same ID. Once the download is ready, `get_video` can return the temporary file link.
3. For screenshots, call `get_frames` with `task_id` and `at_ms` as soon as the download is ready. No transcription is required.
4. For text, if no transcript exists, call `transcribe_video` with the download task ID. Use the returned ID to call `get_task` with `stage: "transcription"` and `wait_seconds: 45`. Once transcription finishes, pass that ID to `get_transcript`.

## When a call does not finish in time

Platform queries wait for up to `api.mcp_tool_timeout`. If the response is pending, pass its `result_id` to `get_task`. For `get_video`, the pending query is in `post`. Media writes return their durable `task_id` when accepted so that the same ID works throughout the download and transcription.

## Errors an agent will see

A failed tool call comes back as an MCP tool error (`isError: true`) whose text is prose, never a traceback. Every message says the same three things in the same order: what happened, what state the system is in, and whether retrying can help — then the error code in parentheses, so a prompt can match on it.

```
That post does not exist. This was the douyin.content_detail endpoint.
Retrying will not help; the request has to change. (error code NOT_FOUND)
```

When the failure is one the endpoint's health explains, the message carries that too:

```
… Endpoint douyin.author_posts is currently tripped; last success was 2 hours ago.
Reason: Risk control hit 60% of the last 25 requests, across 3 identities. It reopens
in about 240 seconds. This is retryable: back off for about 240 seconds, then try
again. (error code ENDPOINT_CIRCUIT_OPEN)
```

The retryability sentence is generated from the same table the REST layer uses, so the two can never disagree.

| Code | What it means for an agent | Retry? |
| --- | --- | --- |
| `INVALID_URL` | Not a supported Douyin, TikTok or Bilibili link | No — change the request |
| `UNSUPPORTED_CONTENT` | Recognised, but not a post or profile | No |
| `INVALID_PARAM` | Bad platform, blank id, `count` out of range, unparsable `since`, or a handle where a stable id is required | No |
| `FORBIDDEN_SCOPE` | This key was not granted that platform | No |
| `NOT_FOUND` | The post or author does not exist | No |
| `CONTENT_PRIVATE` | It exists but is not visible to a guest identity | No |
| `MEDIA_WITHHELD` | The post was read, but the platform gives out no media for it (a TikTok Shop video) | No |
| `UPSTREAM_CHANGED` | A parser bug in dtk, not something a different request works around | No — report it |
| `ENDPOINT_CIRCUIT_OPEN` | The breaker tripped on this endpoint | Yes, after the stated delay |
| `IDENTITY_POOL_EXHAUSTED` | No usable identity right now | Yes — the pool refills itself |
| `IDENTITY_LOGIN_REQUIRED` | A later page of a Douyin author's posts or of a Bilibili post's comments, and no logged-in identity to serve it | No — an operator has to import a logged-in cookie. The first page still works |
| `UPSTREAM_RISK_CONTROL` | The platform pushed back on this request | Yes, after a backoff |
| `UPSTREAM_UNREACHABLE` | The platform never answered: every attempt failed on the network, usually this instance's egress | Yes, but if it keeps happening the operator needs a proxy, not more retries |
| `RATE_LIMITED` | The key's own limit | Yes, after the stated delay |
| `TASK_NOT_FOUND` | Unknown task id, or a result past retention | See the message — a past-retention result says plainly that waiting will not help |
| `INTERNAL` | The request failed inside dtk | Yes, but check the logs |

For the six codes where health is part of the explanation — circuit open, pool exhausted, risk control, signing failure, upstream unreachable and internal — the message also carries the endpoint's circuit state and its last success time. Exception text is logged, never sent: it can name a host, a query or a header, and none of that belongs in a model's context.

## Scopes as they apply to an agent

The transport can only check that the key reads *something*, because the platform is inside the JSON-RPC body rather than in the headers. So the check happens twice: once at the door, and again inside each tool for the platform actually asked for.

| Scope | Effect on MCP |
| --- | --- |
| `douyin:read` | Opens the endpoint; permits Douyin tool calls |
| `tiktok:read` | Opens the endpoint; permits TikTok tool calls |
| `bilibili:read` | Opens the endpoint; permits Bilibili tool calls |
| `media:write` | Checks durable tasks and permits `download_media` for operators and administrators |
| `media:read` | Checks durable tasks, reads JPEGs, and issues temporary video links |
| `transcription:write` | Reads saved transcripts and permits `transcribe_video` for operators and administrators |
| `transcription:read` | Reads saved transcripts. Reading frames by transcription ID also needs `media:read` |
| `collection:subscribe` | List and subscribe to every collection configured on this instance, including those monitored with a signed-in account and those added later. Reading saved material requires separate scopes. |
| `archive:read` | Reads saved Douyin articles |
| `admin` | Permits everything, including every platform |
| anything else alone | Endpoint refused with `FORBIDDEN_SCOPE` |

Two rules that surprise people:

- **A key is bounded by the scopes it was minted with even when an administrator owns it.** On a self-hosted instance almost every key belongs to the admin user; a key with only `douyin:read` still cannot read TikTok through MCP, exactly as it cannot through `GET /api/v1/tiktok/video`.
- `get_task` checks the source platform or operation scope and the corresponding role when it collects a `result_id`. Reading a durable `task_id` requires `media:read` or `media:write`. A pinned operation also requires the privileges used to select its identity.

Over stdio there is no transport identity to restrict: the agent spawned the process and already has everything the process has, including the database. That is a reason to keep stdio for local use, not a gap in the HTTP transport.

## Client configuration

Every snippet below uses `http://127.0.0.1:8000/mcp/`, the address the default compose deployment publishes. Replace it with the address the client can actually reach — see **Common mistakes** below — and replace `dtk_YOUR_API_KEY` with a real key.

### Claude Code

Run once; it writes the server into your Claude Code config. Add `--scope project` to commit it to the repository instead.

```bash
claude mcp add --transport http dtk http://127.0.0.1:8000/mcp/ \
  --header "Authorization: Bearer dtk_YOUR_API_KEY"
```

### Claude Desktop

`claude_desktop_config.json` validates stdio servers only, and Claude Desktop's remote-connector screen authenticates with OAuth, which this server does not speak. So the connection goes through the `mcp-remote` bridge — a stdio process that forwards to a streamable-http endpoint and can carry a static header. It needs Node installed. Open **Settings → Developer → Edit Config**, merge this in, and restart the app.

```json
{
  "mcpServers": {
    "dtk": {
      "command": "npx",
      "args": ["-y", "mcp-remote", "http://127.0.0.1:8000/mcp/", "--header", "X-API-Key:${DTK_API_KEY}"],
      "env": { "DTK_API_KEY": "dtk_YOUR_API_KEY" }
    }
  }
}
```

The key travels in `env` and the header value contains no space, both on purpose: `mcp-remote` documents that Claude Desktop on Windows (and Cursor, and Codex CLI) fail to escape spaces inside `args`, which mangles `"Authorization: Bearer …"`. `X-API-Key:${DTK_API_KEY}` has nowhere for that bug to bite, and this server accepts that header as readily as the bearer form.

### Codex CLI

Append to `~/.codex/config.toml`, and `export DTK_API_KEY=dtk_YOUR_API_KEY` in the shell you start Codex from. The key is read from the environment, so the config file itself stays safe to commit.

```toml
[mcp_servers.dtk]
url = "http://127.0.0.1:8000/mcp/"
bearer_token_env_var = "DTK_API_KEY"
```

### Cherry Studio

**Settings → MCP Servers → Add Server → Import from JSON**. Cherry Studio calls this transport `streamableHttp`.

```json
{
  "mcpServers": {
    "dtk": {
      "type": "streamableHttp",
      "url": "http://127.0.0.1:8000/mcp/",
      "headers": { "Authorization": "Bearer dtk_YOUR_API_KEY" }
    }
  }
}
```

### Any other streamable-http client

Anything that speaks streamable-http works. The request shape it has to make:

```http
POST http://127.0.0.1:8000/mcp/
Authorization: Bearer dtk_YOUR_API_KEY
Content-Type: application/json
Accept: application/json, text/event-stream
```

Both media types must be in `Accept`. The transport runs stateless, so there is no session id to carry between requests.

### stdio, for a process on the same machine

For an agent that spawns the server itself and talks JSON-RPC over the pipe. There is no HTTP request, so there is no API key and no scope restriction — the caller is the process owner.

```bash
# Runs on the same machine as the database, and reads the same
# environment the API process does. No API key: there is no HTTP
# request to authenticate.
DTK_DATABASE_URL=... DTK_REDIS_URL=... DTK_SECRET_KEY=... \
  python -m dtk.mcp
```

Configuration comes from the environment exactly as it does for the API process, so the two never disagree about which database they are looking at. Logging is redirected to stderr before anything logs, because on stdio stdout *is* the JSON-RPC channel and one stray log line disconnects the client.

The catch is reachability: in the default Docker deployment Postgres and Redis are on an internal network and publish no ports, so a `python -m dtk.mcp` started on the host cannot reach them. stdio is for a source checkout, or for a process that genuinely has access to both stores. If you are running the compose stack, use the HTTP transport — it is the same tools with the same behaviour.

## Checking it works

From the machine the client will run on:

```bash
curl -sS -X POST http://127.0.0.1:8000/mcp/ \
  -H "Authorization: Bearer dtk_YOUR_API_KEY" \
  -H "Content-Type: application/json" \
  -H "Accept: application/json, text/event-stream" \
  -d '{"jsonrpc":"2.0","id":1,"method":"tools/list","params":{}}'
```

The response body is a JSON-RPC object. A successful `tools/list` names all 14 tools. Because the server is stateless, `tools/list` and `tools/call` work without an `initialize` handshake first, which makes this a one-line health check.

What the failures look like:

- `401` with `"code": "UNAUTHENTICATED"` — no key header, or the key is wrong, revoked or expired.
- `403` with `"code": "FORBIDDEN_SCOPE"` — the key is valid but has none of the MCP platform, media, transcription, or archive scopes.
- `307` — you left the trailing slash off.
- `200` with the console's HTML — you are talking to something that is not this API, or through a proxy that is not passing `/mcp/` through.

A `tools/call` that reaches a platform is a real request against the pool. To exercise the path end to end without spending an identity, call `pool_status`:

```bash
curl -sS -X POST http://127.0.0.1:8000/mcp/ \
  -H "Authorization: Bearer dtk_YOUR_API_KEY" \
  -H "Content-Type: application/json" \
  -H "Accept: application/json, text/event-stream" \
  -d '{"jsonrpc":"2.0","id":2,"method":"tools/call","params":{"name":"pool_status","arguments":{}}}'
```

## Common mistakes

| Symptom | Cause | Fix |
| --- | --- | --- |
| Client reports a connection or auth error, server logs show nothing | The trailing slash is missing; the client did not re-POST on the 307 | Configure `/mcp/`, with the slash |
| Works on the server, fails from a laptop | `127.0.0.1` in the client config. The default compose binding publishes the API on loopback only | Give the client an address it can reach, and put TLS in front of the instance before you do — see [Security](./15-security.md) |
| `401 UNAUTHENTICATED` although you are signed in to the console | The session cookie is not accepted here | Create an API key and use a header |
| `403 FORBIDDEN_SCOPE` at connection time | The key has no platform, media, transcription, or archive scope accepted by MCP | Mint a key with the scope required by the intended tool |
| `FORBIDDEN_SCOPE` on some calls only | The key holds one platform's scope and the agent asked for another | Grant that platform's scope too, or constrain the agent |
| Client times out around 30 s while the server keeps working | The client's HTTP timeout is below `api.mcp_tool_timeout` | Raise the client timeout, or lower `api.mcp_tool_timeout` |
| Agent loops on the same failing call | It is ignoring the "retrying will not help" sentence | Tell it in the system prompt to read the error text before retrying |
| Agent re-runs a call that returned `pending` | It treated `pending` as a failure | Pass the `result_id` to `get_task` |
| Ids come back truncated or wrong | The client parsed an id as a number | Keep ids as strings everywhere |
| `get_content_history` returns nothing | This instance has never fetched that id | Fetch it once, or add it to the [watchlist](./08-downloads-and-library.md) |

If a tool is failing rather than misconfigured, `pool_status` is the first thing to look at, and [Troubleshooting](./14-troubleshooting.md) covers the rest.

## Where to go next

- [REST API guide](./11-api.md) — the full surface beyond the focused MCP tool set.
- [Users and API keys](./09-users-and-api-keys.md) — creating, scoping, rate-limiting and revoking the key an agent uses.
- [Concepts](./04-concepts.md) — the identity pool, the scheduler and the circuit breaker that `pool_status` reports on.
- [Operations](./10-operations.md) — finding an agent's calls in the request log and reading the endpoint health board.
- [Security](./15-security.md) — what to do before you expose this instance to anything beyond localhost.
