# 后端 API Spec · juben-agent

> 本文以 **后端实现为准**（`deepseek_app/api/` + `deepseek_app/application/` + `juben_killer/`）逐条描述前端可依赖的契约。字段名、路径、错误码都来自代码，不是设计稿的推测。
> 契约的唯一事实来源是 pydantic schema（`deepseek_app/api/schemas.py`）；前端的类型可用 `web/package.json` 里的 `pnpm gen:api`（跑 `openapi-typescript ../openapi.json`）生成，不要手写重复类型。
> 前端各页面的 spec 见同目录 `page-*.md`，索引见 `README.md`。

---

## 1. 分层与调用关系

这个项目有三层，前端只能看到第一层：

| 层 | 位置 | 调用方 |
| --- | --- | --- |
| HTTP 业务 API | `deepseek_app/api/routes.py` | 浏览器 / React 前端 |
| HTTP 认证层 | `deepseek_app/api/auth.py`、`auth_routes.py` | 浏览器登录页与全局请求中间件 |
| 应用服务 | `deepseek_app/application/` | HTTP 路由与房间编排共用 |
| 领域层 | `juben_killer/` | 应用服务 |

依赖方向固定为 `FastAPI adapter → application → juben_killer`，前端只与 HTTP API 交互。

---

## 2. 运行与部署模型

- **单进程单体**：一个 Uvicorn 进程同时托管 API 与 `web/dist` 前端，同源，因此**没有 CORS 配置**。开发时用 Vite 把 `/api` 代理到后端端口。
- **只适合本机单 worker**：会话注册表与活动 Agent 都在单进程内存里；多 worker 需要共享会话路由或 sticky session，当前不做。
- **Base URL**：`/api/v1`（`APIRouter(prefix="/api/v1")`）。
- **认证**：后端静态页 `/login`，账号配置在 `auth.json`；除明确公开的路径外，HTTP 请求必须携带 `juben_session` Cookie。
- **OpenAPI**：`/openapi.json`，交互式文档 `/docs`；两者位于认证之后，认证接口本身不列入 schema。

---

## 3. 数据与持久化模型

这是本次改动的重点，前端需要知道「会话」与「存档」是两套东西。

| 数据 | 位置 | 格式 | 生命周期 | 说明 |
| --- | --- | --- | --- | --- |
| 会话当前状态 | `api_sessions/{session_id}.json` | JSON | 每次写操作自动落盘 | **新增**。服务重启后用它在内存里重建会话，关闭服务不再丢对局。 |
| 显式存档点 | `api_saves/{session_id}.bin` | pickle | 用户点「保存」时才写 | 可回滚到某一章；按 `session_id` 索引。 |

### 3.1 会话清单（`api_sessions/{session_id}.json`）

```jsonc
{
  "version": 1,
  "session_id": "96515fba…",        // uuid4 hex
  "owner_id": "alice",              // 创建该对局的用户名
  "script_root": "juben",
  "created_at": 1758000000.0,
  "last_seen_at": 1758000123.0,
  "saved_at": 1758000123.0,
  "snapshot": { /* serialize_game_state 的完整快照，见下 */ }
}
```

`snapshot` 字段（由 `juben_killer/game_save.py::serialize_game_state` 产出）：

| 字段 | 类型 | 含义 |
| --- | --- | --- |
| `script_root` | str | 剧本目录 |
| `current_act` | int | 当前章节（未开局为 -1） |
| `human_player_id` | int \| null | 真人角色编号 |
| `ai_player_ids` | int[] | AI 玩家编号 |
| `player_names` | {pid: name} | 角色名 |
| `host_messages` | ChatMessage[] | 旧快照兼容字段；当前前端使用 `discuss_messages` |
| `discuss_messages` | ChatMessage[] | 讨论区消息（前端主用） |
| `context_compaction` | object | 每个 actor 的压缩摘要、最近 3 章原文和最近一次压缩前检查点 |
| `notes` | Note[] | 玩家笔记 |
| `host_last_injected_act` | int | 主持人已注入到第几章（防重复注入） |
| `player_last_injected_act` | {pid: int} | 每个 AI 玩家已注入到第几章 |
| `host_chapter_anchors` | [[int, msg]] | 主持人章节注入锚点 |
| `player_chapter_anchors` | {pid: [[int, msg]]} | 每个 AI 玩家的章节锚点 |
| `name` / `saved_at` | str / float | 自动命名与时间戳 |

