# 后端 API 清单与前端可用性分类

本文盘点项目现有的全部后端能力，作为 React 前端的接口契约基线。

当前状态：**FastAPI 已覆盖单人会话、联机房间、分层模型配置、多模态线索、玩家性格库、关系板建议、房间公共白板与用量可观测性接口，另有 `/login`、`/logout` 两个静态页面**。统一使用 **SQLite WAL（`juben_state.db`）** 持久化会话、房间、显式存档与章节冻结摘要，并在启动时自动平滑迁移存量 JSON 文件。

## 0. 三层 API 的关系

这个项目实际上有三层 API，前端只能看到第一层：

| 层 | 位置 | 调用方 |
| --- | --- | --- |
| HTTP API | `deepseek_app/api/routes.py`、`auth_routes.py` | 浏览器 / React 前端 |
| 应用服务 API | `deepseek_app/application/` | HTTP、房间与后台任务共用 |
| 领域 API | `juben_killer/` | 应用服务 |

分类的核心问题是：**应用层和领域层已有的能力，哪些还没有 HTTP 出口。**

## 0.1 认证与登录（3 个 API + 2 个静态页面）

认证的完整行为、配置格式和安全边界见
[`docs/authentication.md`](authentication.md)。

| # | 方法 | 路径 | 作用 |
| --- | --- | --- | --- |
| A1 | POST | `/api/v1/auth/login` | 明文账号文件登录，设置 `juben_session` Cookie |
| A2 | POST | `/api/v1/auth/logout` | 注销服务端 Session 并清除 Cookie |
| A3 | GET | `/api/v1/auth/me` | 返回当前用户名、角色和过期时间 |
| SP | GET | `/login` | 后端托管的静态登录页，不经过 React |
| SP | GET | `/logout` | 后端托管的静态退出确认页 |

认证配置位于项目根目录 `auth.json`，可通过 `JUBEN_AUTH_FILE` 覆盖。
普通用户只能访问自己的对局；`admin` 可以访问全部对局并修改模型配置。

### `POST /api/v1/auth/login`

公开接口，支持表单和 JSON。请求字段：

```json
{
  "username": "alice",
  "password": "change-alice-password",
  "next": "/"
}
```

成功时创建内存 Session 并设置：

```text
Set-Cookie: juben_session=<随机令牌>; Max-Age=<absolute_hours>; Path=/; HttpOnly; SameSite=Lax
```

表单请求返回 `303`，JSON 请求返回：

```json
{
  "username": "alice",
  "role": "user",
  "expires_at": 1758000000.0
}
```

密码错误返回 `401 invalid_credentials`；超过限流阈值返回
`429 login_rate_limited`，并带 `Retry-After`。

### `POST /api/v1/auth/logout`

删除请求 Cookie 对应的服务端 Session，并清除浏览器 Cookie。JSON 请求返回
`204`，表单请求返回 `303 /login`。

### `GET /api/v1/auth/me`

需要有效 Session，返回 `username`、`role` 和 `expires_at`。未登录返回
`401 authentication_required`。

### 认证中间件与公开路径

以下路径无需登录：

```text
/login
/logout
/api/v1/auth/login
/api/v1/auth/logout
/api/v1/health
```

其余 API 未登录时返回 `401`；其余页面未登录时返回 `303` 并跳到
`/login?next=...`。认证 API 均设置了 `include_in_schema=False`，不会出现在
OpenAPI 和前端生成的类型中。

### Session 与授权

- Session 令牌由 `secrets.token_urlsafe(32)` 生成，只保存在当前进程内存中。
- Session 同时受空闲超时和绝对超时限制，服务重启后需要重新登录。
- 创建对局时写入当前用户的 `owner_id`，并持久化到会话清单。
- 普通用户只能列出和操作自己的对局；访问他人的对局统一返回 `404`。
- `admin` 可以访问全部对局，并调用 `GET/POST /api/v1/config` 和
  `POST /api/v1/config/models`。
- 登录失败按 `(client_ip, username)` 限流；达到阈值后返回 `429`。
- 限流记录不跨进程、不跨重启共享，当前仍只支持单 worker。

