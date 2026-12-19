# 前端 Spec（按设计稿）· juben-agent

> 基准：设计稿 PDF《Untitled》（9 页，1440×900 桌面优先，深色主题，樱花粉主色）。
> 本文描述**目标形态**（设计稿要什么），并逐页标注**与现状实现的差异**与**后端缺口**。
> 接口契约见 [`backend-api.md`](./backend-api.md)；逐页的接口绑定细节见 [`page-*.md`](./README.md)。

---

## 0. 图例与设计稿页面

| 设计页 | 名称 | 备注 |
| --- | --- | --- |
| P1 | 对局列表（首页） | 卡片网格 + 筛选 + 排序 + 搜索；含空/加载/错误三态 |
| P2 | 配置新对局 | 三步向导（选择剧本 → 分配角色 → 确认开局）+ 初始化模态 |
| P3 | 玩家与主持人（AI 主持人协作间） | 主持人对话页；含生成失败重试态 |
| P4 | 应用外壳（App Shell） | 72px 图标栏 + 顶栏 + 320px 右侧信息面板；含断线/429 横幅 |
| P5 | 玩家讨论区 | 玩家横排 + 群聊流 + @点名 |
| P6 | 已知线索 | 章节大纲 + 线索本 + 图片放大镜（Lightbox） |
| P7 | 设置抽屉（420 宽） | `[PAGE 2]` |
| P8 | 统计页（1048 宽） | `[PAGE 3]` API 调用与 AI 引擎统计 |
| P9 | 笔记页（1048 宽） | `[PAGE 1]` 三栏 Markdown 工作区 |

> **关于设计系统**：本仓库已内建 **shadcn/ui + Radix UI + Tailwind v4** 一套组件与 token（`web/src/components/ui/*`、`web/src/index.css`）。本文的「组件」一栏都按这套写。如果你说的「reach design system」是**另一套外部设计系统**，把它的 token 与组件清单给我，我按它整体替换（颜色/圆角/间距/组件 API 会一起改）。

---

## 1. 设计系统与视觉基准

- **主题**：默认深色沉浸；保留浅色樱花主题（设置里切换）。
- **主色**：樱花粉 `#E7A0AF`（沿用现有 primary）；hover/press 稍深；语义色：成功绿、警告琥珀、危险红、信息蓝。
- **背景分层**（深色）：页面底 `#0F1117` 级、卡片 `#171A23` 级、浮层/抽屉 `#1F2330` 级、分割线 `#2A2F3E` 级；**不要纯黑**。
- **字体**：中文无衬线（PingFang SC / Microsoft YaHei / Noto Sans SC）。层级：Display（空态标题/统计大数）> H1（页面标题）> H2（区块标题）> Body（正文/聊天）> Caption（时间戳/辅助）> Mono（章节号、ID、Token 数）。
- **圆角**：控件 8 / 卡片 12 / 浮层弹窗 16 / 小标签 999。
- **图标**：统一 1.5px 描边线性图标（`lucide-react`），**不用 emoji**。
- **栅格**：1440 三栏（左 72 + 中自适应 + 右 320）；1280 收起右栏；1024 单栏 + Drawer。
- **动效**：120 / 180 / 240ms，`ease-out`。

---

## 2. 全局外壳（App Shell）— 对应设计 P4

### 2.1 布局
- **左侧图标栏（72px，常驻）**：竖排图标，底部是设置齿轮。图标顺序：玩家与主持人、讨论区、已知线索、玩家笔记、存档管理、（间隔）设置。当前项高亮（左侧 3px 主色指示条 + 图标着色）。**这是全站唯一导航，任何页面都在，不随路由增减**。
- **顶栏（64px）**：
  - 左：对局标题《剧本名》+ 「第 N 章 / 共 M 章」+ 细进度条。
  - 右：玩家在线数徽标（如「6 玩家在线」）、设置/更多入口、主操作。
  - 无对局时：左侧显示产品名「剧本杀主持人助手」，右侧主按钮「新建对局」。
- **主内容区**：自适应；`max-width` 随页面（列表 1440 / 阅读类 1048 / 对话类不限但列宽封顶）。
- **右侧信息面板（320px，可收起）**：仅对局内页面出现（P4）；内容见 2.3。