**行为约定：**

- 会话在以下时机自动落盘：`POST /sessions`（创建）、`POST .../start`（开局）、每个主持人/讨论回合结束、笔记增删改、人物关系板保存、`POST .../saves/{id}/load`（读档）、以及服务关闭时的兜底。
- 修改上下文压缩阈值或恢复某个 actor 的压缩前上下文时也会立即落盘；旧快照缺少
  `context_compaction` 时按空状态兼容恢复。
- 服务启动时，`SessionRegistry._restore()` 遍历 `api_sessions/` 重建会话：**状态与笔记完整恢复**；Agent（主持人 / AI 玩家）在配置可用时一并重建（含章节注入锚点）。
- `DELETE /sessions/{sid}` 会同时删除清单文件与内存记录。
- 页面刷新 / 重启服务后，`GET /sessions` 仍能列出历史对局，`GET /sessions/{sid}/saves` 也仍可访问。
- 场景：如果会话创建时**未配置模型**（`client=None`），对局仍会被持久化，`agent_ready=false`；之后在设置里配好 Key 并保存，运行时会**原地重建 Agent**，无需重新开局（见 `update_runtime`）。

> 说明：`api_sessions/` 与 `api_saves/` 都是本地用户数据，已在 `.gitignore` 中忽略。清单里的 `player_names` 等字典键在 JSON 往返后会变成字符串，恢复逻辑已统一转回 `int`。

---

## 4. 通用约定

- **错误信封**：所有非 2xx 返回 `{"error": {"code": str, "message": str, "details": {…}}}`。前端把 `code` 映射成人话文案（见 `web/src/lib/queries.ts` 的 `API_ERROR_COPY`）。
- **时间戳**：统一用 Unix 秒（float），前端自行格式化相对时间。
- **校验错误**：FastAPI 默认返回 422，结构为 `{"detail": [...]}`；前端把它归一到 `validation_error`。
- **ID**：`session_id` 是 `uuid4().hex`；`note_id` / `save_id` 为短字符串。

### 4.1 错误码表