## 1. 系统与配置（7 个）

| # | 方法 | 路径 | 作用 |
| --- | --- | --- | --- |
| 1 | GET | `/api/v1/health` | 服务状态、会话数、是否已配置 API 及上游运行态健康（`api_status`：`unconfigured` / `unknown` / `ok` / `auth_error` / `quota_error` / `error`） |
| 2 | GET | `/api/v1/config/status` | 只读配置状态与上游运行态健康，不含 API Key |
| 3 | GET | `/api/v1/config` | 设置表单初值（含 `api_dialect` 与可选 `player_*`/`utility_*` 路由），各类 Key 只回 `*_api_key_set` 布尔 |
| 4 | POST | `/api/v1/config` | 写 `config.ini`、清理供应商能力与健康缓存并热更新运行时客户端 |
| 5 | POST | `/api/v1/config/models` | 服务端代理拉取模型列表（防跨源 Key 泄露与元数据 SSRF） |
| 6 | POST | `/api/v1/config/test` | 以 1-token 轻量探活请求验证 API Key、账号余额/额度与模型可用性（同样防跨源 Key 泄露） |
| 7 | GET | `/api/v1/personas` | 返回开局可选的剧本杀玩家性格标签库 |

### 1.1 API 用量统计（3 个）

只读，所有已登录用户可访问。数据来自脱敏的 `api_usage.log`，不会返回提示词、
回复正文或异常原文。

| # | 方法 | 路径 | 作用 |
| --- | --- | --- | --- |
| U1 | GET | `/api/v1/usage/summary` | 汇总 Token、请求、耗时、缓存、环比、压缩节省（`compaction_saved_tokens`）、参考费用、按档位（`by_tier`）与按脱敏对局（`by_scope`）统计 |
| U2 | GET | `/api/v1/usage/timeseries` | 按小时或天聚合 Token 与 Prefix Cache 命中率趋势；支持 `window` 和 `username` |
| U3 | GET | `/api/v1/usage/records` | 分页、筛选和排序调用明细（含 `provider_tier` 与脱敏 `scope_id`） |

普通用户的 `username` 由服务端强制限制为当前账号；管理员不传时查看全部用户，
传值时查看指定用户。汇总接口额外返回 `available_users` 供管理员筛选。

## 2. 会话生命周期与开局（6 个）

| # | 方法 | 路径 | 作用 |
| --- | --- | --- | --- |
| 6 | POST | `/api/v1/sessions` | 创建会话（加载剧本） |
| 7 | GET | `/api/v1/sessions` | 会话列表，首页用 |
| 8 | GET | `/api/v1/sessions/{sid}` | 会话快照：进度、角色、讨论消息、笔记 |
| 9 | DELETE | `/api/v1/sessions/{sid}` | 删除会话 |
| 10 | GET | `/api/v1/sessions/{sid}/bootstrap` | 角色清单与章节总数，选角色用 |
| 11 | POST | `/api/v1/sessions/{sid}/start` | 选角色开局 |

## 3. 剧本正文与图片线索（2 个）

| # | 方法 | 路径 | 作用 |
| --- | --- | --- | --- |
| 12 | GET | `/api/v1/sessions/{sid}/clues/{act}` | 章节正文与图片清单 |
| 13 | GET | `/api/v1/sessions/{sid}/clues/{act}/images/{name}` | 章节图片，支持嵌套相对资源，白名单校验 |

这两个有硬约束：只返回**真人玩家**自己的章节，且 `act` 必须小于等于当前进度，否则分别返回 `403 chapter_locked` 或 `404 chapter_not_found`。这是防剧透底线，前端不需要也不应该自行判断。

## 4. 玩家笔记（5 个）

| # | 方法 | 路径 | 作用 |
| --- | --- | --- | --- |
| 14 | GET | `/api/v1/sessions/{sid}/notes` | 笔记列表与搜索 |
| 15 | POST | `/api/v1/sessions/{sid}/notes` | 新建笔记 |
| 16 | GET | `/api/v1/sessions/{sid}/notes/{id}` | 单条笔记 |
| 17 | PATCH | `/api/v1/sessions/{sid}/notes/{id}` | 更新笔记，版本冲突返回 409 |
| 18 | DELETE | `/api/v1/sessions/{sid}/notes/{id}` | 删除笔记 |

