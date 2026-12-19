# 页面 spec · 应用外壳（App Shell）

- **路由**：全站包裹（`<Route element={<AppShell/>}>`），`App.tsx`。
- **实现**：`web/src/components/layout/app-shell.tsx` + `sidebar-nav.tsx` + `top-bar.tsx`。
- **目的**：提供左侧导航、顶栏服务状态与全局入口，承载所有页面（`<Outlet/>`）。

## 数据来源

| 接口 | 时机 | 字段 |
| --- | --- | --- |
| `GET /health` | 顶栏常驻，15s 轮询（`useHealth`） | `status`、`sessions`、`api_configured` |
| `GET /sessions/{sid}` | 进入某个对局后（`useSession`，仅当 URL 带 `sid`） | `current_act`、`started`、`agent_ready` |

## 结构与状态

- **左侧导航（宽 248px，`lg` 以上常驻；窄屏收成抽屉）**
  - 品牌区：书名线形图标 + 「剧本杀主持人助手 / DeepSeek · 本地运行」。
  - 分组「对局」：全部对局；带 `sid` 时额外显示「开局 / 选择角色」和一张「当前对局」卡（会话 ID + 第几章 + 进行中/未开局）。
  - 分组「本局」（仅带 `sid` 时）：玩家与主持人、玩家讨论区、已知线索、玩家笔记、存档管理。
  - 分组「系统」：设置、服务与统计。
  - 当前项高亮（浅底 + 内描边）。
- **顶栏（高 56px）**
  - 窄屏汉堡按钮（打开导航抽屉）。
  - 服务状态胶囊：`已连接`（绿）/ `未配置 API`（黄）/ `未连接`（红），点开 Tooltip 显示会话数或原因；未连接时旁边加断线图标。
  - 右侧：设置入口、主按钮「开局 / 选择角色」（无 `sid` 时文案为「开始对局」，跳 `/sessions`）、主题切换。

### 状态
- `GET /health` pending：状态胶囊显示骨架条。
- `GET /health` error：胶囊显示「未连接」+ 断线图标（红色）。
- 无 `sid`（如 `/sessions`、`/settings`）：隐藏「本局」分组。

## 交互

- 点导航项 → 路由跳转；窄屏点后自动关抽屉。
- 点状态胶囊 → Tooltip 说明（就绪 / 未配置 / 连不上）。
- 主题切换 → 立即切换深/浅色并存本地。

## 错误与边界

- 后端没起时，**只有顶栏状态与各页自身的数据请求**体现为失败；外壳本身不阻塞渲染。
- 导航里的「本局」项在没有 `sid` 时不渲染，不做禁用占位。

## 依赖组件

`components/layout/*`、`ui/tooltip`、`ui/dialog`（抽屉复用它）、`common/status-dot`、`common/theme-toggle`。

## 设计稿对照

> 当前实现是「248px 带文字侧栏」。若要改成图标 rail 与悬浮展开，需要统一导航交互和移动端表现。