| code | HTTP | 触发场景 | 前端建议 |
| --- | --- | --- | --- |
| `session_not_found` | 404 | 会话不存在（含重启后找不到） | 跳回对局列表 |
| `script_not_found` | 404 | 创建会话时剧本目录不存在 | 表单内联报错 |
| `invalid_script_root` | 400 | 剧本路径非法 / 越权 | 表单内联报错 |
| `script_not_loaded` | 409 | 会话未加载剧本 | 提示重建对局 |
| `session_not_started` | 409 | 未选角色就发起回合 / 存档 / 看线索 | 唤起「选择角色」 |
| `invalid_human_player` | 400 | `human_pid` 不在剧本里 | 表单内联报错 |
| `invalid_ai_player` | 400 | 点名的 AI 玩家不在场 | 刷新后重试 |
| `agent_not_ready` | 409 | 主持人与 AI 玩家未就绪（未配 Key） | 引导去设置 |
| `empty_discuss_message` | 400 | 讨论区空消息且未点名 AI | 输入框校验 |
| `empty_completion` | 502 | 模型返回空回复 | 重试 |
| `chapter_not_found` | 404 | 章节超出范围 | 回到第一章 |
| `chapter_locked` | 403 | 章节未解锁（防剧透） | 锁定占位，不显示标题 |
| `image_not_found` | 404 | 图片不存在 | 图片占位 + 重试 |
| `unsupported_image_type` | 415 | 非 jpg/jpeg/png/gif | 占位提示 |
| `note_not_found` | 404 | 笔记不存在 | 刷新列表 |
| `note_revision_conflict` | 409 | 笔记 revision 过期 | 版本对比对话框 |
| `invalid_relation_board` | 400 | 关系板字段或连线引用非法 | 检查字段，保留本地草稿 |
| `relation_board_revision_conflict` | 409 | 关系板 revision 过期 | 提示重新载入，禁止静默覆盖 |
| `context_compaction_not_found` | 409 | 指定 actor 没有可恢复的压缩检查点 | 刷新状态后重试 |
| `context_compression_prompt_missing` | 409 | 压缩提示词为空，拒绝调用模型 | 检查后端提示词配置 |
| `context_compaction_still_exceeds_limit` | 409 | 摘要后上下文仍超过阈值 | 调大阈值或改用上下文更小的模型 |
| `invalid_actor` | 409 | 压缩或恢复时 actor 不在当前对局 | 刷新角色列表 |
| `invalid_scope` | 409 | 批量压缩范围不是 `host` / `players` / `all` | 刷新页面后重试 |
| `authentication_required` | 401 | 未登录或 Session 已失效 | 跳转到后端 `/login` |
| `invalid_credentials` | 401 | 用户名或密码错误 | 登录页内联提示 |
| `login_rate_limited` | 429 | 登录失败次数达到上限 | 按 `Retry-After` 等待 |
| `admin_required` | 403 | 普通用户访问管理员配置接口 | 隐藏入口或提示无权限 |
| `invalid_note_update` | 400 | 笔记更新参数非法 | 内联报错 |
| `save_not_found` | 404 | 存档不存在 | 刷新列表 |
| `api_key_missing` | 400 | 拉模型列表但没 Key | 设置页内联 |
| `base_url_missing` | 400 | 拉模型列表但没 Base URL | 设置页内联 |
| `session_limit_reached` | 429 | 会话数达上限（默认 32） | 引导删除旧对局 |
| `invalid_request` | 400 | 兜底 ValueError | 内联报错 |
| `not_found` | 404 | 兜底 KeyError | 通用 |
| `internal_error` | 500 | 兜底 | 提示看后端日志 |

---

## 5. 接口清单

React 前端使用原有 28 个业务接口，分七组。以下 `{sid}` = `session_id`。
认证层另有 3 个接口和 2 个静态页面，不进入前端生成类型。

### 5.0 认证（3 个 API + 2 个静态页面）

| 方法 | 完整路径 | 作用 |
| --- | --- | --- |
| GET | `/login` | 后端静态登录页；已登录时跳转 |
| GET | `/logout` | 后端静态退出确认页 |
| POST | `/api/v1/auth/login` | 校验账号密码并设置 `juben_session` Cookie |
| POST | `/api/v1/auth/logout` | 删除服务端 Session 并清除 Cookie |
| GET | `/api/v1/auth/me` | 返回当前 `username`、`role`、`expires_at` |

登录接口同时支持 HTML 表单和 JSON。公开路径只有 `/login`、`/logout`、
`/api/v1/auth/login`、`/api/v1/auth/logout` 和 `/api/v1/health`。普通用户的
对局访问按 `owner_id` 隔离；`admin` 可以访问全部对局并修改模型配置。完整说明见
[`docs/authentication.md`](../authentication.md)。

### 5.1 系统与配置（5）

#### `GET /health` → `HealthResponse`

```jsonc
{ "status": "ok", "sessions": 3, "api_configured": true }
```

`sessions` 为当前内存中的会话数（含重启恢复的）；`api_configured` = 客户端存在且有 model。

#### `GET /config/status` → `ConfigStatusResponse`

```jsonc
{ "configured": true, "model": "deepseek-chat", "base_url": "https://api.deepseek.com" }
```

只读，**绝不返回 API Key**。

#### `GET /config` → `ConfigDetailResponse`

```jsonc
{
  "configured": true,
  "api_key_set": true,          // 只回布尔，绝不回真实 Key
  "model": "deepseek-chat",
  "base_url": "https://api.deepseek.com",
  "beta_base_url": "https://api.deepseek.com/beta",
  "thinking": "enabled",         // enabled | disabled
  "reasoning_effort": "high",    // low | medium | high | xhigh | max
  "temperature": 0.7,
  "max_tokens": 2048,
  "top_p": 1.0,
  "system_prompt": "…"
}
```

#### `POST /config` → `ConfigSaveResponse`

