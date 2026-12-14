# DTK

[简体中文](./README.zh-CN.md) · [Quick start](#quick-start-with-docker-compose) · [Documentation](./documents/README.md) · [GitHub Issues](https://github.com/LetTTGACO/dtk/issues)

DTK is a self-hosted data API and Web console for Douyin and TikTok. It stores collected data and downloaded media on your own machine and exposes them through REST and MCP.

## Discuss new saves with ChatGPT Dot

Save a video to a monitored collection. DTK downloads and transcribes it, then Dot reads the transcript, checks key frames and messages you. To follow the [setup guide](./AGENT-SETUP.md) (in Chinese), send this prompt to an agent with access to your computer or server.

> Follow this guide to set up DTK from scratch and connect my ChatGPT Dot. Communicate with me in English. Verify the setup with a new save and confirm that Dot messages me about the video.
>
> https://github.com/LetTTGACO/dtk/blob/main/AGENT-SETUP.md

## DTK 1.1.0

- [Connect ChatGPT Dot with Docker Compose](./documents/en/02-installation.md#chatgpt-dot). Initialize DTK, then enable the `dot` profile to run the official OpenAI tunnel client. The container mounts both key files read-only and publishes no host ports.
- Subscribe to collections from a client that supports MCP Events. When a new transcript is ready, the client can read it and inspect video frames over the same connection. [Set up event subscriptions](./documents/en/12-mcp.md#list_collections)
- Subscribe to supported collections. Choose whether to monitor new items, download them, or download and transcribe videos. A successful Douyin article download keeps the original text in Markdown. [Collections and notifications](./documents/en/08-downloads-and-library.md#collection-notifications-and-reading-saved-material)
- Transcribe videos locally with SenseVoiceSmall, then read the transcript and frames using a durable video task ID. [Transcription guide](./documents/en/08-downloads-and-library.md#turning-a-stored-video-into-text)

This fork is based on [Douyin_TikTok_Download_API](https://github.com/Evil0ctal/Douyin_TikTok_Download_API) by Evil0ctal and contributors. See [NOTICE](./NOTICE).

## 📦 What it can fetch

| Capability | Douyin | TikTok |
|---|:---:|:---:|
| One post (video or image album) | ✅ | ✅ |
| Author profile | ✅ | ✅ |
| An author's posts | ✅ | ✅ |
| An author's liked posts | ✅ | ✅ |
| Mixes / playlists, and an author's list of them | ✅ | ✅ |
| Comments | ✅ | ✅ |
| Comment replies | ✅ | ✅ |
| Public folders and what is in them | ❌ | ✅ |
| Followers | ❌ | ✅ |
| Following | ❌ | ✅ |
| Posts recommended beside a post | ✅ | ✅ |
| A sound, and the posts that use it | ✅ | ✅ |
| A hashtag | ✅ | ✅ |
| The posts under a hashtag | ❌ | ✅ |
| Keyword search: posts and accounts | ❌ | ✅ |
| A live room: whether it is on, and its pull URLs | ✅ | ✅ |
| A live room by its broadcast's own id, and Douyin app share links | ✅ | ✅ |
| Whether many live rooms are on air, in one call | ✅ | ✅ |
| A live room's audience ranking | ✅ | ❌ |
| Trending boards | ✅ | ❌ |

Douyin serves its follower and following lists only to a signed-in session, so those
two endpoints are not registered at all: an endpoint that always returns an empty page
is worth nothing. Search and the posts under a hashtag are the same story: Douyin refuses
both to a guest, and no signed-in answer has been measured yet, so neither is offered there.
On TikTok the account search answers a guest, while the post search refuses one outright
(measured 2026-11-02), so an imported login is what it takes.
Importing your own logged-in cookies widens what the rest can see, too.
On Douyin, an author's liked posts require a logged-in identity in the pool. A guest
sees none, even when the list is public. An imported login is used at your own risk:
platforms rarely ban an account for reading data with it, but a ban cannot be ruled out
([what to know before importing one](documents/en/06-identities-and-proxies.md#a-logged-in-jar-is-not-a-guest-identity)).

Media downloads, the content archive, counter snapshots, collections and a watchlist
are built in; none of them needs another service.

## 🤖 Let an AI agent use it: MCP

With the default Docker Compose deployment, connect Claude Code, Claude Desktop, Codex CLI, Cherry Studio or another MCP client to `/mcp/` using one DTK API key. The key's scopes determine which of the 14 tools it can call. Enable the downloader and transcriber profiles to run those jobs.

```bash
claude mcp add --transport http dtk http://127.0.0.1:8000/mcp/ \
  --header "Authorization: Bearer dtk_YOUR_API_KEY"
```

| Tool | What it does |
|---|---|
| `parse_url` | Fetch whatever a link points at — a post, an author, a short link, pasted share text |
| `get_video` | Read a post and get a temporary link for saved media with `media:read` |
| `get_user` | Read an author's profile |
| `list_user_posts` · `list_comments` | An author's posts or a post's comments, a page at a time |
| `get_content_history` | The recorded counter history of a post or an author, from the local database |
| `pool_status` | Identity-pool and endpoint health, so an agent can tell "try later" from "broken" |
| `download_media` | Submit a video or image album for download and get its `task_id` |
| `transcribe_video` | Start transcription for a saved video |
| `get_task` | Check or wait for a media task by `task_id`, or collect a background query by `result_id` |
| `get_transcript` · `get_frames` | Read a timestamped transcript or up to six JPEG frames |
| `get_article` | Read the original Markdown of a saved Douyin article |
| `list_collections` | List configured collections for MCP Events |

To download and transcribe a video, call `download_media` and use its `task_id` with `get_task` to wait for the download. Call `transcribe_video`, wait for the `transcription` stage with `get_task`, then read the text with `get_transcript`.

See [MCP and AI agents](./documents/en/12-mcp.md) for client setup, tool parameters and required scopes. The console connection guide is at `/mcp-guide`.

## 🎙 Speech to text, on your own machine

DTK uses FSMN-VAD to find speech and SenseVoiceSmall to transcribe it locally. The
transcriber runs in an isolated container with no external network route.

- **Where:** the **Transcriptions** page in the console, a **Transcribe video** button on every
  finished download, the **Library** (one stored post, or a whole selection at once),
  `POST /api/v1/transcriptions`, or the `transcribe_video` MCP tool
- **What you get:** one plain-text transcript per video, exportable as `.txt`
- **Languages:** Mandarin, Cantonese, English, Japanese and Korean

Enable the downloader and transcriber profiles after preparing the model files. See [Preparing the FunASR ONNX models](./documents/en/18-funasr-models.md).

## 🔗 Which links it accepts

Paste whatever you have — a short link, a post URL, or the whole caption a platform app
puts on your clipboard:

```
https://v.douyin.com/L4NpDJ6/
https://www.douyin.com/video/7126745726494821640
https://www.douyin.com/jingxuan?modal_id=7660875690212492466
https://www.tiktok.com/@evil0ctal/video/7156033831819037994
https://www.tiktok.com/t/ZTR9nkkmL/
2.84 nqe:/ <caption> https://v.douyin.com/L4FJNR3/ <sentence telling you to open the app>
```

Short links are followed and a link buried in a caption is extracted. A post id is also
checked against the platform's own encoding first, so an id that cannot exist is refused
here rather than costing an upstream request.

## ⚗️ Built with

| | |
|---|---|
| Service | Python 3.12 · FastAPI · SQLAlchemy 2.0 (async) · Alembic · Typer · structlog |
| Transport | wreq (browser TLS fingerprint emulation) · httpx |
| Data | PostgreSQL + TimescaleDB · Redis |
| Console | React 19 · TypeScript · Vite · TanStack Query · wouter · i18next |
| Signing | a_bogus, X-Bogus, X-Gnarly and X-Dynosaur in pure Python |
| Identity minting | CloakBrowser, headless, in a container of its own, called over HTTP |
| Downloader | Go 1.23, standard library only, statically linked into a scratch image |
| Transcription | FunASR ONNX (SenseVoiceSmall and FSMN-VAD), offline, in a container with no network route |
| Auth | argon2id password hashing · API keys with scopes |
| Protocols | REST (OpenAPI) · MCP (streamable-http) · CLI |
| Tooling | uv · ruff · mypy · pytest · Docker Compose |

Nothing beyond Postgres and Redis is required. No Kafka, no Elasticsearch, no object
store, no Kubernetes.

CloakBrowser is pinned to a specific commit. That pin is a security control — see
[docker/Dockerfile.browser](./docker/Dockerfile.browser).

## 🗂 Project layout

The `dtk` package and CLI live in `src/dtk/`. Compose uses the project name `dtk`, and application environment variables use the `DTK_` prefix.

```
dtk/
├── src/dtk/                the service; all of it lives here
│   ├── api/                FastAPI routes, auth, OpenAPI localisation
│   ├── platforms/          Douyin and TikTok adapters: endpoints, params, parsers
│   ├── signing/            a_bogus / X-Bogus / X-Gnarly / X-Dynosaur
│   ├── transport/          outbound requests, response classification
│   ├── identity/           identity minting and health
│   ├── scheduler/          identity selection, token buckets, circuit breakers
│   ├── services/           the business layer, shared by REST, MCP and the CLI
│   ├── worker/             async tasks, callbacks, scheduled collection
│   ├── db/                 SQLAlchemy models and Alembic migrations
│   ├── ops/                diagnostics, backups, health checks, alerting
│   ├── media/              downloader client
│   ├── models/             one content model across every platform
│   ├── urls/               link recognition, short-link expansion, id validation
│   ├── mcp/                MCP server
│   ├── cli/                the dtk command line
│   ├── i18n/               server-side English and Chinese strings
│   └── core/               settings, logging, error types
├── web/                    the React console, built into the app image
│   └── src/
│       ├── pages/          one file per console page
│       ├── components/     design system and shared components
│       └── locales/        console English and Chinese strings
├── docker/                 four Dockerfiles, compose, and three sidecars
│   ├── browser_rpc/        Python, wrapping CloakBrowser
│   ├── downloader/         Go, the media download sidecar
│   ├── transcriber/        Python, offline FunASR transcription
│   └── compose.yml
├── documents/              user documentation, 18 pages in each language
├── tests/                  unit / integration / contract / replay
├── scripts/                smoke.sh
├── .github/workflows/      CI and Docker image publishing
├── alembic.ini
├── pyproject.toml
└── Makefile
```

## Quick start with Docker Compose

Install Docker with Compose and make sure your GitHub account can access the repository. Run these commands in a fresh checkout.

```bash
git clone https://github.com/LetTTGACO/dtk.git
cd dtk
umask 077
POSTGRES_PASSWORD=$(openssl rand -hex 24)
REDIS_PASSWORD=$(openssl rand -hex 24)
cat > .env <<EOF
DTK_SECRET_KEY=$(openssl rand -base64 48)
POSTGRES_PASSWORD=${POSTGRES_PASSWORD}
REDIS_PASSWORD=${REDIS_PASSWORD}
DTK_DATABASE_URL=postgresql+asyncpg://dtk:${POSTGRES_PASSWORD}@postgres:5432/dtk
DTK_REDIS_URL=redis://:${REDIS_PASSWORD}@redis:6379/0
EOF
docker compose --env-file .env -p dtk -f docker/compose.yml up -d --build --wait
docker compose --env-file .env -p dtk -f docker/compose.yml logs api
```

Open the setup link in the API log and create the first administrator. The console listens on `127.0.0.1:8000` by default. The first build downloads the base images and installs the project's dependencies.

See the [full quick start](./documents/en/01-quickstart.md) for your first API call and the [optional profiles](./documents/en/02-installation.md#the-optional-profiles) to enable browser-backed identities, media downloads or local transcription.

## 🖥 What you get: console, REST API, MCP and CLI

| Entry point | Where | What it is |
|---|---|---|
| Web console | `/` | Identity pool, scheduler, library, downloads, transcriptions, logs, diagnostics |
| API reference | `/docs` | Swagger UI inside the console, English and Chinese |
| Bare reference | `/swagger`, `/redoc` | No login required |
| REST API | `/api/v1/...` | 128 operations |
| Built-in MCP | `/mcp/` | Shares the service layer with REST. Client setup is at `/mcp-guide` in the console |
| CLI | `dtk --help` | Same |

The main capabilities:

- **Parse** a link, share text, short link, or a bare post id
- **Archive** everything parsed, so a post deleted upstream is still here
- **Download** media to your own disk, in bulk by author, skipping what you have,
  with duplicate cleanup
- **Transcribe** a stored video to text, offline
- **Watch** an author or a post and re-collect it on a timer
- **iOS Shortcut** support at `/api/v1/ios/shortcut`

## Upgrade from source

DTK starts its own version sequence at 1.0.0. Earlier checkouts of this fork used the upstream version number 5.1.13. The database advances from `0028` to `0029`. Existing collection webhooks keep delivering, but the console no longer manages channels. Read [Switching an existing webhook](./documents/en/08-downloads-and-library.md#switching-an-existing-webhook) before switching to native events.

Back up the instance first. From the existing DTK checkout, update your branch and rebuild with the same Compose project name and profiles.

```bash
git pull --ff-only
docker compose --env-file .env -p dtk -f docker/compose.yml up -d --build --wait
```

See [Upgrading safely](./documents/en/10-operations.md#upgrading-safely) for backup, post-upgrade checks and rollback.

## 📖 Documentation

The [documentation index](./documents/README.md) lists the English and Chinese guides in this repository.

**New here:**
[Quick start](./documents/en/01-quickstart.md) ·
[Concepts](./documents/en/04-concepts.md) ·
[Console overview](./documents/en/05-console-overview.md)

**Running it:**
[Installation and deployment](./documents/en/02-installation.md) ·
[Configuration reference](./documents/en/03-configuration.md) ·
[Operations](./documents/en/10-operations.md) ·
[Troubleshooting](./documents/en/14-troubleshooting.md) ·
[Security](./documents/en/15-security.md)

**Building against it:**
[REST API guide](./documents/en/11-api.md) ·
[MCP and AI agents](./documents/en/12-mcp.md) ·
[CLI reference](./documents/en/13-cli.md) ·
[Contributing](./documents/en/16-contributing.md)

The endpoint reference is not in there: it is generated from the code that serves the
requests, so your own instance is the copy that is never out of date. Find it at `/docs`
inside the console, or at `/swagger`, `/redoc` and `/openapi.json` without a login. Both
languages.

中文文档：[`documents/README.zh-CN.md`](./documents/README.zh-CN.md)

**Reading this with an LLM?** [`llms.txt`](./llms.txt) is the whole documentation set
as one annotated index, in the [llmstxt.org](https://llmstxt.org) format.

## Contact

Open a [GitHub issue](https://github.com/LetTTGACO/dtk/issues) if you have access to the repository. For a security issue, follow the [security policy](./SECURITY.md).

Read [Troubleshooting](./documents/en/14-troubleshooting.md) first and include the diagnostic report from the console or `dtk diagnose`.

## 📄 Licence

DTK is licensed under [Apache License 2.0](./LICENSE). When distributing it, include the licence and the applicable [copyright and attribution notices](./NOTICE), and mark the files you modified. The software is provided as is, without warranties.

### What you are responsible for

This fetches data from platforms that have their own terms, and it runs on your machine
under your control. Respect those terms and applicable law, respect the people whose
content you collect, do not use it to harass anyone, and do not redistribute work that
is not yours. Nobody else can enforce any of that for you.

## Disclaimer

1. This fork is based on version 5.1.13 of the upstream project. The upstream project removed support for one platform in version 5.2.0. This fork still includes the implementation from 5.1.13, but may change or remove it in a future release.

2. I forked this project with a simple goal in mind. I wanted to save a video, have it transcribed automatically, and have ChatGPT Dot start a conversation with me about it. The underlying video download and data collection features come from the upstream project. My development and maintenance work focuses on collection subscriptions, content processing, and integration with ChatGPT Dot.

3. This project is intended primarily for personal learning, knowledge management, and technical discussion. Follow applicable laws and platform terms of service. Only process content you have the right to access and use. Do not use this project for bulk data collection, unauthorised redistribution, or any other activity that infringes on others’ rights.

4. This project is open source. You deploy and manage your own instance and are responsible for your accounts, your data, and how you use the software.
