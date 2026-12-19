# 页面 spec · 对局列表（首页）

- **路由**：`/sessions`（`index` 重定向到这里）。
- **实现**：`web/src/routes/sessions-list.tsx`。
- **目的**：展示全部对局，新建 / 继续 / 删除。

## 数据来源

| 接口 | 时机 | 字段 |
| --- | --- | --- |
| `GET /sessions` | 进入页面（`useSessions`） | `session_id`、`script_root`、`current_act`、`started`、`agent_ready`、`last_seen_at` |
| `POST /sessions` | 点「新建对局」确认 | 请求 `{script_root}`；响应会话摘要 |
| `DELETE /sessions/{sid}` | 二次确认后 | `{session_id, deleted}` |

> **重启后仍在**：因为会话已落盘（`api_sessions/`），关掉服务再开，`GET /sessions` 仍会返回历史对局；这正是本次修复的点。

## 结构与状态

- 页头：标题「对局」+ 说明；右侧「刷新」「新建对局」。
- 卡片网格：`md` 2 列、`xl` 3 列。
  - 每卡：状态徽标（进行中 / 未开局）、`script_root` + 第 N 章、`StatusDot`、会话 ID（可复制，mono）、最近活动（相对时间）。
  - 卡片操作：主按钮「继续对局 / 选择角色开局」（跳 `/sessions/{sid}/start`）；进行中的会话额外有「讨论区」；删除图标按钮。
- 底部提示：最多 32 个会话，超出 429。

### 状态
| 态 | 表现 |
| --- | --- |
| loading | 骨架卡 ×3（`lg` 下两列） |
| empty | 空态「还没有对局」+ 主按钮「新建对局」 |
| error | `ErrorState`（区分「连不上后端」与具体错误码）+ 重试 |

## 交互

- **新建对局**：弹窗填「剧本目录名」（默认 `juben`）→ 创建成功后 toast + 跳 `/sessions/{sid}/start`。目录不存在 → 404 `script_not_found`，路径非法 → 400 `invalid_script_root`，均以 toast 提示。
- **删除**：二次确认弹窗（显示会话 ID，说明进度与笔记一并消失）→ 危险色确认 → `DELETE`。
- **刷新**：手动 refetch。

## 错误与边界

- `session_limit_reached`(429)：toast 提示「会话数已达上限」，引导删除旧对局。
- `session_not_found`(404)：列表项已失效，刷新即可。
- 网络断：`ErrorState` 显示「连接不上后端」，给重试按钮（`offline=true`）。

## 依赖组件

`common/states`（EmptyState/ErrorState/LoadingRows）、`common/page-header`、`common/status-dot`、`ui/card`、`ui/dialog`、`ui/badge`、`ui/button`、`ui/input`。

## 设计稿对照

> 后续可选改进：筛选、排序与搜索可纯前端完成（`GET /sessions` 一次返回全量），搜索范围按会话 ID 或剧本目录。