请求体 `ConfigSaveRequest`（都可选，只提交要改的字段）：

```jsonc
{
  "api_key": null,          // 留空 / null = 保持原 Key（避免表单占位把 Key 清掉）
  "model": "deepseek-chat",
  "base_url": "https://api.deepseek.com",
  "beta_base_url": "…",
  "thinking": "enabled",
  "reasoning_effort": "high",
  "temperature": 0.7,
  "max_tokens": 2048,
  "top_p": 1.0,
  "system_prompt": "…"
}
```

响应：

```jsonc
{ "saved": true, "configured": true, "api_key_set": true,
  "model": "deepseek-chat", "base_url": "…", "config_path": "/abs/config.ini" }
```

副作用：写入 `config.ini` 并热替换运行时客户端；**所有已开局会话原地重建 Agent**（保留进度与章节锚点），因此改完配置无需重新开局。

#### `POST /config/models` → `ModelListResponse`

请求体同 `ConfigSaveRequest`（可用表单里尚未保存的 Key/Base URL）。响应：

```jsonc
{ "models": ["deepseek-chat", "deepseek-reasoner"], "error": "" }
```

缺 Key / Base URL 时分别 400 `api_key_missing` / `base_url_missing`。

### 5.2 会话生命周期与开局（6）

#### `POST /sessions` → `SessionSummaryResponse`（201）

请求体 `{ "script_root": "juben" }`（默认 `juben`，须是项目内相对目录，含 `..` 越权会被拒）。

响应 `SessionSummary`：

```jsonc
{ "session_id": "96515fba…", "script_root": "juben",
  "created_at": 1758000000.0, "last_seen_at": 1758000000.0,
  "current_act": -1, "started": false, "agent_ready": false }
```

#### `GET /sessions` → `SessionSummary[]`

按创建时间升序。首页对局列表用。

#### `GET /sessions/{sid}` → `SessionStateResponse`

`SessionSummary` + 运行时状态：

```jsonc
{
  "session_id": "…", "script_root": "juben",
  "created_at": 0, "last_seen_at": 0, "current_act": 7,
  "started": true, "agent_ready": true,
  "human_player_id": 1,
  "ai_player_ids": [2,3,4,5,6],
  "player_names": { "1": "日向彼方", "2": "…" },   // JSON 里键是字符串
  "discuss_messages": [ { "role": "host", "content": "…", "timestamp": 0 } ],
  "notes": [ { "id": "…", "title": "…", "content": "…",
               "created_at": 0, "updated_at": 0, "revision": 1 } ]
}
```

#### `DELETE /sessions/{sid}` → `{ "session_id": "…", "deleted": true }`

删除内存记录 + 会话清单文件。

#### `GET /sessions/{sid}/bootstrap` → `BootstrapResponse`

选角色用；**开局前也可调用**：

```jsonc
{ "session_id": "…", "script_root": "juben",
  "players": [ { "pid": 1, "name": "日向彼方" }, … ],
  "max_act": 23, "human_player_id": null, "started": false }
```

#### `POST /sessions/{sid}/start` → `SessionStartResponse`

请求体 `{ "human_pid": 1 }`。响应 `{ "session_id": "…", "human_pid": 1, "agent_ready": true }`。

`agent_ready=false` 表示模型未配置或初始化失败，但**对局照样开始**（状态已就位，`current_act` 置 0）。错误：`invalid_human_player`(400)、`script_not_loaded`(409)。

### 5.3 剧本正文与图片线索（2）

#### `GET /sessions/{sid}/clues/{act}` → `ClueChapterResponse`

```jsonc
{ "session_id": "…", "act": 7, "title": "第七章 …",
  "content": "Markdown 正文",
  "images": [ { "name": "悖论链条.assets/imgs/1.jpg",
                "url": "/api/v1/sessions/…/clues/7/images/悖论链条.assets/imgs/1.jpg" } ] }
```

**硬约束**：只返回**真人玩家自己**的章节，且 `act ≤ current_act`。否则 `chapter_locked`(403)；`act` 越界为 `chapter_not_found`(404)；未开局为 `session_not_started`(409)。

