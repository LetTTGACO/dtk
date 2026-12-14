# DTK

[English](./README.md) · [快速开始](#用-docker-compose-快速开始) · [文档](./documents/README.zh-CN.md) · [GitHub Issues](https://github.com/LetTTGACO/dtk/issues)

DTK 提供可自部署的抖音和 TikTok 数据接口与 Web 控制台。采集数据和下载文件保存在自己的机器上，也可以通过 REST 或 MCP 读取。

## 收藏一个视频，让 ChatGPT Dot 主动找你聊

把视频加入指定收藏夹，DTK 会自动下载并转录。Dot 读完转录稿、看过关键画面后，会主动发来私聊。想[从零接入 Dot](./AGENT-SETUP.md)，把下面这段话发给能操作你电脑或服务器的 Agent。

> 请按这份指南帮我从零部署 DTK，接入我的 ChatGPT Dot。用一次真实收藏验证，直到我收到 Dot 根据视频内容发来的私聊。
>
> https://github.com/LetTTGACO/dtk/blob/main/AGENT-SETUP.md

## DTK 1.1.0

- [用 Docker Compose 接入 ChatGPT Dot](./documents/zh/02-installation.md#chatgpt-dot)。先初始化 DTK，再启用 `dot`，由 Compose 管理 OpenAI 官方隧道客户端。两把密钥只读挂载到隧道容器，无需新增宿主机端口。
- 让支持 MCP Events 的客户端订阅收藏夹。新视频转录完成后，客户端可以通过同一连接读稿、取帧和分析内容。[配置事件订阅](./documents/zh/12-mcp.md#list_collections)
- 订阅支持的收藏夹，可选择仅监测、自动下载，或下载并转录视频。抖音文章下载成功后保留 Markdown 原文。[收藏订阅的通知与材料回读](./documents/zh/08-downloads-and-library.md#收藏订阅的通知与材料回读)
- 用 SenseVoiceSmall 在本机转录视频，之后通过长期有效的视频任务 ID 读取转录和画面。[视频转录](./documents/zh/08-downloads-and-library.md#把已存的视频转成文字)

本项目基于 Evil0ctal 及贡献者的 [Douyin_TikTok_Download_API](https://github.com/Evil0ctal/Douyin_TikTok_Download_API) 开发，原作者署名见 [NOTICE](./NOTICE)。

## 📦 它能取什么

| 能力 | 抖音 | TikTok |
|---|:---:|:---:|
| 单条作品详情（视频 / 图集） | ✅ | ✅ |
| 作者资料 | ✅ | ✅ |
| 作者作品列表 | ✅ | ✅ |
| 作者喜欢列表 | ✅ | ✅ |
| 合集 / 播放列表，以及作者的合集列表 | ✅ | ✅ |
| 评论 | ✅ | ✅ |
| 评论回复 | ✅ | ✅ |
| 公开收藏夹及其内容 | ❌ | ✅ |
| 粉丝列表 | ❌ | ✅ |
| 关注列表 | ❌ | ✅ |
| 作品的相关推荐 | ✅ | ✅ |
| 音乐详情，以及使用它的作品 | ✅ | ✅ |
| 话题详情 | ✅ | ✅ |
| 话题下的作品 | ❌ | ✅ |
| 关键词搜索：作品与账号 | ❌ | ✅ |
| 直播间：是否在播，以及拉流地址 | ✅ | ✅ |
| 按一场直播自己的 ID 查直播间，以及抖音 App 分享链接 | ✅ | ✅ |
| 一次查询多个直播间是否在播 | ✅ | ✅ |
| 直播间观众榜 | ✅ | ❌ |
| 热榜 | ✅ | ❌ |

抖音的粉丝和关注列表只对已登录会话开放，游客身份拿不到，所以这两个接口干脆没注册：
注册一个永远返回空页的接口没意义。搜索和话题下的作品也是一样：抖音对游客两者都拒绝，
已登录时的答复还没有实测过，所以抖音上这两样暂未提供。TikTok 的账号搜索游客也能用，作品搜索则直接
拒绝游客（2026-11-02 实测），要靠导入的登录身份。导入你自己的登录 Cookie 之后，其余接口能看到的内容也会更多。
抖音的作者喜欢列表需要池子里有登录身份。列表即使公开，游客也看不到。
导入的登录身份，后果和风险由你自行承担：各平台一般不会因为读取数据而封号，但不排除封号的可能
（[导入之前要知道的事](documents/zh/06-identities-and-proxies.md#带登录态的-cookie-不等于访客身份)）。

媒体下载、内容归档、计数快照、合集、定时监控都是内置的，不需要额外服务。

## 🤖 让 AI agent 来用：MCP

默认用 Docker Compose 部署后，Claude Code、Claude Desktop、Codex CLI、Cherry Studio 等客户端用一把 DTK API Key 连到 `/mcp/` 即可。接口提供 14 个工具，能调用哪些由 Key 的权限决定。需要下载或转录时，启用对应的 Compose 服务。

```bash
claude mcp add --transport http dtk http://127.0.0.1:8000/mcp/ \
  --header "Authorization: Bearer dtk_YOUR_API_KEY"
```

| 工具 | 做什么 |
|---|---|
| `parse_url` | 取一个链接指向的东西——作品、作者、短链、整段分享文案都行 |
| `get_video` | 读取作品。有 `media:read` 权限时获取已保存媒体的临时下载链接 |
| `get_user` | 读取作者资料 |
| `list_user_posts` · `list_comments` | 作者的作品、作品的评论，按页取 |
| `get_content_history` | 作品或作者在本地数据库里记录下来的计数历史 |
| `pool_status` | 身份池和各接口的健康状况，让 agent 分得清"稍后再试"和"坏了" |
| `download_media` | 提交视频或图集下载，返回 `task_id` |
| `transcribe_video` | 为已保存的视频启动转录 |
| `get_task` | 用 `task_id` 查询或等待媒体任务，用 `result_id` 取回后台查询结果 |
| `get_transcript` · `get_frames` | 读取带时间轴的转录，或一次读取最多六张 JPEG |
| `get_article` | 读取已保存抖音文章的 Markdown 原文 |
| `list_collections` | 列出 DTK 已配置的收藏夹，供 MCP Events 订阅 |

下载并转录视频时，先调用 `download_media`，用返回的 `task_id` 调用 `get_task` 等下载完成。然后调用 `transcribe_video`，再用 `get_task` 等待 `transcription` 阶段完成，最后用 `get_transcript` 读取正文。

客户端配置、工具参数和所需权限见 [MCP 与 AI 客户端](./documents/zh/12-mcp.md)。控制台里的 `/mcp-guide` 也提供接入说明。

## 🎙 语音转文字，在你自己的机器上

DTK 用 FSMN-VAD 找出有说话的片段，用 SenseVoiceSmall 在本机转写。转写容器放在隔离网络中。

- **在哪用：** 控制台的 **视频转写** 页面、每个已完成下载上的 **转写视频** 按钮、
  **资料库**（单个已存作品，或一次转写选中的一批）、`POST /api/v1/transcriptions`，
  或者 MCP 工具 `transcribe_video`
- **得到什么：** 每个视频一份纯文本转写，可以导出 `.txt`
- **支持语种：** 普通话、粤语、英语、日语和韩语

按[模型准备指南](./documents/zh/18-funasr-models.md)下载模型，然后启用下载和转录服务。

## 🔗 它认得哪些链接

粘贴什么都行——分享短链、作品页地址，或者 App 复制出来的一整段带文案的口令：

```
https://v.douyin.com/L4NpDJ6/
https://www.douyin.com/video/7126745726494821640
https://www.douyin.com/jingxuan?modal_id=7660875690212492466
https://www.tiktok.com/@evil0ctal/video/7156033831819037994
https://www.tiktok.com/t/ZTR9nkkmL/
2.84 nqe:/ 骑白马的也可以是公主%%百万转场变身 https://v.douyin.com/L4FJNR3/ 复制此链接，打开Dou音搜索
```

短链会自动跟随展开，文案里的链接会被提取出来。作品 ID 还会先按平台自己的编码规则校验一遍，
一个不可能存在的 ID 在这里就被拒掉，不会浪费一次上游请求。

## ⚗️ 技术栈

| | |
|---|---|
| 服务端 | Python 3.12 · FastAPI · SQLAlchemy 2.0（async）· Alembic · Typer · structlog |
| 传输 | wreq（浏览器 TLS 指纹模拟）· httpx |
| 数据 | PostgreSQL + TimescaleDB · Redis |
| 控制台 | React 19 · TypeScript · Vite · TanStack Query · wouter · i18next |
| 签名 | a_bogus / X-Bogus / X-Gnarly / X-Dynosaur，纯 Python 实现 |
| 身份铸造 | CloakBrowser 无头浏览器，单独一个容器，通过 HTTP 调用 |
| 下载器 | Go 1.23，只用标准库，静态编译进 scratch 镜像 |
| 转写 | FunASR ONNX（SenseVoiceSmall、FSMN-VAD），离线，跑在没有网络出口的容器里 |
| 鉴权 | argon2id 口令哈希 · API Key + 作用域 |
| 对外协议 | REST（OpenAPI）· MCP（streamable-http）· CLI |
| 工程 | uv · ruff · mypy · pytest · Docker Compose |

除了 Postgres 和 Redis，不需要任何其它基础设施——没有 Kafka、没有 Elasticsearch、
没有对象存储、没有 k8s。

CloakBrowser 的版本 pin 在一个指定的 commit 上。这是一项安全控制，见
[docker/Dockerfile.browser](./docker/Dockerfile.browser)。

## 🗂 项目结构

Python 包和命令 `dtk` 放在 `src/dtk/`。Compose 项目名是 `dtk`，应用环境变量使用 `DTK_` 前缀。

```
dtk/
├── src/dtk/                服务端，代码全在这
│   ├── api/                FastAPI 路由、鉴权、OpenAPI 本地化
│   ├── platforms/          抖音 / TikTok 适配器：接口定义、参数、解析
│   ├── signing/            a_bogus / X-Bogus / X-Gnarly / X-Dynosaur
│   ├── transport/          出站请求、响应分类（正常 / 业务错误 / 风控 / 网络）
│   ├── identity/           身份铸造与健康度
│   ├── scheduler/          身份选取、令牌桶、熔断器
│   ├── services/           业务层，REST、MCP、CLI 共用
│   ├── worker/             异步任务、回调、定时收集
│   ├── db/                 SQLAlchemy 模型与 Alembic 迁移
│   ├── ops/                诊断、备份、健康检查、告警通知
│   ├── media/              下载器客户端
│   ├── models/             跨平台统一的内容模型
│   ├── urls/               链接识别、短链展开、ID 校验
│   ├── mcp/                MCP server
│   ├── cli/                dtk 命令行
│   ├── i18n/               服务端中英文案
│   └── core/               配置、日志、错误类型
├── web/                    React 控制台，构建产物打进应用镜像
│   └── src/
│       ├── pages/          每个控制台页面一个文件
│       ├── components/     设计系统与共用组件
│       └── locales/        控制台中英文案
├── docker/                 四个 Dockerfile、compose 与三个 sidecar
│   ├── browser_rpc/        Python，包装 CloakBrowser
│   ├── downloader/         Go，媒体下载 sidecar
│   ├── transcriber/        Python，离线 FunASR 转写
│   └── compose.yml
├── documents/              用户文档，中英各 18 篇
├── tests/                  unit / integration / contract / replay
├── scripts/                smoke.sh
├── .github/workflows/      CI 与 Docker 镜像发布
├── alembic.ini
├── pyproject.toml
└── Makefile
```

## 用 Docker Compose 快速开始

先安装支持 Compose 的 Docker，并确认 GitHub 账号可以访问本仓库。下面的命令在新克隆的目录里执行。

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

打开 API 日志里的初始化链接，创建第一个管理员。控制台默认监听 `127.0.0.1:8000`。第一次构建会下载基础镜像和项目依赖。

首次调用 API 见[快速开始](./documents/zh/01-quickstart.md)。需要浏览器身份、媒体下载或本机转录时，按[可选 profile](./documents/zh/02-installation.md#可选-profile)配置。

## 🖥 用它做什么：控制台、REST API、MCP 和 CLI

| 入口 | 地址 | 说明 |
|---|---|---|
| Web 控制台 | `/` | 身份池、调度器、资料库、下载、转写、日志、诊断 |
| 接口文档 | `/docs` | 控制台内的 Swagger UI，中英双语 |
| 裸接口文档 | `/swagger`、`/redoc` | 无需登录 |
| REST API | `/api/v1/...` | 128 个操作 |
| 内置 MCP | `/mcp/` | 与 REST 共用服务层，接入方法见控制台 `/mcp-guide` |
| CLI | `dtk --help` | 同上 |

主要能力：

- **解析**：链接、分享文案、短链、作品 ID 都吃
- **归档**：解析过的内容自动入库，平台删了这里还在
- **下载**：媒体存到自己磁盘，支持按作者批量、跳过已下载、去重
- **转写**：把已存的视频离线转成文字
- **关注列表**：定期重新收集某个作者或作品
- **iOS 快捷指令**：`/api/v1/ios/shortcut`

## 从源码升级

DTK 从 1.0.0 开始独立编号。此前本仓库显示的 5.1.13 沿用了上游版本号。数据库继续从 `0028` 升级到 `0029`。已有收藏 Webhook 绑定继续投递，控制台已移除渠道配置入口。改用原生订阅前请看[旧渠道切换与回退](./documents/zh/08-downloads-and-library.md#旧渠道切换与回退)。

先备份实例。在现有 DTK 代码目录更新分支，再使用原来的 Compose 项目名和 profile 参数重新构建。

```bash
git pull --ff-only
docker compose --env-file .env -p dtk -f docker/compose.yml up -d --build --wait
```

备份步骤、升级后检查和恢复方式见[安全地升级](./documents/zh/10-operations.md#安全地升级)。

## 📖 文档

[文档首页](./documents/README.zh-CN.md)列出了仓库里的中英文手册。

**新手从这里开始：**
[快速开始](./documents/zh/01-quickstart.md) ·
[核心概念](./documents/zh/04-concepts.md) ·
[控制台总览](./documents/zh/05-console-overview.md)

**部署与运维：**
[安装与部署](./documents/zh/02-installation.md) ·
[配置参考](./documents/zh/03-configuration.md) ·
[运维](./documents/zh/10-operations.md) ·
[故障排查](./documents/zh/14-troubleshooting.md) ·
[安全](./documents/zh/15-security.md)

**开发对接：**
[REST API 指南](./documents/zh/11-api.md) ·
[MCP 与 AI 客户端](./documents/zh/12-mcp.md) ·
[命令行参考](./documents/zh/13-cli.md) ·
[参与开发](./documents/zh/16-contributing.md)

接口参考手册不在文档里，而是由代码直接生成的：你自己的实例在 `/docs`（控制台内）
以及 `/swagger`、`/redoc`、`/openapi.json`（无需登录）提供，中英双语。

English documentation: [`documents/README.md`](./documents/README.md)

**用 LLM 读这个项目？** [`llms.txt`](./llms.txt) 把整套文档整理成了一份带注解的索引，
格式是 [llmstxt.org](https://llmstxt.org) 约定的那种。

## 问题反馈

有仓库访问权限的用户可以在 [GitHub Issues](https://github.com/LetTTGACO/dtk/issues) 提交问题。安全问题按[安全策略](./SECURITY.md)报告。

反馈前请先读[故障排查](./documents/zh/14-troubleshooting.md)，附上控制台诊断页或 `dtk diagnose` 的输出。

## 📄 许可协议

DTK 使用 [Apache 2.0 许可协议](./LICENSE)。分发时须附许可全文、保留适用的[版权与署名声明](./NOTICE)，并在修改过的文件中注明有改动。软件按现状提供，不附带担保。

### 你需要自己负责的部分

本项目从有自己服务条款的平台抓取数据，并且运行在你自己控制的机器上。
请遵守平台条款和所在地法律，尊重你所收集内容背后的人，
不要拿它去骚扰任何人，也不要拿它去二次分发不属于你的作品。这些没有别人能替你把关。

## 免责声明

1. 本项目基于原仓库 5.1.13 版本进行二次开发。原仓库在 5.2.0 版本移除了某平台的相关功能，目前这个 Fork 仍保留了该版本原有的实现，后续可能会根据实际情况调整或移除。

2. 我 Fork 这个项目的初衷很简单，就是想打通「收藏视频 → 自动转录 → Dot 主动找我讨论」这一流程。视频下载、数据采集等基础能力均来自原项目，我的开发和维护重心主要放在收藏订阅、内容处理以及与 ChatGPT Dot 的集成上。

3. 本项目主要用于个人学习、知识管理和技术交流。请在遵守相关法律法规及平台服务条款的前提下使用，仅处理自己有权访问和使用的内容。请勿用于批量采集、未经授权的内容分发或其他侵权用途。

4. 项目以开源形式提供，使用者自行部署和管理，相关账号、数据及使用行为由使用者自行负责。
