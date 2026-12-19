# 前端 Spec 索引 · juben-agent

> 这套文档把**后端契约**与**前端页面**对齐：每个页面单独一份 spec，说明它用哪些接口、有哪些状态、交互怎么写、错误怎么处理。
> 后端总纲见 [`backend-api.md`](./backend-api.md)。契约事实来源是 `deepseek_app/api/schemas.py`，前端类型用 `pnpm gen:api` 从 `/openapi.json` 生成。

## 设计稿 spec（首推）

- [`frontend.md`](./frontend.md) —— **按设计稿 PDF 写的前端 spec**：设计系统、72px 图标栏外壳、路由、每个设计页的布局/状态/交互/接口绑定、组件库清单、后端缺口、落地清单。**要按设计稿实现前端，先看这份。**

下面 `page-*.md` 是**按当前实现**写的逐页接口绑定参考，仍可用于对照现状。

## 页面清单

| 页面 | 路由 | 实现 | Spec |
| --- | --- | --- | --- |
| 应用外壳（导航 + 顶栏） | 全站 | `components/layout/*` | [page-app-shell.md](./page-app-shell.md) |
| 对局列表 | `/sessions` | `routes/sessions-list.tsx` | [page-sessions-list.md](./page-sessions-list.md) |
| 开局 / 选择角色 | `/sessions/:sid/start` | `routes/session-start.tsx` | [page-session-start.md](./page-session-start.md) |
| 玩家与主持人 | `/sessions/:sid/host` | `routes/session-host.tsx` | [page-session-host.md](./page-session-host.md) |
| 玩家讨论区 | `/sessions/:sid/discuss` | `routes/session-discuss.tsx` | [page-session-discuss.md](./page-session-discuss.md) |
| 已知线索 | `/sessions/:sid/clues[/:act]` | `routes/session-clues.tsx` | [page-session-clues.md](./page-session-clues.md) |
| 玩家笔记 | `/sessions/:sid/notes` | `routes/session-notes.tsx` | [page-session-notes.md](./page-session-notes.md) |
| 人物关系板 | `/sessions/:sid/relations` | `routes/session-relations.tsx` | [page-relation-board.md](./page-relation-board.md) |
| 联机人物关系板 | `/rooms/:roomId/relations` | `routes/room-relations.tsx`、`components/relations/*` | [page-relation-board.md](./page-relation-board.md) |
| 存档管理 | `/sessions/:sid/saves` | `routes/session-saves.tsx` | [page-session-saves.md](./page-session-saves.md) |
| 设置 | `/settings` | `routes/settings.tsx` | [page-settings.md](./page-settings.md) |
| 服务与统计 | `/stats` | `routes/stats.tsx` | [page-stats.md](./page-stats.md) |
| 404 | `*` | `routes/not-found.tsx` | [page-not-found.md](./page-not-found.md) |

## 每页 spec 的统一结构

1. **路由与实现** —— 页面挂在哪个 path，对应哪个组件。
2. **数据来源** —— 用到的接口、调用时机、消费的字段。
3. **结构与状态** —— 布局分区；loading / empty / error / 特殊态（锁定、流式、冲突）。
4. **交互** —— 用户动作 → 发生什么。
5. **错误与边界** —— 逐条列接口错误码在该页的表现。
6. **依赖组件** —— 复用的 UI 组件。

## 全局约定（各页通用）

- **数据层**：服务端状态用 TanStack Query（`web/src/lib/queries.ts`），流式回合用 `use-turn-stream.ts`（`fetch` + `ReadableStream` 手写 SSE 解析，因为要 POST + body）。
- **错误文案**：接口错误码统一经 `describeError()` 映射成人话，集中在 `queries.ts` 的 `API_ERROR_COPY`；不要在各页散写。
- **主题**：深色沉浸（默认）+ 浅色樱花，切换记在浏览器本地。
- **防剧透**：未解锁章节不显示标题/摘要/字数/缩略图，由后端 403 兜底，前端不自行判断解锁。
- **状态**：所有接口都要有 loading / empty / error 三态；错误必须给可执行按钮，不能只弹红字。

## 关于设计稿

> **待补**：Figma 设计稿尚未接入（链接需登录、前端渲染，抓不到节点）。上面的 spec 以**后端契约 + 现有实现**为准编写，功能与数据绑定部分与设计稿无关、可直接用；每份 spec 底部预留「设计稿对照」一节，等设计稿（截图或 Figma token）到位后补齐视觉与布局细节。