### 2.2 全局横幅（顶栏之上，可叠多条）
| 横幅 | 触发 | 样式 |
| --- | --- | --- |
| 连接已断开，正在重连… | `GET /health` 失败 | 警告色 |
| 会话请求已达上限（Error 429），请稍后再试 | `session_limit_reached` | 危险色 |
| 尚未配置模型 API，去设置 | `api_configured=false` | 警告色 |
| 实时讨论广播连接中（SSE 开启…） | 讨论页流式中 | 警告色（页内） |

**状态**：正常时无横幅；点击可关闭的横幅有 ×；错误横幅常驻到恢复。

### 2.3 右侧信息面板（章节大纲与线索）
- 标题「章节大纲与线索」+ 收起按钮。
- 区块：**当前章节任务**（本章主线目标）、**人物暗线关系**、**本章活跃 NPC**（标签）、**重要线索看板**（`[核心]` / `[疑点]` 列表项）。其中人物关系由玩家在独立关系板中自行维护，不由后端推导。
- 数据：设计稿这些是结构化字段，**后端目前不返回**（见 §7）。

### 2.4 实施状态（**已完成**）
- 已改成 **72px 常驻图标栏**（`components/layout/icon-rail.tsx`）：品牌 + 对局列表 /（对局内）主持人·讨论区·线索·笔记·存档 / 设置·服务与统计·主题。分组固定，**不随路由增减**。
- 顶栏（`top-bar.tsx`）：《剧本》+ 第 N/M 章 + 细进度条 + 在场人数 + 服务状态徽标 + 开局入口 + 账号/退出。
- 右侧信息面板（`info-panel.tsx`，320px，可收起）：只展示后端**真实提供**的数据 —— 在场角色（`player_names`）、当前章节（`clues/{act}.title`）、本章线索图片（`clues/{act}.images`）。设计稿的「人物暗线关系」「本章活跃 NPC」「主线任务」后端没有结构化字段，**未实现**（见 §7）。
- 全局横幅（`system-banners.tsx`）：断线、未配置模型。
- 「设置」是图标栏按钮触发的**右侧抽屉**（`ui/sheet.tsx`），`/settings` 保留为深链回退页。

---

## 3. 路由表

| 路由 | 页面 | 设计页 |
| --- | --- | --- |
| `/sessions` | 对局列表 | P1 |
| `/sessions/new`（或弹窗） | 配置新对局 | P2 |
| `/sessions/:sid/host` | 玩家与主持人 | P3 |
| `/sessions/:sid/discuss` | 玩家讨论区 | P5 |
| `/sessions/:sid/clues[/:act]` | 已知线索 | P6 |
| `/sessions/:sid/notes` | 玩家笔记 | P9 |
| `/sessions/:sid/saves` | 存档管理 | （设计稿未单列，沿用现有） |
| 设置（抽屉） | 设置 | P7 |
| `/stats` | 统计 | P8 |
| `*` | 404 | — |

> 设置在设计稿里是**右侧滑出抽屉**（420 宽），不是独立页。建议做成全局抽屉（顶栏/外壳持有 open 状态），保留 `/settings` 深链作为「打开抽屉」。

---

## 4. 全局状态与横切逻辑

- **连接状态**：`GET /health` 15s 轮询（`useHealth`）；失败 → 顶栏状态徽标变红 + 断线横幅。
- **回合流式**：SSE 状态**必须是全局的、按会话分组**，切页不丢（用户报的 bug 1）。实现：模块级 store（`zustand`，见 §8），键为 `session_id`；流结束时用模块级 `queryClient` 失效整个会话树。
- **错误呈现**：接口错误码 → 人话文案（`queries.ts` 的 `API_ERROR_COPY`）；页面内用内联条/错误卡片，不用全局红条；每条错误都要有可执行按钮（重试/去设置/返回）。
- **防剧透**：未解锁章节不显示标题/摘要/字数/缩略图；解锁判断以后端 403 为准。
- **回合串行**：同一会话同时只有一个回合；UI 上第二个请求显示「等待上一个回合结束」。
- **双击/并发**：所有写操作按钮 loading 期间禁用。

---

## 5. 页面 Spec

### 5.1 对局列表（P1）

