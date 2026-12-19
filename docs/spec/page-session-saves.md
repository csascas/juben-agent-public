# 页面 spec · 存档管理

- **路由**：`/sessions/:sid/saves`。
- **实现**：`web/src/routes/session-saves.tsx`。
- **目的**：保存 / 载入 / 删除对局存档（可回滚到某一章）。**这是本次修复后重启仍可用的功能。**

## 数据来源

| 接口 | 时机 | 字段 |
| --- | --- | --- |
| `GET /sessions/{sid}` | 进入页面（`useSession`） | `started`、`current_act`（决定能否存档） |
| `GET /sessions/{sid}/saves` | 进入页面（`useSaves`） | `saves[{save_id, name, saved_at, script_root, current_act}]` |
| `POST /sessions/{sid}/saves` | 「保存对局」 | 请求 `{name?}`；响应最新存档列表 |
| `POST /sessions/{sid}/saves/{save_id}/load` | 「载入」确认 | 返回恢复后的会话状态 |
| `DELETE /sessions/{sid}/saves/{save_id}` | 「删除」确认 | `{deleted}` |

> **持久化保证**：存档文件在 `api_saves/{session_id}.bin`，会话清单在 `api_sessions/{session_id}.json`。服务重启后两者都还在，`GET .../saves` 与 `POST .../load` 均可继续访问（修复前会因会话丢失而 404）。

## 结构与状态

- 页头：标题「存档管理」、说明；右侧主按钮「保存对局」（未开局禁用）。
- 操作反馈条：`已保存当前进度 / 已载入「X」/ 存档已删除`。
- 未开局提示条：引导先选角色。
- 存档卡片列表（单列）：章节徽标「第 N 章」、存档名、绝对/相对时间、`save_id`；右侧「载入 / 删除」。

### 状态
| 态 | 表现 |
| --- | --- |
| loading | 骨架 ×3 |
| error | `ErrorState` + 重试 |
| empty | 「还没有存档」+ 说明 |
| 未开局 | 主按钮禁用 + 提示条 |

## 交互

- 保存：弹窗填存档名（留空自动命名）→ `POST` → 刷新列表 + 反馈。
- 载入：二次确认（提示当前未保存进度会被覆盖）→ `POST load` → 全站失效重取（章节、讨论、线索、笔记都回到存档点）。
- 删除：二次确认（显示存档名）→ `DELETE`。
- 存档列表自动刷新时的后台 spinner。

## 错误与边界

- `session_not_started`(409)：未开局存档被拒 → 提示。
- `save_not_found`(404)：存档不存在 → 刷新列表。
- 载入是**破坏性操作**：必须二次确认，且确认文案写明「当前未保存的进度会丢失」。
- 存档与「会话清单」是两套：会话删除会删清单，但 `api_saves/{sid}.bin` 不随会话删除清理（已知限制）。

## 依赖组件

`common/states`、`common/page-header`、`ui/card`、`ui/dialog`、`ui/input`、`ui/badge`、`ui/button`。

## 设计稿对照

> 存档功能现已完整可用；时间线视图和章节进度环可作为后续展示优化。重命名存档需要新增存储操作和 HTTP 接口。
