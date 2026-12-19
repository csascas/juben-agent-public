# 页面 spec · 已知线索

- **路由**：`/sessions/:sid/clues` 与 `/sessions/:sid/clues/:act`。
- **实现**：`web/src/routes/session-clues.tsx`。
- **目的**：左侧章节导航，右侧渲染该章 Markdown 正文与图片；图片可放大。

## 数据来源

| 接口 | 时机 | 字段 |
| --- | --- | --- |
| `GET /sessions/{sid}/bootstrap` | 进入页面（`useBootstrap`） | `max_act` |
| `GET /sessions/{sid}` | 进入页面（`useSession`） | `current_act`（判断解锁） |
| `GET /sessions/{sid}/clues/{act}` | 选中已解锁章节（`useClueChapter`，未解锁则不请求） | `act`、`title`、`content`(Markdown)、`images[{name,url}]` |
| `GET /sessions/{sid}/clues/{act}/images/{name}` | 渲染图片 / 灯箱（`api.clueImageUrl`） | 图片二进制 |

## 结构与状态

- 页头：面包屑、标题「已知线索」和说明。
- 左侧章节列表（220px，可滚动）：每章序号 + 「第 N 章」；已解锁可点、当前项高亮；未解锁显示锁图标 + 「未解锁」，禁用。
- 右侧内容区：
  - 章节头：`ACT NN` 徽标 + 标题。
  - 正文：Markdown（标题分级、引用块、原始 HTML 表格、行列合并、数学公式、表格横向滚动）。正文中的
    `<div style="page-break-after: always;"></div>` 作为分页标记，不显示原始标签。
  - 多页正文：一次显示一页，提供上一页 / 下一页和页码；切换章节或正文时回到第一页。
  - 图片区：网格缩略图，点击开灯箱；其余图片只在正文最后一页显示。
- 灯箱：全屏遮罩、图片居中、左右切换、`←/→` 键切换、`Esc` 关闭、计数 `当前/总数`；
  滚轮以鼠标位置为中心缩放，放大后按住左键拖动，支持重置和双击复位。

### 状态
| 态 | 表现 |
| --- | --- |
| 未开局 | 空态「对局还没开始」+ 去选择角色 |
| 未解锁章节 | 右侧锁定占位「第 N 章尚未解锁」，**不显示标题/正文/缩略图** |
| loading | 正文骨架屏 |
| 章节无正文 | 空态「这一章还没有正文」 |
| 章节无图片 | **不渲染图片区**（不留空容器） |
| error | `ErrorState` + 重试；`chapter_locked`(403) 与 `chapter_not_found`(404) 有专门占位 |

### 路由行为
进入 `/clues`（无 `act`）时，自动 `replace` 到 `/clues/{current_act}`。

## 交互

- 点左侧章节列表 → 跳 `/clues/{act}`，重置灯箱索引。
- 点上一页 / 下一页 → 切换当前章节内的正文页，并回到正文顶部。
- 点缩略图 → 打开灯箱；`←/→` 切换同章图片；切换图片后缩放和位置复位。
- 灯箱内滚轮缩放（`1x` 到 `6x`）；放大后按住左键拖动查看，边界不会拖出可视区域。
- 双击在 `1x` 与 `2x` 间切换，放大时可通过重置图标恢复到 `1x`。
- 未解锁章节无任何可点击路径（防剧透）。

## 错误与边界

- `chapter_locked`(403)：后端兜底；前端正常情况下根本不会请求未解锁章节。
- `chapter_not_found`(404)：章节越界 → 占位 + 回第一章。
- `session_not_started`(409)：空态引导开局。
- `image_not_found`(404)：图片占位 + 重试。

## 依赖组件

`common/paginated-clue-markdown`、`common/markdown`、`common/zoomable-image`、`common/states`、`common/page-header`、`ui/dialog`（灯箱）、`ui/badge`、`ui/button`、`ui/skeleton`。

## 设计稿对照

> 后续可选改进：为灯箱增加旋转、下载和复制链接；图片下载可直接使用现有图片 URL。