**布局**
- 顶栏：品牌「剧本杀主持人助手」；中部搜索框「搜索对局、剧本…」；右侧主按钮「＋ 新建对局」。
- 筛选行：分段控件「全部 / 进行中 / 已完成」；右侧「按最近活跃排序」下拉（可选：最近活跃 / 创建时间）。
- 卡片网格：宽屏 4 列，向下 3/2/1 列。
- 页脚：`© 2025 juben-agent 剧本杀主持人助手`；右侧「● AI 引擎连接正常」（绿点，来自 `/health`）。

**卡片结构**：《剧本名》（截断）+ 状态徽标（进行中 / 已完成）；「进度 12/24 章」+ 百分比 + 细进度条；一行角色简称标签（6 个圆点/字）；底部「2 分钟前活跃」+ 右侧「…」菜单（继续 / 重命名 / 删除）。

**状态**：加载=骨架卡；空=插画 +「还没有对局记录」+「立即开启首局」；错误=「加载失败，网络请求异常」+「重新加载」。

**交互**：点卡片 → 进入该局（`/sessions/:sid/host`）；「新建对局」→ P2 向导；「…」→ 删除（二次确认，危险色）。

**接口**：`GET /sessions`（列表）、`POST /sessions`（新建）、`DELETE /sessions/{sid}`、`GET /health`（页脚）。
- 「已完成」= `current_act >= max_act`（`max_act` 需从 `bootstrap` 取，或在列表接口补 `max_act`）。
- 进度百分比 = `(current_act+1)/(max_act+1)`。
- 剧本名：后端只回 `script_root`，**需补剧本显示名字段**（见 §7）。
- 搜索/筛选/排序：可纯前端（一次拉全量）。

**组件**：`Input`（搜索）、`Tabs/SegmentedControl`、`DropdownMenu`（排序/卡片菜单）、`Progress`、`Badge`、`Avatar`、`Card`、`Skeleton`、`EmptyState`、`ErrorState`、`Dialog`（删除确认）。

**与现状差异**：现状无搜索/筛选/排序/进度条/角色标签/页脚状态；卡片信息更少。需补齐。

---

### 5.2 配置新对局（P2）

**流程**：三步向导 —— 「1 选择剧本 → 2 分配角色 → 3 确认开局」。
- 步骤条在标题下方；右侧显示当前剧本信息「《猫岛谋杀循环》 24章 / 6角色」。
- 步骤 2 标题「请分配各个角色的扮演者（AI / 玩家）」。
- 角色卡：简称头像 + 角色名 · 身份 + 一行描述 + 底部「玩家本人扮演 / AI Agent 托管中」+ 齿轮（高级） + 右上 **Switch**（AI ↔ 玩家）。
- 底部 sticky：「上一步」/「确认开局」。
- **初始化模态**：居中卡片，旋转标记 +「正在初始化对局…」+「AI 正在构建本场故事线及线索库」+ 进度条（0→100%）+「取消初始化」。

**状态**：角色列表加载=骨架卡 ×6；剧本不存在=整屏错误态「找不到剧本目录」+ 返回；未选角色=「确认开局」禁用；初始化中=整屏禁止重复提交。

**交互**：切换某角色的 AI/玩家开关；确认开局 → `POST /start` → 显示初始化模态（用假进度或轮询 `agent_ready`）→ 完成进入 `/host`；`agent_ready=false` 时提示「AI 主持人未就绪」，给「仍进入 / 去设置」。

**接口**：`POST /sessions`（创建，`{script_root}`）、`GET /sessions/{sid}/bootstrap`（`players`、`max_act`）、`POST /sessions/{sid}/start`（`{human_pid}`）。

**⚠️ 关键缺口**：设计稿支持**多个真人**（多个角色可切到「玩家本人扮演」）。**后端目前只支持 1 个真人玩家**（`SessionStartRequest.human_pid` 单个）。落地前二选一：
- (A) 前端限制：只能把 1 个角色设为「玩家本人」，其余强制 AI（最小改动）；
- (B) 后端扩展为多真人（`human_pids: int[]`，Agent 只给 AI 角色创建）——改动大，需同步讨论/线索的「每个真人只看自己的剧本」。

**组件**：`Stepper`(新增)、`Card`、`Switch`、`Avatar`、`Dialog`、`Progress`、`Button`。