## 5. 回合：真人 ↔ 主持人 / AI 玩家（4 个）

| # | 方法 | 路径 | 作用 |
| --- | --- | --- | --- |
| 19 | POST | `/api/v1/sessions/{sid}/turns/host` | 主持人回合，支持 `request_hint` 分级扶车 |
| 20 | POST | `/api/v1/sessions/{sid}/turns/host/stream` | 主持人回合，SSE 流式（支持断连取消穿透） |
| 21 | POST | `/api/v1/sessions/{sid}/turns/discuss` | 讨论区发言，支持 `mode=auto\|all\|single` |
| 22 | POST | `/api/v1/sessions/{sid}/turns/discuss/stream` | 讨论区发言，SSE 流式（支持智能调度与断连取消） |
| 22b | POST | `/api/v1/sessions/{sid}/advance` | 人工应急放行阀：仅在模型卡关时手动推进一章 |

前端 `use-turn-stream.ts` 用的是两个 `\*_stream` 端点：因为要 POST 带 body，所以用 `fetch` + `ReadableStream` 手写 SSE 解析，而不是 `EventSource`。

### 5.1 玩家人物关系板与主持人建议（5 个）

| # | 方法 | 路径 | 作用 |
| --- | --- | --- | --- |
| 23 | GET | `/api/v1/sessions/{sid}/relation-board` | 读取当前会话的私人人物关系板 |
| 24 | PUT | `/api/v1/sessions/{sid}/relation-board` | 原子替换关系板，按 revision 防冲突 |
| 24b | GET | `/api/v1/sessions/{sid}/relation-board/suggestions` | 查看主持人提交的关系板增补草案 |
| 24c | POST | `/api/v1/sessions/{sid}/relation-board/suggestions/{id}/accept` | 一键合并采纳主持人建议（不覆盖已有布局） |
| 24d | POST | `/api/v1/sessions/{sid}/relation-board/suggestions/{id}/dismiss` | 忽略该条主持人建议 |

关系板由玩家自己创建，服务端不生成或补全人物关系。节点包含坐标、人物标签、别名和
备注，连线包含关系标签、方向、可信度、状态、证据和备注。整张板保存在 `GameState`
并随单机存档保存；结构或字段非法时返回 `400 invalid_relation_board`，revision
不匹配时返回 `409 relation_board_revision_conflict`。

### 5.2 上下文压缩（5 个）

压缩按 actor（`host` / `player{pid}`）独立维护，原始 `discuss_messages` 不删除。
触发阈值 `auto_compress_token_limit=0` 时关闭自动压缩；大于 0 时，actor 发起回合
前估算完整请求 token，超过阈值就调用该 actor 的独立提示词生成结构化摘要。

| # | 方法 | 路径 | 权限 | 作用 |
| --- | --- | --- | --- | --- |
| 29 | GET | `/api/v1/sessions/{sid}/context/compaction` | 会话所有者 | 查询阈值和各 actor 压缩状态 |
| 30 | PUT | `/api/v1/sessions/{sid}/context/compaction` | 会话所有者 | 设置自动压缩 token 阈值，`0` 关闭 |
| 31 | POST | `/api/v1/sessions/{sid}/context/compaction/compress` | 会话所有者 | 按 `host` / `players` / `all` 压缩上下文 |
| 32 | POST | `/api/v1/sessions/{sid}/context/compaction/undo` | 会话所有者 | 按同一范围撤销最近一次压缩 |
| 33 | POST | `/api/v1/sessions/{sid}/context/compaction/restore` | 会话所有者 | 恢复指定 actor 最近一次压缩前上下文 |
| 33b | POST | `/api/v1/sessions/{sid}/context/digests` | 会话所有者 | 生成或读取指定 `(actor, act)` 的 L2 冻结章节摘要 |

