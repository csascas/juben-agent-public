# 页面 spec · 开局 / 选择角色

- **路由**：`/sessions/:sid/start`。
- **实现**：`web/src/routes/session-start.tsx`。
- **目的**：展示剧本角色清单，让真人玩家选定一个角色并开局。

## 数据来源

| 接口 | 时机 | 字段 |
| --- | --- | --- |
| `GET /sessions/{sid}/bootstrap` | 进入页面（`useBootstrap`） | `players[{pid,name}]`、`max_act`、`human_player_id`、`started`、`script_root` |
| `GET /sessions/{sid}` | 进入页面（`useSession`） | `agent_ready`、`current_act` |
| `GET /config/status` | 进入页面（`useConfigStatus`） | 未开局时用于判断 `configured` |
| `POST /sessions/{sid}/start` | 确认开局 | 请求 `{human_pid}`；响应 `{agent_ready}` |

> `bootstrap` **开局前也可用**，这是本页能在开局前渲染角色卡的原因。

## 结构与状态

- 页头：面包屑「对局」、标题「选择你要扮演的角色」、副标题 `剧本 X · 共 N 章 · M 个可选角色`；已开局时右侧给「查看已知线索」。
- 角色卡网格：`sm` 2 列、`xl` 3 列。每卡：圆形头像占位（首字）、角色名、`pid`；选中态高亮描边 + 对勾；当前角色加「当前」徽标。
- 底部卡片：防剧透说明 + 主按钮（见下）。
- 未就绪提示：未开局时以 `config.status.configured === false` 判断模型配置；已开局后以 `session.agent_ready === false` 判断 Agent 初始化结果。

### 状态
| 态 | 表现 |
| --- | --- |
| loading | 骨架（`LoadingRows rows=2`） |
| error | `ErrorState` + 重试 |
| empty | 「剧本里没有可选角色」（角色未解析出来） |
| 已开局 | 顶部信息条说明当前角色；主按钮变「已开局 / 重置并切换角色」 |

**主按钮文案逻辑**：未开局→「开始对局」；已开局且选的是当前角色→「已开局」（禁用）；已开局且选别的角色→「重置并切换角色」（触发二次确认）。

## 交互

- 选角色卡 → 选中态（键盘 Tab/Enter 可用）。
- 未开局点「开始对局」→ 直接 `POST start` → 成功 toast → 跳 `/sessions/{sid}/host`。
- 已开局改选其他角色 → **二次确认弹窗**（提示会清空当前进度与讨论记录）→ `POST start` 重置。
- 开局成功 toast 区分 `agent_ready`：就绪 / 未就绪（引导去设置）。

## 错误与边界

- `invalid_human_player`(400)：角色不在剧本里，toast 内联提示。
- `script_not_loaded`(409)：剧本没加载，提示重建对局。
- 未开局且模型配置不可用：允许继续选择角色，但明确告知对话功能不可用；配好 Key 保存后**自动就绪，无需重新开局**。
- 已开局但 `agent_ready=false`：允许保留进度，设置保存后由运行时原地重建 Agent。

## 依赖组件

`common/states`、`common/page-header`、`ui/card`、`ui/button`、`ui/badge`、`ui/dialog`。

## 设计稿对照

> 后续可选改进：`bootstrap` 目前不返回剧本简介、类型和预计时长，如果要展示这些信息，需要扩展后端字段或增加剧本元数据约定。
