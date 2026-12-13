# MCP 与 AI 客户端

> **[DTK](https://github.com/LetTTGACO/dtk)** ——
> 自部署的抖音 / TikTok / B 站数据接口服务：REST、MCP 和 Web 控制台，身份池自维护。
> [文档首页](../README.zh-CN.md) · [English](../en/12-mcp.md)

这一页讲怎么把 AI 客户端——Claude Code、Claude Desktop、Codex CLI、Cherry Studio，或者任何支持 MCP 的工具——接到你自己的实例上，14 个工具各自做什么，以及返回的东西该怎么读。读完你应该能配好一个客户端、用 `curl` 验证连通性，并且认得出导致大部分连接失败的那两个错误。

## MCP 接入点是什么

本页讲的是 `/mcp/` 上的内置 MCP 服务。它在 API 进程里运行，和 REST、CLI 共用服务层，工具调用直接使用同一个调度器、身份池和响应缓存。

由此带来的实际影响：

- 一次工具调用消耗身份池的方式，和等价的 REST 调用完全一样。它走同一套按 Key 计的限流，写进同一份请求日志，也受同一个熔断器管辖。
- 命中缓存的答案来自同一份缓存。如果你的代理去要一个两分钟前刚被控制台用户抓过的作品，就不会产生任何上游请求。
- 改动运行时设置（比如 `api.mcp_tool_timeout`）不需要重启就能对 MCP 服务器生效，因为工具是通过一个支持热加载的 callable 读配置的。

默认的 [Docker Compose 部署](./02-installation.md)已在 `/mcp/` 提供全部 14 个工具。需要执行下载或转录任务时，启用对应的 Compose 服务。`download_media` 和 `transcribe_video` 各自需要写权限。`pool_status` 只返回汇总的健康状态，保护身份、Cookie 和代理凭据。

## 接入地址

| 项目 | 值 |
| --- | --- |
| 传输方式 | streamable-http |
| 路径 | `/mcp/`——挂在 API 进程上，和 `/api/v1` 并列 |
| 默认 compose 绑定下的 URL | `http://127.0.0.1:8000/mcp/` |
| 会话模式 | 无状态：不需要保存 `Mcp-Session-Id`，调用前也不必先做 `initialize` 握手 |
| 认证 | API Key，放在 `Authorization: Bearer …` 或 `X-API-Key: …` 里 |
| 必需的 `Accept` | `application/json` |
| 服务名 / 版本 | `dtk` / 已安装的包版本 |
| 工具 | 14 个；`download_media` 和 `transcribe_video` 是写工具 |
| 工具文本语言 | 始终是英文 |

**末尾的斜杠要保留。** 接入点是 `/mcp/`；`/mcp` 会以 `307 Temporary Redirect` 跳到它。行为规范的客户端会在 307 之后重发 POST 请求体，根本察觉不到；但如果客户端跳转后改用 GET，或者干脆不跟随跳转，报出来的错看起来就像认证有问题。配置时带上斜杠，这个问题就永远不会出现。

这个接入点不在 OpenAPI 文档里，所以你在 `/swagger` 里找不到它。控制台有一个对应页面 `/mcp-guide`（导航里叫 **MCP**），它会用你打开该页面时的地址自动填好接入地址，并给出与本页相同的客户端配置片段。

**工具文本始终是英文。** 控制台和 REST 的错误信息会跟随 `api.default_language` 与调用方的 `Accept-Language`；MCP 不会，因为 MCP 客户端从不发送语言，而另一端读它的是模型。把 `api.default_language` 设成 `zh` 并不会改变工具的返回文本。

## 认证

这个接入点只认 API Key，别的一概不认。

- **请求头：** `Authorization: Bearer dtk_…` 或 `X-API-Key: dtk_…` 均可，两者都在解析 JSON-RPC 请求体之前就被检查。
- **控制台的会话 Cookie 会被拒绝。** Cookie 是浏览器自动带上的，Key 是程序主动出示的。如果这里接受 Cookie，那么任何能从已登录浏览器里发出请求的东西都能碰到 MCP 接入点。
- **Key 至少要有一个 MCP 工具使用的权限。** 接入点接受平台读取、媒体、转录、`archive:read`、`collection:subscribe` 或 `admin` 权限。
- **限流用的就是 REST 那一套限流器**，按 API Key 计数：`api.default_rate_limit_per_min`（默认 **120** 次/分钟），除非该 Key 自己带了限额。注意每一次 JSON-RPC 调用都是一个 HTTP 请求，所以 `initialize`、`tools/list` 和每一次 `tools/call` 都各算一次。
- **把接口开放给匿名调用者并不会顺带开放 MCP。** “接口访问控制”作用于 REST 路径，MCP 的守卫无论如何都要求一个真实的 Key。

失败使用与 REST 相同的信封结构，所以一套错误处理逻辑就能覆盖两个接口：

```json
{ "success": false, "error": { "code": "UNAUTHENTICATED", "message": "…" } }
```

401 还会带上 `WWW-Authenticate: Bearer realm="dtk"`。

在控制台的**访问控制 → API Key** 创建一把 Key，也可以调用 `POST /api/v1/admin/api-keys` 创建。按需要调用的工具[授予权限](#作用于代理的权限范围)。

## 工具

| 工具 | 作用 | 排入队列的任务 endpoint |
| --- | --- | --- |
| `parse_url` | 解析链接指向的任何内容 | `parse` |
| `get_video` | 获取作品详情、平台 CDN 地址和 DTK 已存文件链接 | `{platform}.content_detail` |
| `get_user` | 获取单个作者资料 | `{platform}.author_profile` |
| `list_user_posts` | 分页列出某作者的作品 | `{platform}.author_posts` |
| `list_comments` | 分页列出某作品的一级评论 | `{platform}.comments` |
| `get_content_history` | 读取某作品或作者已记录的指标历史 | 无——读本地数据库 |
| `pool_status` | 身份池与接口健康度 | 无——读 Redis 和本地数据库 |
| `download_media` | 把作品媒体保存到本实例 | `media.download` |
| `transcribe_video` | 转写一个已下载完成的视频 | `media.transcribe` |
| `get_task` | 查询长期任务或取回后台查询结果 | 无 |
| `get_transcript` | 读取转录正文和带时间戳的片段 | 无 |
| `get_frames` | 读取 JPEG 截图 | 无 |
| `get_article` | 读取已保存的抖音文章 | 无 |
| `list_collections` | 列出 DTK 已配置的收藏夹，供 MCP Events 订阅 | 无 |

第三列的 endpoint 名字，就是调度器、熔断器、健康看板和请求日志用的同一套键，所以代理发起的调用很容易在[运维](./10-operations.md)里找到对应记录。

`platform` 取值为 `douyin`、`tiktok` 或 `bilibili`。**所有 ID 都是字符串**，绝不是数字：抖音和 TikTok 的 ID 超出了 JavaScript 安全整数范围，把它们当数字解析的客户端会悄无声息地把值弄坏。B 站视频用 bvid，如 `BV1xx411c7mD`——也接受 av 号（`av170001` 或纯 `170001`）并会换算，结果里始终是 bvid——B 站作者用数字 `mid`。B 站的完整细节见 [REST API 指南](./11-api.md#b-站)。

### `parse_url`

| 参数 | 必填 | 含义 |
| --- | --- | --- |
| `url` | 是 | 一个抖音、TikTok 或 B 站链接，或者包含链接的分享文本。短链（`v.douyin.com`、`vm.tiktok.com`、`b23.tv`、`bili2233.cn`）由服务端跟随展开。 |

手上是链接而不是 ID 时就从这里开始：它自己判断平台和资源类型。夹带链接的分享文案也能接受——取字符串里的第一个 URL。除了作品和作者主页，它也认音乐链接（抖音 `/music/<id>`、TikTok `/music/<标题>-<id>`）、话题链接（抖音 `/hashtag/<id>`、TikTok `/tag/<名称>`）和直播间链接（`live.douyin.com/<id>`、抖音 App 分享出来的直播链接、TikTok `/@<用户名>/live`、`live.bilibili.com/<id>`），返回与同名 REST 接口相同的内容——直播间正在直播时还带拉流地址。

返回 `platform`、`resource`、解析后的 `url` 和 `data`。仍在查询时返回 `result_id`。

以下情况会直接拒绝、不消耗任何配额：链接的域名不属于抖音、TikTok 或 B 站（`INVALID_URL`）——`bilibili.tv` 也在此列，它是另一个服务；链接在受支持的域名上但不指向任何可获取的内容——信息流、设置页（`UNSUPPORTED_CONTENT`）；以及指向合集或搜索结果的链接，这套工具没有对应的 endpoint（`UNSUPPORTED_CONTENT`）。这两样 REST API 都能读：`/mix/posts` 和 `/search/posts`。

### `get_video`

传长期 `task_id`，或传 `platform` 和 `content_id`。按 B 站作品 ID 查询时，可以用 `part` 指定分 P，默认第 1 P。

返回 `platform`、`content_id`、`part`、可能为空的 `task_id`、`post` 和 `download`。查询作品需要对应的平台读权限。如果 Key 有媒体读权限但缺少该平台读权限，`post.state` 会返回 `forbidden`。`post.state` 为 `done` 时读 `post.data`，为 `pending` 时将 `post.result_id` 交给 `get_task`。

**直接读取平台视频。** 若作品详情中有 `post.data.media.video.url`，可直接从平台 CDN 获取视频，无需先在 DTK 下载或转录。若已用 `parse_url` 取得同一视频的 `data.media.video.url`，可直接复用。

两种返回都在对应的 `media` 下提供访问条件。按 `access.referer`（如有）设置 HTTP `Referer` 请求头。`access.session_bound` 为真时，链接可能仅在原会话中可用。备用地址见 `video.urls`。平台链接会过期，长期引用请保存作品页链接。详见[直接使用媒体链接](./11-api.md#直接使用媒体链接)。

**读取 DTK 已存文件。** 有 `media:read` 权限且视频或图集已保存时，`download.download_url` 提供文件链接，`download` 还包含 `expires_at`、`filename`、`bytes` 和 `sha256`。图集返回第一张可用图片的链接。链接可在 15 分钟内直接访问，过期后再次调用即可刷新。其他下载状态包括 `not_saved`（未保存）、`not_ready`（未就绪）、`unavailable`（不可用）和 `forbidden`（权限不足）。需要保存媒体时调用 `download_media`。

### `get_user`

| 参数 | 必填 | 含义 |
| --- | --- | --- |
| `platform` | 是 | `douyin`、`tiktok` 或 `bilibili` |
| `uid` | 是 | 抖音：`sec_user_id`（以 `MS4wLjAB` 开头）。TikTok：`secUid`，实在只有 `@handle` 时也可以传。B 站：数字 `mid`。 |

结果里的 `uid` 才是这个作者的稳定标识。TikTok 的 `@handle` 是会变的，所以代理后续调用应该带上这里返回的 `uid`，而不是 handle。

只有 TikTok 的资料接口接受 handle。抖音上传 handle 会被拒绝，并附带一句提示：改用 `parse_url` 传一个主页链接，由它来解析——那是抖音 handle 转成 ID 的唯一路径。B 站根本没有 handle。

### `list_user_posts`

| 参数 | 必填 | 含义 |
| --- | --- | --- |
| `platform` | 是 | `douyin`、`tiktok` 或 `bilibili` |
| `uid` | 是 | 作者的稳定 ID（B 站是 `mid`）。这里**不接受** TikTok 的 `@handle`——先调 `get_user`。 |
| `cursor` | 否 | 上一页返回的不透明 `cursor`。第一页不传；原样回传，永远不要去解析它。 |
| `count` | 否 | 每页条数，**1–50**，且不超过平台本身的上限：**TikTok 35，B 站 20**。不传就用平台自己的默认值。 |

`data` 中的一页作品包含 `items`、`cursor` 和 `has_more`。`has_more` 为 false 时停止。

`count` 上限是 50，因为抖音和 TikTok 都会对更大的值悄悄截断，结果就是代理拿到的条目比它要的少，而且没有任何提示。平台本身的上限也会检查，和 REST 路由一样：TikTok 对超过 35 的一页会回答得像这个作者没有作品，B 站则直接拒绝超过 20 的一页，所以两者在这里都会在发出任何请求之前返回 `INVALID_PARAM`。5.1.6 之前 MCP 只检查 50。把每页调大并不能更快抓完一个大号——老老实实用 cursor 翻页。

B 站的 UP 主投稿列表是 B 站防得最严的接口：同一个出口短时间内连发一串请求，接下来几分钟都会拿到 HTTP 412，到这边就是 `UPSTREAM_RISK_CONTROL`。代理遍历一位 B 站作者时应该慢慢翻页，而不是快速重试；见[故障排查](./14-troubleshooting.md#b-站-up-主投稿列表返回-http-412)。

### `list_comments`

| 参数 | 必填 | 含义 |
| --- | --- | --- |
| `platform` | 是 | `douyin`、`tiktok` 或 `bilibili` |
| `content_id` | 是 | 要看评论的作品 ID |
| `cursor` | 否 | 同上 |
| `count` | 否 | 同上。B 站上会被忽略，它的评论接口不接受每页条数，但超过 20 的值在那里仍会被拒绝 |
| `sort` | 否 | `hot`（默认，最热）或 `new`（最新）。只有 B 站支持 `new`；抖音和 TikTok 按自己的方式排序，传 `new` 会返回 `INVALID_PARAM`。翻页时带上同一个值 |

在 B 站上，访客身份只能拿到最热的三条评论（`sort` 为 `new` 时是最新的三条），并被告知这就是最后一页。所以第一页优先用已登录的 B 站身份，没有时退回访客，并标上 `guest_fallback`（见[读取返回结果](#读取返回结果)）；后续页必须用已登录身份，没有就返回 `IDENTITY_LOGIN_REQUIRED`。

只返回一级评论。楼中楼回复是另一项能力，这套工具不暴露——这正是“工具要少”所付出的代价之一。代理确实需要时，走 REST 的 `/api/v1/{platform}/video/comments/replies`。

### `get_content_history`

| 参数 | 必填 | 含义 |
| --- | --- | --- |
| `platform` | 是 | `douyin`、`tiktok` 或 `bilibili` |
| `content_id` | 是 | 作品 ID；如果要看粉丝数历史，则传作者 ID |
| `since` | 否 | ISO 8601 日期或时间戳，例如 `2026-01-15` 或 `2026-01-15T00:00:00Z`。默认最近 **30 天**。 |

用本地已存的快照回答“它是怎么涨起来的”。它**不发起任何上游请求**，不消耗身份配额，因此是这套工具里最便宜的一个——同时也是唯一一个对本实例从未抓取过的 ID 返回不了任何东西的工具。每次成功解析都会顺带写一条快照，并按 `snapshot.min_interval_seconds`（默认 **300 秒**）去重；想要一条规整的曲线而不是零散几个点，就用[关注列表](./08-downloads-and-library.md)。

返回：

| 字段 | 含义 |
| --- | --- |
| `since` | 实际使用的窗口起点，ISO 8601 格式 |
| `point_count` | 返回的数据点数量 |
| `truncated` | 达到 **500** 点上限时为 true；保留的是最近的点，所以只有当你确实需要曲线更早的部分时，才去放宽 `since` |
| `points` | 按时间从旧到新。每个点含 `ts`、`play_count`、`digg_count`、`comment_count`、`share_count`、`collect_count`、`follower_count` |

平台没有给出的指标是 `null`，绝不会写成 `0`。null 是数据缺失，0 是一次真实测量——别让代理把两者混在一起求平均。

### `pool_status`

无参数。当请求失败或超时，你需要判断是该等、该换个平台，还是该收手时，调它。

返回：

| 字段 | 含义 |
| --- | --- |
| `observed_at` | 快照的采集时刻 |
| `identities` | 按平台给出各状态的计数：`minting`、`active`、`cooling`、`degraded`、`retired` |
| `usable_identities` | 各平台 `active` 身份的总数 |
| `endpoints` | 每个已知 endpoint 一条（见下） |
| `summary` | 一句英文，概括身份池状态和已熔断的 endpoint |

每条 endpoint 记录包含 `endpoint`、`state`（`closed` 或 `tripped`）、`retry_after_seconds`、`reason`、`requests_recent`、`ok_recent`、`risk_control_recent` 和 `last_success_at`。三个 `_recent` 计数取自熔断器 **300 秒**的滑动窗口；`last_success_at` 在最近 **30 天**内查找——但这次查找读的是 `request_log`，所以实际上限是 `retention.request_log_days`（默认 **14** 天）——窗口内没有成功记录则为 `null`。

这个结果里不会出现任何凭证、身份 ID、Cookie、指纹或代理地址。

### `download_media`

传 `url`（链接、短链或分享文案），或传 `platform` 和 `content_id`。B 站可以传 `part` 指定分 P。省略时取链接里的 `?p=`，再默认第 1 P。返回长期 `task_id`、作品标识、`download.state` 和 `download.files`。视频和图集均支持，文件列表包含文件名、媒体类型和保存状态。

重复提交会复用正在进行的任务或已有可用文件。需要重新下载时传 `refresh: true`。API Key 需要 `media:write`，所属账号至少为 operator。

### `transcribe_video`

传已下载视频的 `task_id`。返回 `task_id` 和 `transcription.state`。默认复用进行中或已完成的转录。转录完成后传 `refresh: true` 会创建新的 `task_id`，两个版本都可读取。API Key 需要 `transcription:write`，所属账号至少为 operator。

### `get_task`

从下列两种 ID 中选一个：

- `task_id` 来自下载或转录。返回两个阶段的状态，以及可用的进度或错误。设置 `wait_seconds` 后，可以等指定的 `stage`。默认等 `download`，也可以等 `transcription`。
- `result_id` 来自尚未完成的平台查询。返回 `state`，成功时带 `result`，失败时带 `error`。

`wait_seconds` 默认为 0，最多 45 秒。到时会返回最新状态。后台查询的结果保留期由 `retention.task_result_hours` 控制，默认 24 小时。

视频收藏通知里的 `task_id` 也可以直接用于媒体工具。见[收藏订阅的通知与材料回读](./08-downloads-and-library.md#收藏订阅的通知与材料回读)。

### `get_transcript`

传 `task_id` 或 `transcription_id`，返回 `text` 和带时间戳的 `segments`。`start_ms` 和 `end_ms` 只保留与时间窗重叠的片段。可用 `limit`（1–200）和 `offset` 分页，下一页沿用时间窗并传入 `page.next_offset`。省略分页参数可以读取完整的匹配正文。传 `format: "markdown"` 会加上带时间戳的 `markdown` 字段。

### `get_frames`

传 `task_id` 或 `transcription_id`，并在 `at_ms` 中给出 1–6 个毫秒播放时间点。按归档帧 ID 读取原始 JPEG 时，传 `task_id` 加 `frame_id`。响应维持输入顺序，成功项带实际时间 `actual_ms` 和 `content_index`，后者是 JPEG 在 MCP 响应 `content` 数组中的下标。失败项带各自的 `error`。

### `get_article`

传已保存的抖音文章的数字字符串 `content_id`，返回 `article_id`、`title` 和原文 `markdown`。API Key 需要 `archive:read`。

### `list_collections`

使用带 `collection:subscribe` 权限的 Key，通过 HTTP 连接 `/mcp/`。这个只读工具无需参数。按 `platform` 和 `name` 匹配收藏夹，同名时先向用户确认。找不到时请用户在控制台添加。`enabled` 表示扫描是否开启，`mode` 表示处理方式。

支持 MCP Events 的客户端通过 `events/list` 发现 `collection.ready`，调用 `events/subscribe` 时将所选行的 `id` 填入 `arguments.subscription_id`。这是 DTK 的收藏订阅 ID。客户端提供公网 HTTPS 回调地址和签名密钥，通过验证后，在 `refreshBefore` 前续订。每次注册最长有效 24 小时。取消使用 `events/unsubscribe`。提示词和任务启停由客户端管理。

需要读稿、取帧和读文章时，分别授予 `transcription:read`、`media:read` 和 `archive:read`。详见[收藏订阅的通知与材料回读](./08-downloads-and-library.md#收藏订阅的通知与材料回读)。

如果客户端缓存了旧工具列表，升级后先刷新工具。以 ChatGPT 为例，在插件设置中刷新工具，再创建事件触发的任务。若多个收藏夹共用一份任务说明，为每个收藏夹分别添加一个 `collection.ready` 触发器，使用各自的 `subscription_id`，用「或」连接。已有 Webhook 绑定时，另需[切换投递渠道](./08-downloads-and-library.md#旧渠道切换与回退)。

## 读取返回结果

平台查询通常返回 `data`。分页对象包含 `items`、`cursor` 和 `has_more`。有些结果还会带 `cached`，或用 `guest_fallback` 和 `note` 说明访客身份取回的数据有什么限制。

已有任务时复用 `task_id`，按需读取截图或转录。需要在 DTK 保存新视频时，按以下步骤操作。

1. 把链接交给 `download_media`，保存返回的 `task_id`。
2. 用这个 ID 调用 `get_task`，传入 `wait_seconds: 45`。如果还在排队或下载，稍后用同一个 ID 再查。文件就绪后，可以用 `get_video` 获取临时下载链接。
3. 需要截图时，下载完成后就能用 `task_id` 和 `at_ms` 调用 `get_frames`，无需转录。
4. 需要文字且尚无转录时，用下载任务 ID 调用 `transcribe_video`。再用它返回的 ID 调用 `get_task`，传入 `stage: "transcription"` 和 `wait_seconds: 45`。转录完成后用同一个 ID 调用 `get_transcript` 读取正文。

## 调用没能按时完成时

平台查询最多等待 `api.mcp_tool_timeout`。拿到 `pending` 时，把 `result_id` 交给 `get_task`。在 `get_video` 里，平台查询的状态和 `result_id` 在 `post` 下。下载和转录在接受请求后就返回长期 `task_id`，后续可以继续用同一个 ID。

## 代理会看到的错误

调用失败会以 MCP 工具错误（`isError: true`）的形式返回，正文是人话，不是堆栈。每条消息都按同样的顺序说同样三件事：发生了什么、系统当前是什么状态、重试有没有用——最后用括号给出错误码，方便提示词做匹配。

```
That post does not exist. This was the douyin.content_detail endpoint.
Retrying will not help; the request has to change. (error code NOT_FOUND)
```

如果这次失败要靠 endpoint 的健康度才能解释清楚，消息里还会带上健康信息：

```
… Endpoint douyin.author_posts is currently tripped; last success was 2 hours ago.
Reason: Risk control hit 60% of the last 25 requests, across 3 identities. It reopens
in about 240 seconds. This is retryable: back off for about 240 seconds, then try
again. (error code ENDPOINT_CIRCUIT_OPEN)
```

“能不能重试”这句话由 REST 层用的同一张表生成，所以两边不可能给出互相矛盾的说法。

| 错误码 | 对代理意味着什么 | 能重试吗 |
| --- | --- | --- |
| `INVALID_URL` | 不是受支持的抖音、TikTok 或 B 站链接 | 不能——改请求 |
| `UNSUPPORTED_CONTENT` | 能识别，但不是作品或作者主页 | 不能 |
| `INVALID_PARAM` | 平台名不对、ID 为空、`count` 越界、`since` 解析不了，或者在需要稳定 ID 的地方传了 handle | 不能 |
| `FORBIDDEN_SCOPE` | 这个 Key 没被授予该平台 | 不能 |
| `NOT_FOUND` | 作品或作者不存在 | 不能 |
| `CONTENT_PRIVATE` | 存在，但游客身份看不到 | 不能 |
| `MEDIA_WITHHELD` | 作品读到了，但平台不给它的媒体（TikTok Shop 带货视频） | 不能 |
| `UPSTREAM_CHANGED` | dtk 的解析器坏了，换个请求也绕不过去 | 不能——请提 issue |
| `ENDPOINT_CIRCUIT_OPEN` | 该 endpoint 的熔断器已跳闸 | 能，等消息里说的时长 |
| `IDENTITY_POOL_EXHAUSTED` | 当前没有可用身份 | 能——池子会自己补 |
| `IDENTITY_LOGIN_REQUIRED` | 抖音作者作品列表或 B 站作品评论的后续页，而没有登录身份来处理 | 不能——要运维导入登录态 Cookie。第一页仍然可用 |
| `UPSTREAM_RISK_CONTROL` | 平台对这次请求做了风控 | 能，退避后再试 |
| `UPSTREAM_UNREACHABLE` | 平台根本没应答：每次尝试都在网络层失败，多半是这台实例的出网问题 | 能，但如果反复出现，要的是运维配代理，而不是继续重试 |
| `RATE_LIMITED` | 触到了这个 Key 自己的限额 | 能，等消息里说的时长 |
| `TASK_NOT_FOUND` | task id 不存在，或结果已过保留期 | 看消息——过保留期的那种会直接说明等待没有用 |
| `INTERNAL` | 请求在 dtk 内部就失败了 | 能，但要去看日志 |

有六个错误码的解释离不开健康状态——熔断打开、身份池耗尽、上游风控、签名失败、上游不可达和内部错误——这几种消息里会额外带上该 endpoint 的熔断状态和上次成功时间。异常文本只写日志、绝不外发：它可能包含主机名、查询串或请求头，这些都不该进入模型的上下文。

## 作用于代理的权限范围

传输层只能确认这个 Key “能读点什么”，因为平台参数在 JSON-RPC 请求体里而不在请求头里。所以检查做了两次：一次在门口，一次在每个工具内部针对实际请求的那个平台。

| 权限范围 | 对 MCP 的作用 |
| --- | --- |
| `douyin:read` | 打开接入点；允许调用抖音相关工具 |
| `tiktok:read` | 打开接入点；允许调用 TikTok 相关工具 |
| `bilibili:read` | 打开接入点；允许调用 B 站相关工具 |
| `media:write` | 查询长期任务。operator 或管理员可调用 `download_media` |
| `media:read` | 查长期任务、读取 JPEG、生成临时视频链接 |
| `transcription:write` | 读取已保存的转录。operator 或管理员可调用 `transcribe_video` |
| `transcription:read` | 读取已保存的转录。按转录 ID 取帧时还需要 `media:read` |
| `collection:subscribe` | 列出并订阅本实例全部已配置的收藏夹，包括使用登录身份监测的收藏夹和今后新增的收藏夹。读取材料需另行授权。 |
| `archive:read` | 读取已保存的抖音文章 |
| `admin` | 全部允许，包括所有平台 |
| 只有其他权限范围 | 接入点直接以 `FORBIDDEN_SCOPE` 拒绝 |

有两条规则常常出人意料：

- **Key 受限于它创建时的权限范围，哪怕拥有者是管理员。** 自托管实例上几乎每个 Key 都属于 admin 用户；一个只有 `douyin:read` 的 Key，通过 MCP 照样读不了 TikTok，就跟它调 `GET /api/v1/tiktok/video` 会被拒一样。
- `get_task` 按查询的平台或操作检查 `result_id` 所需的权限和角色。读取长期 `task_id` 需要 `media:read` 或 `media:write`。如果原查询指定了身份，读回结果也需要使用该身份的权限。

走 stdio 时没有传输层身份可以约束：代理自己拉起了这个进程，本来就拥有该进程的一切，包括数据库。这是把 stdio 留给本机使用的理由，而不是 HTTP 传输的缺口。

## 客户端配置

下面每个片段都用 `http://127.0.0.1:8000/mcp/`，也就是默认 compose 部署发布的地址。请把它换成客户端真正访问得到的地址（原因见下文**常见错误**），并把 `dtk_YOUR_API_KEY` 换成真实的 Key。

### Claude Code

执行一次即可，它会把这个服务写进 Claude Code 的配置。加上 `--scope project` 可以改为写进当前仓库。

```bash
claude mcp add --transport http dtk http://127.0.0.1:8000/mcp/ \
  --header "Authorization: Bearer dtk_YOUR_API_KEY"
```

### Claude Desktop

`claude_desktop_config.json` 只校验 stdio 服务，而 Claude Desktop 的远程连接器界面走 OAuth，本服务不支持。所以这里通过 `mcp-remote` 中转——它是一个 stdio 进程，把请求转发到 streamable-http 接入点，并且可以携带固定请求头。需要本机装有 Node。打开 **设置 → 开发者 → 编辑配置**，把下面这段合并进去，然后重启应用。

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

Key 走 `env`、请求头的值里不含空格，都是刻意的：`mcp-remote` 的文档写明，Windows 上的 Claude Desktop（以及 Cursor 和 Codex CLI）不会正确转义 `args` 里的空格，会把 `"Authorization: Bearer …"` 弄坏。`X-API-Key:${DTK_API_KEY}` 里没有让这个 bug 生效的地方，而本服务同样接受这个请求头。

### Codex CLI

追加到 `~/.codex/config.toml`，并在启动 Codex 的终端里 `export DTK_API_KEY=dtk_YOUR_API_KEY`。Key 从环境变量读取，配置文件本身可以放心提交。

```toml
[mcp_servers.dtk]
url = "http://127.0.0.1:8000/mcp/"
bearer_token_env_var = "DTK_API_KEY"
```

### Cherry Studio

**设置 → MCP 服务器 → 添加服务器 → 从 JSON 导入**。Cherry Studio 把这种传输方式叫 `streamableHttp`。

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

### 其他支持 streamable-http 的客户端

任何支持 streamable-http 的客户端都能用。它需要发出的请求长这样：

```http
POST http://127.0.0.1:8000/mcp/
Authorization: Bearer dtk_YOUR_API_KEY
Content-Type: application/json
Accept: application/json, text/event-stream
```

`Accept` 里两种媒体类型都必须有。传输层是无状态的，所以请求之间没有 session id 需要携带。

### stdio：同一台机器上的进程

给自己拉起服务进程、通过管道走 JSON-RPC 的代理用。这里没有 HTTP 请求，因此没有 API Key，也不受权限范围限制——调用方就是进程的属主。

```bash
# Runs on the same machine as the database, and reads the same
# environment the API process does. No API key: there is no HTTP
# request to authenticate.
DTK_DATABASE_URL=... DTK_REDIS_URL=... DTK_SECRET_KEY=... \
  python -m dtk.mcp
```

配置来自环境变量，和 API 进程完全一样，所以两边不会对着不同的数据库。日志在任何输出之前就被重定向到 stderr，因为在 stdio 模式下 stdout *就是* JSON-RPC 通道，一行多余的日志就会让客户端断开。

它的前提是网络可达：在默认的 Docker 部署里，Postgres 和 Redis 位于内部网络、不发布任何端口，所以在宿主机上启动的 `python -m dtk.mcp` 根本连不上它们。stdio 适合源码部署，或者本来就能访问这两个存储的进程。如果你跑的是 compose，请用 HTTP 传输——工具和行为完全一致。

## 验证是否可用

在客户端将要运行的那台机器上：

```bash
curl -sS -X POST http://127.0.0.1:8000/mcp/ \
  -H "Authorization: Bearer dtk_YOUR_API_KEY" \
  -H "Content-Type: application/json" \
  -H "Accept: application/json, text/event-stream" \
  -d '{"jsonrpc":"2.0","id":1,"method":"tools/list","params":{}}'
```

响应直接返回 JSON-RPC 对象。`tools/list` 成功时会列出全部 14 个工具。由于服务是无状态的，`tools/list` 和 `tools/call` 都不需要先做 `initialize` 握手，所以这条命令可以直接当健康检查用。

失败时长这样：

- `401`，`"code": "UNAUTHENTICATED"`——没带 Key 请求头，或者 Key 写错了、被撤销了、过期了。
- `403`，`"code": "FORBIDDEN_SCOPE"`——Key 有效，但没有 MCP 接受的平台、媒体、转录或归档权限。
- `307`——末尾的斜杠掉了。
- `200` 且返回控制台的 HTML——你连的根本不是这个 API，或者中间的反向代理没有把 `/mcp/` 透传过去。

一次 `tools/call` 只要碰到平台，就是一次真实的、消耗身份池的请求。想在不花身份的前提下把链路整体跑通，调 `pool_status`：

```bash
curl -sS -X POST http://127.0.0.1:8000/mcp/ \
  -H "Authorization: Bearer dtk_YOUR_API_KEY" \
  -H "Content-Type: application/json" \
  -H "Accept: application/json, text/event-stream" \
  -d '{"jsonrpc":"2.0","id":2,"method":"tools/call","params":{"name":"pool_status","arguments":{}}}'
```

## 常见错误

| 现象 | 原因 | 处理 |
| --- | --- | --- |
| 客户端报连接或认证错误，服务端日志里什么都没有 | 少了末尾斜杠；客户端在 307 之后没有重发 POST | 配置成 `/mcp/`，带上斜杠 |
| 在服务器上能用，从笔记本上不行 | 客户端配置里写的是 `127.0.0.1`。默认 compose 只把 API 发布在回环地址上 | 给客户端一个它访问得到的地址，并且在此之前给实例挂上 TLS——见[安全](./15-security.md) |
| 明明控制台已登录，却报 `401 UNAUTHENTICATED` | 这里不接受会话 Cookie | 创建一个 API Key，用请求头传 |
| 连接时就报 `403 FORBIDDEN_SCOPE` | Key 没有 MCP 接受的平台、媒体、转录或归档权限 | 按要使用的工具重新签发带对应权限的 Key |
| 只有部分调用报 `FORBIDDEN_SCOPE` | Key 只有一个平台的权限，而代理要的是另一个 | 把那个平台的权限范围也补上，或者约束代理的行为 |
| 30 秒左右客户端超时，服务端还在干活 | 客户端的 HTTP 超时低于 `api.mcp_tool_timeout` | 调高客户端超时，或调低 `api.mcp_tool_timeout` |
| 代理在同一个失败调用上死循环 | 它没理会“重试没有用”那句话 | 在系统提示词里要求它先读错误文本再决定是否重试 |
| 代理把返回 `pending` 的调用又跑了一遍 | 它把 `pending` 当成了失败 | 把 `result_id` 传给 `get_task` |
| ID 回来变短了或不对 | 客户端把 ID 当数字解析了 | 全程把 ID 当字符串 |
| `get_content_history` 什么都没返回 | 本实例从未抓过这个 ID | 先抓一次，或加入[关注列表](./08-downloads-and-library.md) |

如果不是配置问题而是工具真的在失败，第一件事是看 `pool_status`，其余的见[故障排查](./14-troubleshooting.md)。

## 接下来读什么

- [REST API 指南](./11-api.md)——MCP 聚焦工具集之外的完整接口。
- [用户与 API 密钥](./09-users-and-api-keys.md)——代理所用 Key 的创建、授权、限流与撤销。
- [核心概念](./04-concepts.md)——`pool_status` 所报告的身份池、调度器和熔断器。
- [运维](./10-operations.md)——在请求日志里找到代理发起的调用，读懂接口健康看板。
- [安全](./15-security.md)——把实例暴露到 localhost 之外以前必须做的事。