#### `GET /sessions/{sid}/clues/{act}/images/{name}` → 图片二进制

白名单校验：只允许返回该章 `player_image_entries` 里的资源名。资源名支持章节直属
文件名和 Markdown 相对路径；支持 `.jpg/.jpeg/.png/.gif`，其余 415。绝对路径、
`..` 越界和未引用资源均不可访问。

### 5.4 玩家笔记（5）

`Note`：

```jsonc
{ "id": "…", "title": "时间线", "content": "Markdown",
  "created_at": 0, "updated_at": 0, "revision": 1 }
```

| 方法 | 路径 | 请求 | 响应 | 备注 |
| --- | --- | --- | --- | --- |
| GET | `/sessions/{sid}/notes?query=` | — | `Note[]` | `query` 匹配标题或正文，最新在前 |
| POST | `/sessions/{sid}/notes` | `{title, content}` | `Note`(201) | 标题去空格后不能为空 |
| GET | `/sessions/{sid}/notes/{id}` | — | `Note` | 不存在 404 |
| PATCH | `/sessions/{sid}/notes/{id}` | `{title, content, expected_revision?}` | `Note` | revision 过期 409 `note_revision_conflict` |
| DELETE | `/sessions/{sid}/notes/{id}` | — | `{note_id, deleted}` | 不存在 404 |

**乐观锁**：`expected_revision` 是可选整数；不一致时返回 409，前端需做「你的版本 / 服务器版本」对比。

### 5.5 回合：真人 ↔ 主持人 / AI 玩家（4）

| 方法 | 路径 | 请求 | 响应 |
| --- | --- | --- | --- |
| POST | `/sessions/{sid}/turns/host` | `HostTurnRequest` | 完整回复（非流式） |
| POST | `/sessions/{sid}/turns/host/stream` | `HostTurnRequest` | SSE |
| POST | `/sessions/{sid}/turns/discuss` | `DiscussTurnRequest` | 完整回复（非流式） |
| POST | `/sessions/{sid}/turns/discuss/stream` | `DiscussTurnRequest` | SSE |

`HostTurnRequest`：`{ "message": "…", "opening": false }`（`opening=true` 表示开局触发的主持人开场白，不记录真人发言）。

`DiscussTurnRequest`：`{ "content": "…", "player_id": null, "ai_replies": 0 }`（`player_id` 指定单个 AI 发言；`ai_replies` 为前 N 个 AI 依次回应；两者都空且 `content` 也为空 → 400 `empty_discuss_message`）。

**非流式响应**（`done` 事件对象）：

```jsonc
{ "type": "done", "actor": "host", "reply": "…",
  "current_act": 7, "advanced": false }
```

讨论回合为 `{ "type": "done", "actor": "discuss", "reply": "", "current_act": 7, "advanced": false, "players": [2,3] }`。

**前置校验**：未开局 → 409 `session_not_started`；无 Agent → 409 `agent_not_ready`；模型空回复 → 502 `empty_completion`。同一会话的回合**串行**（会话锁），并发会排队。

### 5.6 人物关系板（2）

关系板是玩家自己的推理数据，不是服务端生成的隐藏人物关系。

`RelationBoard`：

```jsonc
{
  "session_id": "…",
  "revision": 3,
  "nodes": [
    {
      "id": "node-1",
      "player_id": 2,
      "label": "管家",
      "aliases": ["老周"],
      "note": "案发前去过仓库",
      "position": { "x": 120, "y": 80 }
    }
  ],
  "edges": [
    {
      "id": "edge-1",
      "source_id": "node-1",
      "target_id": "node-2",
      "label": "隐瞒债务",
      "category": "debt",
      "direction": "forward",
      "certainty": "guess",
      "status": "current",
      "evidence": "第二章的账本",
      "note": "待向管家确认"
    }
  ]
}
```

| 方法 | 路径 | 请求 | 响应 | 备注 |
| --- | --- | --- | --- | --- |
| GET | `/sessions/{sid}/relation-board` | — | `RelationBoard` | 新会话返回 `revision=0` 和空数组 |
| PUT | `/sessions/{sid}/relation-board` | `{expected_revision, nodes, edges}` | `RelationBoard` | 原子替换；成功时 revision 加一 |