**与现状差异**：现状是**单页角色选择**（`/sessions/:sid/start`），无步骤条、无 AI/玩家开关、无初始化模态。需改造成向导。

---

### 5.3 玩家与主持人（P3）

**布局**
- 头部：「AI 主持人协作间」+ 副标题「当前剧本：《…》· 第 N 轮…」+ 右侧状态 chip「主持决策 AI 已就绪」（绿点；未就绪=黄/红）。
- 消息流：主持人靠左（`AI` 头像 + 名字「AI 主持人（DM）」），真人靠右（角色简称头像 + 「侦探（玩家本人）」）。主持人气泡内可含「发现重要线索：【…】已同步至线索册」行。
- **生成失败卡片**：主持人位置显示红色卡片「⚠ 生成失败，点击重试」+ 原因 + 「重新生成回答」。
- 输入区：`Textarea` 占位「输入你的行动或质问，如："拿出油画给阿里看"…」+ 主按钮「发送行动」。
- 底部提示：「🔒 语音实时输入、AI 剧本朗读器（即将开放）」。

**状态**：未开局=空态「请先选择角色」；空消息=引导「让主持人开场」；流式中=输入禁用、发送键变「停止生成」、光标闪烁、末尾吸底但用户上滑时不强制吸底；失败=错误卡片 + 重试；断线=顶部横幅 + 重连计数。

**接口**：`GET /sessions/{sid}`（`discuss_messages`、`player_names`、`human_player_id`、`current_act`、`started`、`agent_ready`）；`POST /sessions/{sid}/turns/host/stream`（SSE：`message`/`token`/`done`/`error`）。

**组件**：`MessageBubble`、`ChatComposer`（含停止生成）、`Alert`/`Card`（错误卡片）、`Badge`（就绪状态）、`Avatar`、`ScrollArea`。

**与现状差异**：现状文案是「玩家与主持人」，标题需改「AI 主持人协作间」；需补失败卡片（现状是内联条 + 重试）、底部「即将开放」提示、右侧信息面板；发送按钮文案「发送行动」。

---

### 5.4 玩家讨论区（P5）

**布局**
- 顶部警告横幅：「实时讨论广播连接中（SSE 实时同步通道开启，即将支持全语音连麦）」+ 右侧「即将开放连麦」。
- 玩家横排：每张卡 = 简称头像 + 名字 · 身份 + 「玩家(本人)/AI Agent」；当前发言人高亮描边（主色）。
- 消息流：系统窄条（如「— 第一轮搜证汇报讨论开启 —」）；AI 靠左、真人靠右；**@提及高亮**（`@医生`）。
- 输入区：`@` + 正文，占位「@船长 你昨晚去底舱带了防洪蜡吗？阿里的口供…」+ 主按钮「发表意见」。

**交互**：点玩家卡 = 让该玩家发言（`player_id`）；可「全体 AI 依次发言」（`ai_replies`）；@提及可选（前端把点名映射到 `player_id`）。

**接口**：`GET /sessions/{sid}`（`discuss_messages`、`ai_player_ids`、`player_names`）；`POST /sessions/{sid}/turns/discuss/stream`（SSE：`begin`/`token`/`message`/`done`/`error`）。

**组件**：`PlayerChip`、`Avatar`、`MessageBubble`、`ChatComposer`、`Badge`、`ScrollArea`。

**与现状差异**：现状玩家用的是 `Badge` 横排、无小卡/高亮/系统窄条/@提及；顶部横幅需新增。**多真人**同 §5.2 的缺口。

---

### 5.5 已知线索（P6）

**布局**
- 左栏（章节大纲）：标题「章节大纲列表 (24章)」+「目前进度：12/24 章 已解锁」；列表项 =「第 N 章 + 章节标题」；**当前章**高亮 + 「当前活跃」标签 + 一行「主线任务：…」；**未解锁**灰显 + 锁图标 + 「未解锁」，禁点、不显示真实标题。
- 右栏（线索本）：标题「第 N 章搜证已知线索（线索本）」；线索卡 = 等级标签（**核心物证 01** / **关键线索 02**）+ 标题 + 正文；含图片的卡片显示缩略图 + 「点击放大查看现场高清拟真（Lightbox 已激活）」。
- **放大镜（Lightbox）**：大图视图，标题「[大地图高清细节还原放大镜]」+「返回线索本」+ 图片 + 图注。