请求与状态字段见
[`docs/spec/backend-api.md`](spec/backend-api.md#58-上下文压缩3)。压缩后的 LLM
历史为：原 system 提示词、`role=user` 的摘要、最近 3 章原文、检查点后的新增消息。
检查点只保留最近一次压缩前完整历史，并随会话清单和显式存档持久化。

前端命令映射：

- 指令由输入框负责执行，注册表在 `web/src/lib/slash-commands.ts`；任何以 `/`
  开头的输入都按指令解析，不会作为发言发给模型，未匹配到注册表时前端提示
  「指令无效」。
- 玩家讨论区输入 `/compact`：压缩全部 AI 玩家；`/undocompact` 撤销全部 AI 玩家。
- 玩家与主持人区输入 `/compact`：压缩主持人；`/undocompact` 撤销主持人。
- 联机房间只有一个合并聊天区，`/compact` 和 `/undocompact` 处理房间内全部 actor，且仅房主可执行。

压缩、撤销压缩与自动压缩成功后，服务端都会往 `discuss_messages` 追加一条
`role=system` 的提示（例如「已压缩上下文：主持人、玩家3(林小雨)……」）。这类
消息只面向界面：历史构造会跳过 `system` 角色，因此不会进入任何 actor 的上下文；
房间会把新提示转成 `message.created` 事件广播给全部成员。

### SSE 事件协议

每条事件都是 `data: {json}\n\n`，另有 `: ping` 心跳块需要跳过。

| type | 字段 | 含义 |
| --- | --- | --- |
| `message` | `role` `content` `timestamp` | 一条已落库的完整消息 |
| `begin` | `player_id` `name` | 某个 AI 玩家开始发言 |
| `token` | `text`，可选 `player_id` | 增量文本 |
| `done` | `actor` `reply` `current_act` `advanced` | 回合结束，`advanced` 表示章节推进 |
| `error` | `code` `message` | 回合失败 |

## 6. 存档（4 个）

| # | 方法 | 路径 | 作用 |
| --- | --- | --- | --- |
| 25 | GET | `/api/v1/sessions/{sid}/saves` | 存档列表 |
| 26 | POST | `/api/v1/sessions/{sid}/saves` | 保存快照 |
| 27 | POST | `/api/v1/sessions/{sid}/saves/{save_id}/load` | 读档并重建 agent |
| 28 | DELETE | `/api/v1/sessions/{sid}/saves/{save_id}` | 删除存档 |

显式存档（JSON `SAVE_VERSION = 3`）与会话当前状态统一持久化至项目根目录 SQLite WAL 数据库 `juben_state.db`（不再使用 `pickle`），启动时自动兼容迁移旧版 `api_sessions/*.json` 与 `api_saves/*.bin`。

## 7. 联机房间

联机房间是独立于单人 `/sessions` 的后端能力，不改变原单人接口。
房间内成员私密笔记、个人关系板和线索按账号隔离，公共白板笔记（`/public-notes`）全房共享并由主持人工具联动；未选择角色由 AI 接管；
所有成员都可以发言、触发 AI 与操作房间共享存档；房主额外负责邀请、开局、关闭、删除、上下文压缩与卡关应急推进。

| # | 方法 | 路径 | 权限 | 作用 |
| --- | --- | --- | --- | --- |
| R1 | POST | `/api/v1/rooms` | 登录用户 | 创建房间，当前账号成为房主 |
| R2 | GET | `/api/v1/rooms` | 登录用户 | 列出当前账号加入的房间 |
| R3 | GET | `/api/v1/rooms/{room_id}` | 房间成员 | 房间状态、成员、角色、消息和当前 `seq` |
| R4 | POST | `/api/v1/rooms/{room_id}/invitations` | 房主 | 创建一次性随机邀请码 |
| R5 | POST | `/api/v1/rooms/join` | 登录用户 | 用邀请码加入等待中的房间 |
| R6 | PATCH | `/api/v1/rooms/{room_id}/members/me` | 房间成员 | 选择/释放角色，修改准备状态 |
| R7 | POST | `/api/v1/rooms/{room_id}/leave` | 非房主成员 | 开局前离开房间 |
| R8 | POST | `/api/v1/rooms/{room_id}/start` | 房主 | 开局，未占角色全部初始化为 AI |
| R9 | POST | `/api/v1/rooms/{room_id}/close` | 房主 | 关闭房间 |
| R10 | DELETE | `/api/v1/rooms/{room_id}` | 房主 | 永久删除房间及其存档 |
| R11 | GET | `/api/v1/rooms/{room_id}/events` | 房间成员 | SSE 增量事件流，支持 `after_seq` |
| R12 | POST | `/api/v1/rooms/{room_id}/messages` | 已选角色成员 | 写入房间讨论消息 |
| R13 | POST | `/api/v1/rooms/{room_id}/turns/host` | 已选角色成员 | 同步主持人回合 |
| R14 | POST | `/api/v1/rooms/{room_id}/turns/host/stream` | 已选角色成员 | SSE 主持人回合 |
| R15 | POST | `/api/v1/rooms/{room_id}/turns/ai` | 已选角色成员 | 同步触发一个或多个 AI 发言 |
| R16 | POST | `/api/v1/rooms/{room_id}/turns/ai/stream` | 已选角色成员 | SSE 触发 AI 发言（支持 `mode=auto\|all\|single` 与断连取消） |
| R16b | POST | `/api/v1/rooms/{room_id}/turns/cancel` | 房主 / 回合发起人 | 立即中止当前正在生成的房间回合 |
| R16c | POST | `/api/v1/rooms/{room_id}/advance` | 房主 | 人工应急放行阀：模型卡关时手动推进一章 |
| R17 | GET | `/api/v1/rooms/{room_id}/notes` | 当前账号 | 获取自己的房间私密笔记 |
| R18 | POST | `/api/v1/rooms/{room_id}/notes` | 当前账号 | 新建自己的房间私密笔记 |
| R19 | GET | `/api/v1/rooms/{room_id}/notes/{id}` | 当前账号 | 读取自己的单条私密笔记 |
| R20 | PATCH | `/api/v1/rooms/{room_id}/notes/{id}` | 当前账号 | 更新自己的私密笔记，revision 冲突返回 409 |
| R21 | DELETE | `/api/v1/rooms/{room_id}/notes/{id}` | 当前账号 | 删除自己的私密笔记 |
| R21b | GET/POST/PATCH/DELETE | `/api/v1/rooms/{room_id}/public-notes` | 房间成员 | 房间公共白板笔记（与主持人 `notes` 工具联动，与成员私密笔记隔离） |
| R22 | GET | `/api/v1/rooms/{room_id}/relation-board` | 房间成员 | 读取当前账号自己的私人关系板 |
| R23 | PUT | `/api/v1/rooms/{room_id}/relation-board` | 房间成员 | 原子替换自己的关系板，revision 冲突返回 409 |
| R23b | GET/POST | `/api/v1/rooms/{room_id}/relation-board/suggestions` | 房间成员 | 查看/采纳/忽略主持人关系板建议草案 |
| R24 | GET | `/api/v1/rooms/{room_id}/clues/{act}` | 已选角色成员 | 返回当前账号所扮角色的已解锁章节 |
| R25 | GET | `/api/v1/rooms/{room_id}/clues/{act}/images/{name}` | 已选角色成员 | 返回该角色章节图片，支持嵌套相对资源 |
| R26 | GET | `/api/v1/rooms/{room_id}/saves` | 房间成员 | 房间共享存档列表 |
| R27 | POST | `/api/v1/rooms/{room_id}/saves` | 房间成员 | 创建房间共享存档 |
| R28 | POST | `/api/v1/rooms/{room_id}/saves/{save_id}/load` | 房间成员 | 读档并重建 Agents（校验 `script_root` 一致） |
| R29 | DELETE | `/api/v1/rooms/{room_id}/saves/{save_id}` | 房间成员 | 删除房间共享存档 |
| R30 | GET | `/api/v1/rooms/{room_id}/context/compaction` | 房间成员 | 查询阈值和各 actor 压缩状态 |
| R31 | PUT | `/api/v1/rooms/{room_id}/context/compaction` | 房主 | 设置自动压缩 token 阈值，`0` 关闭 |
| R32 | POST | `/api/v1/rooms/{room_id}/context/compaction/restore` | 房主 | 恢复指定 actor 最近一次压缩前上下文 |
| R33 | POST | `/api/v1/rooms/{room_id}/context/compaction/compress` | 房主 | 按 `host` / `players` / `all` 压缩上下文 |
| R34 | POST | `/api/v1/rooms/{room_id}/context/compaction/undo` | 房主 | 按同一范围撤销最近一次压缩 |
| R35 | POST | `/api/v1/rooms/{room_id}/context/digests` | 房主 | 生成或读取指定 `(actor, act)` 的 L2 冻结章节摘要 |

### 邀请、角色与隔离

- 邀请码由 `secrets.token_urlsafe(9)` 生成，只对房主显示、单次使用，默认 24 小时过期。
- 未加入房间的账号访问任何房间接口统一返回 `404 room_not_found`，不泄露房间是否存在。
- 角色采用先到先得；同一角色被占用后，其他成员返回 `409 role_already_taken`。
- 开局后角色和成员关系冻结；未选择角色全部变为 AI 玩家。
- 房间笔记完全独立于单人 `GameState.notes`，按账号保存，其他成员无法读取。
- 房间人物关系板同样按账号保存，其他成员和房间共享存档都不可见。
- 线索和图片按当前账号占用的角色返回，不使用单人模式的 `human_player_id`。
- `admin` 不绕过房间成员隔离，必须像普通账号一样创建或加入房间。

### 同步协议

房间状态写入由服务端串行协调，房间 JSON 清单使用原子替换保存。
每个事件都有单调递增的 `seq`：

- 持久事件：成员变化、角色变化、开局、消息、章节推进、回合完成。
- 瞬时事件：`turn.begin` 和 `turn.token`，用于实时显示，不写入磁盘。
- 客户端先读取房间快照，再从 `snapshot.last_seq` 连接 `/events?after_seq=...`。
- 保留日志不足或队列溢出时返回 `sync.required`，客户端必须重新拉取房间快照。
- SSE 事件携带 `id: <seq>`，断线重连可使用标准 `Last-Event-ID`；不传时也可显式传 `after_seq`。
- 房间消息、主持人回合和 AI 回合都支持 `client_message_id` 去重；重试返回第一次的完整结果，不会重复生成。
- 房间清单保存在 `api_rooms/{room_id}.json`，存档保存在 `api_room_saves/{room_id}.bin`，服务重启后自动恢复。

当前仍是单进程房间注册表；多 worker 部署需要粘性路由或共享房间状态，不能直接横向扩容。

## 8. 错误码

HTTP 层统一用错误信封 `{"error": {"code": ..., "message": ...}}`。

| code | HTTP | 场景 |
| --- | --- | --- |
| `chapter_locked` | 403 | 章节尚未解锁 |
| `chapter_not_found` | 404 | 章节或图片不存在 |
| `authentication_required` | 401 | 未登录访问受保护接口 |
| `invalid_credentials` | 401 | 用户名或密码错误 |
| `login_rate_limited` | 429 | 登录失败次数超过限制 |
| `admin_required` | 403 | 普通用户访问管理员配置接口 |
| `save_not_found` | 404 | 存档不存在 |
| `note_not_found` | 404 | 笔记不存在 |
| `note_revision_conflict` | 409 | 笔记 revision 冲突 |
| `invalid_relation_board` | 400 | 关系板字段或引用不合法 |
| `relation_board_revision_conflict` | 409 | 关系板 revision 冲突 |
| `context_compaction_not_found` | 409 | actor 没有可恢复检查点 |
| `context_compression_prompt_missing` | 409 | 压缩提示词为空 |
| `context_compaction_still_exceeds_limit` | 409 | 摘要后仍超过压缩阈值 |
| `invalid_actor` | 409 | actor 不在当前对局 |
| `invalid_scope` | 409 | 批量压缩范围无效 |
| `agent_not_ready` | 409 | 未开局就发起回合 |
| `api_key_missing` | 400 | 未配置 Key 就拉模型列表 |
| `base_url_missing` | 400 | 未配置 Base URL |
| `empty_discuss_message` | 400 | 讨论区空消息且没有点名 AI |
| `invalid_command` | 400 | 以 `/` 开头的发言被当作指令，且没有对应指令（或指令不能当发言发送） |
| `invalid_ai_player` | 400 | 点名的 AI 玩家不存在 |
| `empty_completion` | 502 | 模型返回空回复 |
| `room_not_found` | 404 | 房间不存在或当前账号不是成员 |
| `room_owner_required` | 403 | 非房主执行管理操作 |
| `role_already_taken` | 409 | 角色已被其他账号选择 |
| `room_role_required` | 403 | 未选角色的成员尝试参与对局 |
| `room_not_waiting` | 409 | 已开局或关闭后修改成员/角色 |
| `room_not_active` | 409 | 房间尚未开局或已经关闭 |
| `invalid_invitation` | 404 | 邀请码不存在或已使用 |
| `invitation_expired` | 410 | 邀请码已过期 |
| `sync.required` | SSE | 事件日志缺口，需要重新拉取快照 |
| `internal_error` | 500 | 兜底 |

前端把这些映射成人话文案，集中在 `web/src/lib/queries.ts` 的 `API_ERROR_COPY`。

## 9. 仅供后端内部使用，不要给前端

| 东西 | 位置 | 原因 |
| --- | --- | --- |
| `build_history(actor)` | `GameService` | 内部提示词构造，暴露等于泄露剧本 |
| `api_requests.log` 全文 | `deepseek_app/api_log.py` | 含完整剧本与提示词，不能外泄 |
| 应用事件与内部队列 | `deepseek_app/application/events.py` | 传输前必须投影成明确的 SSE 协议 |

## 10. 安全与部署约束

- **API Key 永不出后端**：`GET /config` 只回 `api_key_set` / `player_api_key_set` / `utility_api_key_set` 布尔，`POST /config` 提交空串表示保持原 Key。
- 回合是**每会话/每房间串行**的；联机房间拆分了 `turn_lock` 与 `record.lock`，LLM 推理期间不阻塞同房只读查询、线索翻页与全站房间列表。
- `POST /config` 会调 `registry.update_runtime()` / `room_manager.update_runtime()` 热替换客户端并清空供应商能力缓存；已开局会话的对局进度与压缩检查点均保留。
- 会话与房间默认采用 **LRU 冷热缓存 + SQLite WAL 懒加载恢复**（默认内存热缓存上限 32 个，淘汰冷会话时自动落盘，不再因历史会话数超过 32 触发 429）。
- 前端与 API 同源（单进程由 Uvicorn 直接托管 `web/dist`），开发时用 Vite proxy 到后端端口。
- `auth.json` 支持 `scrypt$` 与 `pbkdf2_sha256$` 密码哈希（并向下兼容明文），已被 `.gitignore` 忽略；公网部署可配合 `JUBEN_TRUST_PROXY`、`JUBEN_COOKIE_SECURE`、`JUBEN_BLOCK_PRIVATE_BASE_URL` 加固（详见 [`docs/authentication.md`](authentication.md)）。

## 11. 跨平台约束（WSL / Windows 开发）

- 契约唯一来源是 pydantic schema，前端类型可对照 `/openapi.json`，两边不会漂。
- 新增接口必须能在 WSL 和 Windows 上跑同一份测试。`tests/test_api.py` 是纯逻辑、跨平台，新接口照这个模式补。
- 路径一律用 `os.path.join` 或 pathlib 拼接，图片路径不要手写字符串拼斜杠。
- 接口不要返回平台相关的绝对路径。图片走 HTTP 路由，前端只拿 URL。
- `web/dist` 是构建产物，由 `web/.gitignore` 忽略，不入库。

## 12. 已知性能隐患

- 上下文压缩 token 阈值使用确定性字符估算，不调用模型 tokenizer；它用于判断是否
  触发压缩，不保证等于模型计费 token。
- 未开启自动压缩时，`build_actor_history` 仍读取全部讨论消息；开启后，长局请求
  由结构化摘要与最近 3 章原文共同限制。