结构或字段非法返回 400 `invalid_relation_board`；`expected_revision` 不一致返回
409 `relation_board_revision_conflict`。关系板保存在 `GameState` 并进入单机存档。

### 5.7 存档（4）

`SaveSummary`：`{ save_id, name, saved_at, script_root, current_act }`。

| 方法 | 路径 | 请求 | 响应 |
| --- | --- | --- | --- |
| GET | `/sessions/{sid}/saves` | — | `{ session_id, saves: SaveSummary[] }` |
| POST | `/sessions/{sid}/saves` | `{ name? }` | `{ session_id, saves: SaveSummary[] }`(201) |
| POST | `/sessions/{sid}/saves/{save_id}/load` | `{}` | `SaveLoadResponse` |
| DELETE | `/sessions/{sid}/saves/{save_id}` | — | `{ session_id, save_id, deleted }` |

- `POST .../saves`：未开局 → 409 `session_not_started`；`name` 留空自动命名。
- `POST .../load`：读档后用快照整体替换会话状态并重建 Agent（含章节锚点），响应：

```jsonc
{ "session_id": "…", "save_id": "…", "name": "第一幕",
  "current_act": 0, "human_player_id": 1, "ai_player_ids": [2,3,4,5,6],
  "player_names": { "1": "日向彼方" }, "discuss_messages": [ … ] }
```

- 存档与「会话清单」是两套：读档会**同时**更新会话清单（因为也是一次状态写）。

---

### 5.8 上下文压缩（5）

压缩按 actor 独立执行，支持 `host` 与 `player{pid}`。原始
`discuss_messages` 永远保留；压缩结果只改变下一次 LLM 请求的 actor 视角历史，
不会删除前端可见聊天记录。

| 方法 | 路径 | 权限 | 请求 / 响应 |
| --- | --- | --- | --- |
| GET | `/sessions/{sid}/context/compaction` | 会话所有者 | 压缩阈值与各 actor 状态 |
| PUT | `/sessions/{sid}/context/compaction` | 会话所有者 | `{ "auto_compress_token_limit": 64000 }` |
| POST | `/sessions/{sid}/context/compaction/compress` | 会话所有者 | `{ "scope": "host" \| "players" \| "all" }` |
| POST | `/sessions/{sid}/context/compaction/undo` | 会话所有者 | 与 `compress` 相同的 `scope` |
| POST | `/sessions/{sid}/context/compaction/restore` | 会话所有者 | `{ "actor": "host" }`，恢复压缩前历史 |

`auto_compress_token_limit` 必须是非负整数；`0` 表示关闭自动压缩。每个主持人 /
AI 玩家在发起自己的回合前，如果完整请求的估算 token 超过阈值，就先用该 actor
的提示词调用同一模型的非流式接口生成结构化摘要。压缩时不改写原消息，只在请求
末尾追加压缩提示词；成功后按以下顺序重建该 actor 的 LLM 历史：

```text
原 system 提示词
+ role=user 的 [历史压缩摘要]
+ 最近 3 章的原始章节、线索与对话
+ 压缩检查点之后新增的消息
```

每两次压缩之间可以继续累积章节；下一次触发压缩时会再次收敛到当时最近 3 章。
检查点只保留最近一次压缩前的完整 actor 上下文。`restore` 成功后清除该检查点，
从完整 `discuss_messages` 恢复压缩前上下文，并把压缩后新增的消息继续纳入历史。

前端输入框对以下命令做精确匹配，命中后不会把命令写入讨论记录：

- 玩家讨论区 `/compact` → `scope=players`，`/undocompact` → `scope=players`
- 玩家与主持人区 `/compact` → `scope=host`，`/undocompact` → `scope=host`
- 联机房间合并聊天区 `/compact` / `/undocompact` → `scope=all`，仅房主可执行

输入框以 `/` 开头时弹出指令预选菜单（↑/↓ 选择，Enter/Tab 回填，Esc 关闭），
选中只回填文本、不直接执行。任何以 `/` 开头的输入都按指令解析：未命中注册表时
前端提示「指令无效」并保留草稿，后端也会拒绝这类发言（`invalid_command`，
400），确保指令永远不会进入 LLM 上下文。

