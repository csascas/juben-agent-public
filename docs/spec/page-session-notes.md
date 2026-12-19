# 页面 spec · 玩家笔记

- **路由**：`/sessions/:sid/notes`。
- **实现**：`web/src/routes/session-notes.tsx`。
- **目的**：Markdown 笔记工作区：列表 + 搜索 / 编辑与预览 / 保存（乐观锁）。

## 数据来源

| 接口 | 时机 | 字段 |
| --- | --- | --- |
| `GET /sessions/{sid}/notes?query=` | 列表 & 搜索（`useNotes`，输入防抖 250ms） | `id`、`title`、`content`、`updated_at`、`revision` |
| `GET /sessions/{sid}/notes/{id}` | 选中笔记（详情） | 同上 |
| `POST /sessions/{sid}/notes` | 新建 | 请求 `{title, content}` |
| `PATCH /sessions/{sid}/notes/{id}` | 保存 | 请求 `{title, content, expected_revision}` |
| `DELETE /sessions/{sid}/notes/{id}` | 删除 | `{note_id, deleted}` |

## 结构与状态

- 页头：标题「玩家笔记」+ 主按钮「新建笔记」。
- 左栏（300px）：搜索框 + 笔记列表。每项：标题、正文摘要（单行）、`rev N · 相对时间`；未保存的当前项带小圆点。
- 右栏：编辑区。
  - 标题输入（H2 字号）+ 工具行（重新载入 / 删除 / 保存）。
  - 编辑 / 预览分段（Tabs），编辑为等宽字体的 `Textarea`，预览用 `Markdown`。
  - 状态条：`有未保存的改动` 或 `rev N` + 「Ctrl+S 保存」。
- 冲突提示条：出现 409 时红条，提示先「重新载入」。

### 状态
| 态 | 表现 |
| --- | --- |
| 列表 loading | 骨架 ×4 |
| 列表 error | 文案提示（不弹全局红条） |
| 列表空 | `还没有笔记` / `没有匹配的笔记`（区分） |
| 详情 loading | 骨架 |
| 未选择笔记 | 空态「选择或新建一份笔记」 |
| 未保存 | `dirty=true`，标题前圆点，保存按钮可用 |
| 保存中 | 按钮 loading，禁止重复提交 |
| 版本冲突 | 红条 + toast 警告，需「重新载入」 |

## 交互

- 新建：弹窗填标题 → `POST` → 选中新笔记。
- 编辑标题/正文 → `dirty=true`。
- 保存：`PATCH` 带 `expected_revision`；成功刷新 `revision` 并清 dirty。**不自动保存到后端**。
- 重新载入：重新 `GET` 详情，丢弃本地改动（`dirty` 或冲突时可用）。
- 删除：二次确认（显示标题）→ `DELETE`。
- 键盘：`Ctrl/Cmd+S` 保存；新建弹窗 `Enter` 提交。

## 错误与边界

- `note_revision_conflict`(409)：**关键路径**。进入冲突态，禁用直接覆盖，要求先重新载入（当前实现保证「先载入再改」）。
- `note_not_found`(404)：笔记被删，刷新列表。
- 网络失败：保留本地草稿，提示保存失败。
- 后端存的是 Markdown 纯文本，**不做富文本所见即所得**。

## 依赖组件

`common/markdown`、`common/states`、`common/page-header`、`ui/tabs`、`ui/dialog`、`ui/input`、`ui/textarea`、`ui/skeleton`、`ui/button`。

## 设计稿对照

> 后续可选改进：Markdown 工具栏、行号、大纲和关联资料面板。当前冲突处理采用「先重新载入」；如需并排比较，需要扩展冲突响应。