**状态**：未开局=引导选角色；未解锁=锁定占位（不泄漏标题）；加载=骨架；无图片=不渲染图片区；图片失败=占位 + 重试。

**接口**：`GET /sessions/{sid}/bootstrap`（`max_act`）、`GET /sessions/{sid}`（`current_act`）、`GET /sessions/{sid}/clues/{act}`（`title`、`content`(Markdown)、`images`）、图片 URL。

**⚠️ 结构化缺口**：设计稿的「章节标题清单」「主线任务」「线索卡等级（核心物证/关键线索）」**后端目前不返回**——`clues/{act}` 只回一个 Markdown `content` + 图片列表，且**章节标题要靠解析 Markdown 第一个标题**。要点：
- 章节列表标题：现状是「第 N 章」占位（只有已解锁且已加载的那一章才有真标题）。若要列表显示真实标题，需后端提供**章节目录接口**（如 `GET /sessions/{sid}/chapters` → `[{act, title, unlocked}]`）。
- 线索卡等级与「主线任务」：需约定 Markdown 里的格式，或后端补结构化字段。

**组件**：`ChapterListItem`、`Card`、`Badge`、`Dialog`（Lightbox）、`Skeleton`、`EmptyState`、`ScrollArea`、`Tooltip`。

**与现状差异**：现状灯箱只有切换/关闭，无「放大镜/返回线索本/图注」；章节列表无「当前活跃/主线任务」；线索卡无等级标签。

---

### 5.6 玩家笔记（P9）

**布局**
- 顶部冲突横幅：「检测到版本冲突：云端版本较新，本地有未同步的修改。」+「合并修改」「覆盖云端」（对应后端 409 `note_revision_conflict`）。
- 面包屑「主界面 › 玩家决策笔记」+ 右侧状态「● 所有笔记已安全保存…（已保存）」（对应保存状态）。
- 三栏：左（`新建笔记` 主按钮 + 搜索 + 笔记列表：标题/摘要/相对时间）；中（工具栏 `B I H1 列表 引用 代码` + 标题 + Markdown 编辑区）；右（**大纲目录**，层级列表）。
- 底部：保存状态（已保存 / 有未保存改动）+「重新载入」「保存」。

**状态**：列表空/搜索无结果（区分）；详情空；未保存（标题前圆点）；保存中；冲突（红条 + 对比/合并）；网络失败（保留草稿 + 重试）。

**交互**：`Ctrl/Cmd+S` 保存；工具栏插入 Markdown；大纲点击跳转；新建（弹窗填标题）；删除（二次确认）。**不自动保存到后端**。

**接口**：`GET/POST /sessions/{sid}/notes`、`GET/PATCH/DELETE /sessions/{sid}/notes/{id}`（`expected_revision` 乐观锁）。

**⚠️ 概念差异**：设计稿的「云端」= 后端本地存储（无真实云端）。「合并修改 / 覆盖云端」二选一落地：
- 简化版（推荐）：冲突时只给「重新载入」与「用我的覆盖（带最新 revision 重试）」；
- 完整版：后端提供「服务器版本」原文，前端做 diff/合并（需新增接口或返回 latest note）。

**组件**：`NoteListItem`、`Textarea`、`Tabs`（编辑/预览）、`DropdownMenu`/`ToggleGroup`（工具栏）、`Dialog`、`Input`、`Collapsible`（大纲）。

**与现状差异**：现状两栏、无工具栏/行号/大纲、冲突是「先重新载入」的简化版。需补右栏大纲与工具栏。

---

### 5.7 设置抽屉（P7，420 宽）

**布局**（右侧滑出 Drawer）
- 标题「模型配置与系统设置」+ 关闭。
- **API 基础接口配置**：接口端点（Base URL）、服务密钥（API Key，密码框 + 眼睛切换显示/隐藏）、当前模型（`juben-host-pro-v2` 样式）+「刷新模型列表」。
- **推理模型参数**（可折叠分组）：深度思考推理（Reasoning）**Switch**；推理强度（Reasoning Effort）**Slider** 0–100（显示 `85 / 100`）；随机温度（Temperature）Slider（`0.75`）；核采样（Top P）Slider（`0.90`）；单次最大输出限制（Max Tokens）数字输入（`4096`）。
- **核心主持人系统 Prompt**：多行编辑器。
- 底部 sticky：「保存配置」主按钮。