压缩、撤销压缩与自动压缩成功后，服务端都会往 `discuss_messages` 追加一条
`role=system` 提示（例如「已压缩上下文：主持人、玩家3(林小雨)。最近 3 章的线索
与对话保持原样……」）。历史构造跳过 `system` 角色，所以这条提示只用于界面展示，
不影响任何 actor 的上下文与 token 估算口径；房间会把新提示广播成
`message.created` 事件。

设置界面的「自动压缩阈值（Auto Compaction Tokens）」位于 Max Tokens 下方。
输入值 `0` 表示关闭自动压缩；该值属于当前单人会话或联机房间，不写入全局
`config.ini`。

状态响应示例：

```jsonc
{
  "session_id": "…",
  "auto_compress_token_limit": 64000,
  "actors": [
    {
      "actor": "host",
      "active": true,
      "summary_chars": 482,
      "summarized_raw_message_count": 120,
      "recent_start_act": 8,
      "created_at": 1758000000.0
    }
  ]
}
```

在联机房间中，房主才能修改阈值、压缩或恢复检查点；房间成员只能查询状态。房间接口
与单人会话语义相同，路径前缀为 `/rooms/{room_id}/context/compaction`。

### 5.9 剧本库（2）

供「剧本库」页面枚举项目根目录下的剧本；**只读**，任何登录用户都可见。

| 方法 | 路径 | 作用 |
| --- | --- | --- |
| GET | `/scripts` | 列出所有剧本 |
| GET | `/scripts/{script_root}/cover` | 剧本封面图 |

`GET /scripts` → `ScriptSummary[]`：

```jsonc
[{
  "script_root": "juben",        // 目录名，创建会话时作为 POST /sessions 的 script_root
  "name": "猫岛谋杀循环",         // 取剧本 0/0.md 的第一个 Markdown 标题（去掉《》）
  "chapter_count": 24,           // 0/ 下的 N.md 数量
  "player_count": 6,             // 1..N 角色目录数（不含 0/ 主持人目录）
  "cover_url": "/api/v1/scripts/juben/cover"   // 没有封面时为 null
}]
```

- **判定为剧本目录**：目录下有 `0/` 子目录，且里面至少有一个 `N.md`。代码 / 依赖目录（`web`、`deepseek_app`、`node_modules`、`docs` 等）会被跳过。
- **封面约定**：放在剧本目录根下，文件名任选其一 —— `cover.jpg` / `cover.jpeg` / `cover.png` / `cover.webp` / `cover.gif`。缺封面时 `cover_url` 为 `null`，前端退化成「渐变 + 剧本名首字」占位封面。
- `GET /scripts/{script_root}/cover`：无封面返回 404 `cover_not_found`；`script_root` 会做项目内路径校验，越权返回 400 `invalid_script_root`。

### 5.10 API 用量统计（3）

只读，所有已登录用户都可访问。数据来自脱敏的 `api_usage.log`，不会返回提示词、
回复正文、API Key 或异常原文。完整的请求日志 `api_requests.log` 仍无 HTTP 出口。

三个接口都接受 `window=all|24h|7d`，默认 `24h`：

| 方法 | 路径 | 作用 |
| --- | --- | --- |
| GET | `/usage/summary` | Token、请求数、平均/P95 耗时、缓存命中率和环比 |
| GET | `/usage/timeseries` | 24h 按小时、7d/all 按天补齐零值的趋势点 |
| GET | `/usage/records` | 按时间、Token 或耗时排序的分页调用明细 |

`summary` 的 `delta` 与上一等长周期比较；`window=all` 时全部为 `null`。旧版
`api_usage.log` 记录会被标记为 `legacy=true`，Token 保留，缺失的耗时返回
`null`。`records` 支持 `status`、`model`、`actor`、`kind`、`page`、`size`、
`sort` 和 `order` 参数。

前端实现位于 `web/src/routes/stats.tsx`，数据查询封装位于
`web/src/lib/queries.ts`。

