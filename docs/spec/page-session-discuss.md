# 页面 spec · 玩家讨论区

- **路由**：`/sessions/:sid/discuss`。
- **实现**：`web/src/routes/session-discuss.tsx` + `lib/use-turn-stream.ts`。
- **目的**：真人玩家与 AI 玩家自由讨论（交叉盘问、对时间线）。**不推进章节**。

## 数据来源

| 接口 | 时机 | 字段 |
| --- | --- | --- |
| `GET /sessions/{sid}` | 进入页面 / 回合后 | `discuss_messages`、`player_names`、`ai_player_ids`、`human_player_id`、`started`、`agent_ready` |
| `POST /sessions/{sid}/turns/discuss/stream` | 发言 / 点名 | 请求 `{content, player_id?, ai_replies?}`；SSE 流 |

### SSE 事件消费
| type | 处理 |
| --- | --- |
| `message` | 真人发言回显、AI 发言定稿 |
| `begin` | 某个 AI 玩家开始发言（`player_id`/`name`）→ 进入「发言中」 |
| `token` | 追加到对应 `player_id` 的气泡 |
| `done` | 回合结束（含 `players` 列表） |
| `error` | 错误提示 |

## 结构与状态

- 页头：标题「玩家讨论区」、说明「这里不推进章节」；右上角徽标：发言中 / N 条发言。
- 在场玩家横排：`ai_player_ids` 映射成玩家徽标（真人标「（你）」）。
- 提示条：未开局、AI 未就绪、回合错误。
- 消息区：`ChatMessageList`，群聊式（AI 靠左、真人靠右）。
- 底部 `ChatComposer` + 工具栏「点名回应」：`只发消息 / 全体 AI / {各玩家}` chips，加一个「仅让 AI 发言」按钮。

### 状态
| 态 | 表现 |
| --- | --- |
| loading | 「载入讨论记录」 |
| error | `ErrorState` + 重试 |
| 空消息 | 空态「还没有讨论记录」 |
| 单个 AI 发言中 | 该玩家进入「发言中」；其余按钮在**同一会话回合串行**下排队/禁用 |

### 请求映射
- 「只发消息」→ `{content}`。
- 「全体 AI」→ `{content, ai_replies: min(aiPlayers.length, 3)}`。
- 点某玩家 → `{content, player_id: pid}`（content 可为空，表示只让该 AI 发言）。
- 「仅让 AI 发言」→ 用当前 `target`，`content` 可空。
- 三者都空 → 前端禁用发送；后端兜底 400 `empty_discuss_message`。

## 错误与边界

- `empty_discuss_message`(400)：前端拦截空发送。
- `invalid_ai_player`(400)：点名的玩家不在场 → 提示刷新。
- `agent_not_ready`(409)：提示去设置。
- 回合串行：同一会话同时只能跑一个回合，第二个请求应显示「正在等待上一个回合结束」（当前实现靠按钮禁用近似）。

## 依赖组件

`common/chat`、`common/markdown`、`common/states`、`common/page-header`、`ui/badge`、`ui/button`。

## 设计稿对照

> 后续可选改进：本轮发言顺序、与我相关的线索、长发言折叠和玩家名字色板。“与我相关的线索”需要前端维护章节与线索的本地映射。