**状态**：未配置=引导；已配置=绿徽标 + 模型名；保存中/成功/失败；字段校验失败=内联红字。

**交互**：刷新模型列表 → `POST /config/models`；保存 → `POST /config`（**API Key 为空则保持原 Key**，前端不回显真实 Key）。

**接口**：`GET /config`、`GET /config/status`、`POST /config`、`POST /config/models`、`GET /health`。

**⚠️ 映射**：设计稿「推理强度 85/100」是 0–100 滑杆，后端是枚举 `low/medium/high/xhigh/max`——需在前后端之间做映射（如 0–20 low / 20–40 medium / 40–60 high / 60–80 xhigh / 80–100 max），或后端改成数值。

**组件**：`Sheet/Drawer`（Radix Dialog 派生）、`Input`、`PasswordInput`（新增，带显示切换）、`Switch`、`Slider`、`Collapsible`、`Textarea`、`Badge`。

**与现状差异**：现状是独立页面、用原生 `<select>` 和数字输入；需改 Drawer + Switch/Slider + 系统 Prompt 编辑器 + Key 显示切换。

---

### 5.8 统计页（P8，1048 宽）

**布局**
- 标题「API 调用及 AI 引擎统计」+ 副标题「监控当前对局的 AI Token 消耗、API 耗时及请求负载」+「刷新统计」。
- 指标卡 ×4：总 Token 消耗（大数 + 环比）、总 API 请求数、平均响应时间、缓存命中率。
- 折线图「每小时 Token 使用趋势 (24h)」。
- 表格「最新调用日志明细」：时间 / 调用接口端点 / 消耗 Token 数 / 响应耗时 / 状态（成功 / 超时 / 失败(429)）。
- 底部分页：「显示第 1-5 条，共计 1,420 条记录」+ 上一页 / 1 2 3 / 下一页。

**状态**：无数据=整页空态；加载=指标卡骨架 + 图表占位；数据过多=分页（最多 N 条）。

**⚠️ 关键缺口**：后端**没有任何用量查询接口**。`api_requests.log` 只在磁盘上、含完整剧本（敏感，不能直接暴露）。要落地本页，需新增**只读聚合接口**：
- `GET /api/v1/usage/summary` → `{total_tokens, requests, avg_latency_ms, cache_hit_rate, delta…}`
- `GET /api/v1/usage/timeseries?window=24h` → 每小时的 token 点数
- `GET /api/v1/usage/records?page=&size=&filter=` → 明细（时间/端点/类型/模型/tokens/耗时/状态）

**组件**：`Card`（指标卡）、图表库（见 §6）、`Table`、`Pagination`、`Badge`（状态色）、`Select`（筛选）。

**与现状差异**：现状 `/stats` 是**接口清单 + 基础健康指标**，不是 Token Dashboard。需按新接口重做（或先保留现有页，待后端接口就绪再替换）。

---

### 5.9 外壳与 404

见 §2。404 沿用现有空态 + 「回到对局列表」。

### 5.10 实现取舍（本轮重写）

- **不新增 npm 依赖**：Switch / Slider / Progress / Avatar / Menu / Sheet / Segmented / Table / Collapsible / Banner / LineChart 全部手写在 `components/ui/` 与 `components/common/` 上，基于已有的 Radix Dialog/Tabs/Tooltip + Tailwind token。这样构建不需要重装 `node_modules`。
- **1 真人限制**：设计稿每个角色都能切成「玩家本人」，后端只支持 1 个真人（`POST /start {human_pid}`），所以开关做成互斥单选 —— 把一个角色切成玩家，其余自动回 AI。
- **初始化进度是视觉反馈**：后端没有初始化进度接口，弹窗里的百分比是等待 `POST /start` 期间的模拟动画，完成即置 100%。
- **对局列表的章节进度**：列表接口不回 `max_act`，前端用 `useSessionBootstraps` 逐个补拉 bootstrap（≤32 局，react-query 缓存复用）；「已完成」= `current_act >= max_act`。
- **统计页不造假数据**：Token 趋势卡明确标注「待后端接口」，只展示真实可得的指标（服务状态 / 会话数 / 接口数 / 模型配置）+ 接口清单表。
- **线索本**：章节列表只有当前章的标题（后端 `clues/{act}` 单章返回），其余显示「第 N 章」；未解锁章显示锁并禁点。图片灯箱带「返回线索本」与「[大地图高清细节还原放大镜]」标题。
- **笔记三栏**：右栏「大纲目录」由前端解析正文 `#` 标题生成。