## 6. SSE 事件协议

流式端点返回 `Content-Type: text/event-stream`，响应头含 `Cache-Control: no-cache, no-transform`、`Connection: keep-alive`、`X-Accel-Buffering: no`。

- 每条事件形如 `data: {json}\n\n`。
- **心跳**：每 15 秒无数据时发 `: ping\n\n`（注释块，前端需跳过）。
- 前端用 `fetch` + `ReadableStream` 手写解析（因为要 POST + body），见 `web/src/lib/use-turn-stream.ts`。

| type | 字段 | 含义 |
| --- | --- | --- |
| `message` | `role` `content` `timestamp` | 一条已落库的完整消息（真人发言 / 主持人或 AI 回复定稿） |
| `begin` | `player_id` `name` | 某个 AI 玩家开始发言（讨论区） |
| `token` | `text`，可选 `player_id` | 增量文本；主持人回合无 `player_id` |
| `done` | `actor` `reply` `current_act` `advanced`（讨论区另有 `players`） | 回合结束；`advanced=true` 表示章节推进 |
| `error` | `code` `message` | 回合失败 |

**事件顺序示例（主持人在线）**：`message`（回显真人发言，若有）→ 若干 `token` → `message`（主持人定稿）→ `done`。

---

## 7. 领域与产品约束（前端必须遵守）

1. **防剧透底线**：真人玩家只能看到自己角色的章节，且 `act ≤ current_act`。未解锁章节前端不自行判断，交由后端 403；UI 上不显示未解锁章节的标题/摘要/字数/缩略图。
2. **回合串行**：同一会话同时只能有一个回合在跑，UI 上第二个请求应显示「等待上一个回合结束」。
3. **会话上限**：默认 32，无 TTL 回收；达上限返回 429。
4. **`agent_ready` 与 `started` 独立**：可以先开局（`started=true`）但 `agent_not_ready`（没配 Key）；配好 Key 后原地就绪。
5. **剧本格式**：主持人章节 `juben/0/<act>.md`，玩家章节 `juben/<pid>/<act>.md`，角色提示词 `juben/<pid>/system.md`，章节图片 `juben/<pid>/<act>/`。

---

## 8. 安全约束

- **认证边界**：除 5 个公开路径外，API 和前端静态资源都要求有效 Session；页面请求在未登录时跳转登录页，API 返回 `401`。
- **对局归属**：会话、笔记、线索和存档操作都先通过带 `owner_id` 过滤的会话记录解析；普通用户访问他人对局返回 `404`。
- **API Key 永不出后端**：`GET /config` 只回 `api_key_set` 布尔；`POST /config` 提交空串表示保持原 Key。前端任何位置不得回显完整 Key，也不提供「复制 Key」。
- **完整提示词与日志不外泄**：`api_requests.log` 含完整剧本，无 HTTP 出口；统计接口只给聚合数字，不给请求正文。
- **敏感文件**：`auth.json`、`config.ini`、`api_saves/`、`api_sessions/`、
  `api_rooms/`、`api_room_saves/`、`api_requests.log` 都属本地用户数据，发布前清理。
- **传输安全**：当前部署不使用 HTTPS，密码和 Session Cookie 在网络中明文传输；公网部署必须在外层提供 HTTPS 或改用可信网络。

---

## 9. 已知限制 / 后续

- 会话清单会随每次写操作整体重写（≤32 局、本机单用户，成本可接受）；更大规模应改成增量写或数据库。
- 上下文压缩只按启发式字符数估算 token，未接入模型真实 tokenizer；该数值用于
  触发阈值判断，不等同于服务端计费 token。
- 未压缩时 `build_actor_history` 仍会读取全部 `discuss_messages`；开启自动压缩后
  长局请求由摘要和最近 3 章原文共同限制。
- 会话清单没有 TTL/清理策略；删除会话会删清单，但存档文件（`api_saves/{sid}.bin`）不会随会话删除而清理。
- 认证 Session 和登录限流只存在于单进程内存，服务重启会清除；`auth.json` 使用明文密码。
- 多进程 / 多标签页并发操作同一会话不受支持。
