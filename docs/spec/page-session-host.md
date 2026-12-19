# 页面 spec · 玩家与主持人（核心对话页）

- **路由**：`/sessions/:sid/host`。
- **实现**：`web/src/routes/session-host.tsx` + `lib/use-turn-stream.ts`。
- **目的**：真人玩家与 AI 主持人一对一推进剧情（主持人负责念剧情、推进章节）。

## 数据来源

| 接口 | 时机 | 字段 |
| --- | --- | --- |
| `GET /sessions/{sid}` | 进入页面 / 回合结束后（`useSession`，由 `use-turn-stream` 失效重取） | `discuss_messages`、`player_names`、`human_player_id`、`current_act`、`started`、`agent_ready` |
| `POST /sessions/{sid}/turns/host/stream` | 发送 / 开场 | 请求 `{message}` 或 `{opening:true}`；SSE 流 |

### SSE 事件消费（`use-turn-stream`）
| type | 处理 |
| --- | --- |
| `message` | 落库的完整消息（回显真人发言、主持人定稿） |
| `token` | 追加到流式气泡（无 `player_id` 即主持人） |
| `done` | 回合结束；`advanced=true` 时展示「章节推进到第 N 章」提示 |
| `error` | 显示错误卡片 + 重试 |

实时消息与 `discuss_messages` 通过 `mergeMessages` 合并去重。

## 结构与状态

- 页头：面包屑、标题「玩家与主持人」、副标题（角色名 + 当前章）；右上角徽标：生成中（绿）/ 第 N 章。
- 提示条（按条件出现）：未开局、未就绪（红）、章节推进（绿）、回合错误（红，带「重试」）。
- 消息区：`ChatMessageList`，最大宽度 980px。角色区分——主持人靠左（不同头像）、真人靠右（主色气泡）；Markdown 渲染。
- 底部：`ChatComposer`（多行输入、Ctrl/Cmd+Enter 发送、Esc 取消生成、字符计数）。

### 状态
| 态 | 表现 |
| --- | --- |
| loading | `LoadingState`「载入对话记录」 |
| error | `ErrorState` + 重试 |
| 空消息 | 空态「主持人还没开口」+ 主按钮「让主持人开场」（发 `{opening:true}`） |
| 流式生成中 | 输入区禁用，发送键变「停止生成」，页头显示「生成中」，末位闪烁光标 |

## 交互

- 发送：`{message}` → 真人发言先回显 → 主持人逐字输出 → 定稿。
- 开场：「让主持人开场」→ `{opening:true}`（不记录真人发言，后端会补一条非空触发语）。
- 重新生成 / 重试：错误卡片提供「重试」，用上次 payload 重发。
- 取消：Esc 或停止按钮中断流。
- 章节推进：收到 `done.advanced` → 显示绿色提示 + 「去已知线索」链接。

## 错误与边界

- `session_not_started`(409)：提示先开局。
- `agent_not_ready`(409)：提示去设置，保存后自动就绪。
- `empty_completion`(502)：错误卡片 + 重试。
- 断线：`NetworkError` → 提示连接不上后端 + 重试。
- 长内容不撑破气泡（自动换行、表格/代码块横向滚动）。

## 依赖组件

`common/chat`（ChatComposer / ChatMessageList）、`common/markdown`、`common/states`、`common/page-header`、`ui/badge`、`ui/button`。

## 设计稿对照

> 后续可选改进：本章任务与主持人提示侧栏、流式重连计数。同步和 SSE 回合接口均已实现。