---

## 6. 组件库（需新增 / 复用）

**复用现有**（`web/src/components/ui/*`）：`button`、`input`、`textarea`、`label`、`card`、`badge`、`dialog`、`separator`、`skeleton`、`tabs`、`tooltip`。

**需新增**（都用 Radix 原语 + Tailwind token，保持 shadcn 风格）：
| 组件 | 用于 | Radix 原语 |
| --- | --- | --- |
| `Switch` | 角色 AI/玩家、深度思考 | `@radix-ui/react-switch` |
| `Slider` | 温度/强度/Top P | `@radix-ui/react-slider` |
| `DropdownMenu` | 排序、卡片「…」、更多 | `@radix-ui/react-dropdown-menu` |
| `Sheet`（Drawer） | 设置抽屉、导航抽屉 | `@radix-ui/react-dialog` |
| `Progress` | 进度条、初始化 | `@radix-ui/react-progress` |
| `Avatar` | 角色/玩家头像 | `@radix-ui/react-avatar` |
| `Table` | 统计明细 | 无（纯样式） |
| `Select` | 排序/筛选 | `@radix-ui/react-select` |
| `ToggleGroup` | 笔记工具栏 | `@radix-ui/react-toggle-group` |
| `Collapsible` | 设置分组、大纲 | `@radix-ui/react-collapsible` |
| `ScrollArea` | 消息/列表 | `@radix-ui/react-scroll-area` |
| `Alert` | 全局横幅 | 无（纯样式） |
| `Stepper` | 开局向导 | 无（纯样式） |
| `Pagination` | 统计分页 | 无（纯样式） |

**业务组件**：`MessageBubble`（role: host/human/ai/system × 状态）、`ChatComposer`（idle/streaming）、`ChapterListItem`（unlocked/current/locked）、`NoteListItem`、`PlayerChip`、`MetricCard`、`StatusBadge`、`Lightbox`。

**图表**：统计页折线图。项目已装 `recharts`（`react` 生态）可用；若走 Radix 风格自绘也可（SVG）。建议 `recharts`。

---

## 7. 后端缺口（要落地设计稿，需要补的接口/字段）

| # | 设计需求 | 现状 | 建议 |
| --- | --- | --- | --- |
| 1 | 剧本显示名《猫岛谋杀循环》 | 只有 `script_root` | `SessionSummary`/`bootstrap` 补 `script_name` |
| 2 | 已完成状态、进度百分比 | 只有 `started`/`current_act`；`max_act` 在 bootstrap | 列表接口补 `max_act`；前端算百分比 |
| 3 | 章节大纲（每章标题 + 解锁） | 只有单章 `clues/{act}`，标题靠解析 Markdown | 新增 `GET /sessions/{sid}/chapters` |
| 4 | 线索卡等级、主线任务、暗线关系、活跃 NPC、线索看板 | 无 | 新增结构化字段或约定 Markdown 格式 |
| 5 | 统计页全部数据 | `/usage/summary`、`/usage/timeseries`、`/usage/records` 已实现 | 已接入 `web/src/routes/stats.tsx` |
| 6 | 多真人玩家 | 只支持 1 个真人 | 若要，扩展 `start` 为多 `human_pids`（改动大） |
| 7 | 笔记「云端」对比/合并 | 本地存储 + 409 乐观锁 | 冲突时返回服务器版本 for diff，或维持简化版 |
| 8 | 语音输入/朗读/连麦 | 无 | 全部标「即将开放」，不实现 |
| 9 | 搜索对局/剧本 | 无 | 前端过滤即可（数据量小） |

---

## 8. 已做的先行修复（对应你报的 bug 1/2）

> 这两项**不依赖整版重构**，已先落地；正式的 72px 图标栏改造在 §2 里另算。

1. **流式输出切页就丢（bug 1）** —— 回合流状态原先放在组件 `useState` 里，切页卸载即丢，返回时「回到开局」。
   修复：抽成模块级 `zustand` store（`web/src/lib/turn-store.ts`），按 `session_id` 分组；切页流继续跑，切回来直接续上；流结束用模块级 `queryClient`（`web/src/lib/query-client.ts`）失效会话树。`use-turn-stream.ts` 变成薄封装。
   配套后端修复：只读接口（快照/角色/线索/笔记/存档）**不再抢会话锁**（`deepseek_app/api/routes.py` 的 `_run_reads`），否则生成中一切页就被长回合堵住（「卡没」）。

2. **左侧栏忽隐忽现（bug 2）** —— 侧栏「本局」分组只在 URL 带 `sid` 时渲染，切到设置就消失。
   修复：用 `localStorage` 记住「当前对局」（`web/src/lib/current-session.ts`），无 `sid` 的页面也按当前对局渲染；删除对局时清掉记忆。正式重构时改为常驻 72px 图标栏。

3. **对局不落盘（bug 3）** —— 上一轮已修（`api_sessions/` 会话清单 + 启动恢复），并已用**真实进程 `kill -9` 重启**验证：重启后会话、笔记、存档都在。

---

## 9. 认证接入（已实现）

后端加了整套登录（**Cookie 会话，非 JWT**），前端对应改动如下。

- **认证模型**：`juben_session` HttpOnly Cookie + 服务端内存会话。前端**不接触任何令牌**，同源请求自动带 Cookie（`credentials: "same-origin"`）。
- **登录页**：后端静态页 `GET /login`（`deepseek_app/api/auth_login.html`），已按本文设计 token 重做 —— 深色/浅色双主题（复用 `juben-theme` 键）、樱花粉主色、品牌标记、密码显示切换、内联错误。表单原生 POST 即可用；有 JS 时改走 JSON 接口，能内联区分 401 `invalid_credentials` 与 429 `login_rate_limited`（含 `retry_after` 秒数）。
- **退出**：顶栏用户区「退出登录」→ `POST /api/v1/auth/logout`（**必须带 JSON body**，否则后端走表单分支返回 303 而非 204）→ 跳 `/login`。另有静态确认页 `GET /logout`。
- **会话失效**：任何接口返回 401 `authentication_required` 时，`api.ts` 触发全局处理器，整页跳 `/login?next=<当前路径>`（登录页不是 SPA 路由，只能整页导航）。
- **用户信息**：`GET /api/v1/auth/me` → `{username, role, expires_at}`；`AuthProvider` 启动时校验，顶栏显示用户名与角色徽标。
- **权限**：非 admin 隐藏「设置」入口，直接访问 `/settings` 显示「需要管理员权限」占位（`/config*` 后端强制 admin，403 `admin_required`）。
- **数据隔离**：对局按 `owner_id` 隔离，由后端过滤，前端无感。

涉及文件：`web/src/lib/auth.tsx`（新增）、`lib/api.ts`（auth 方法 + 401 处理器 + `credentials`）、`lib/api-types.ts`、`lib/queries.ts`（认证错误文案）、`components/layout/top-bar.tsx`、`components/layout/sidebar-nav.tsx`、`routes/settings.tsx`、`main.tsx`。

> 注意：**整个前端都挂在登录后面**（未登录访问 `/` 或 `/assets/*` 会被 303 到 `/login`），所以登录页只能是后端静态页；把 React 登录页做进 SPA 需要先把静态资源改成公开并改测试。

## 10. 未决问题（需要你拍板）

1. **「reach design system」** 具体指哪一套？是本仓库已有的 shadcn/ui + Radix，还是外部设计系统？若是外部，请给 token/组件清单。
2. **多真人玩家** 要支持吗（§5.2 / §7-6）？还是先限制 1 真人 + 其余 AI？
3. **统计页** 后端 `/usage/*` 和前端 `web/src/routes/stats.tsx` 已接入。
4. 设置做成**抽屉**还是保留独立页？笔记/统计用 1048 宽，列表/线索用 1440 宽，是否统一？
