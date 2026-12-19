# DeepSeek 剧本杀多 Agent 系统后续优化方案（待审计版）

> **文档状态**：
> - **Round 1（安全漏洞与严重 Bug 修复）**：已完成并全部通过回归测试（135/135）。
> - **Round 2（议题 1 + 议题 2）**：已完成落地并通过全部回归测试（142/142 后端测试 + 前端 `typecheck` / `build` 通过）。
> - **Round 3（议题 3 + 议题 4）**：已完成落地并通过全部回归测试（148/148 后端测试 + 前端 `typecheck` / `build` 通过）。
> - **Round 4（议题 4.2 人工应急放行阀 + 议题 5 + 议题 6）**：已完成落地并通过全部回归测试（156/156 后端测试 + 前端 `typecheck` / `build` 通过）。
>
> **本文档目的**：记录六大优化域的审定结论、架构设计与落地规格。

---

## 0. 当前基线（Round 1 已完成项，不再重复排期）

本轮已落地并完成回归验证的修复基线（详见 [tests/test_audit_fixes.py](../tests/test_audit_fixes.py)）：

- **安全基线**：移除 `pickle` 反序列化改用原子 JSON 存档（`SAVE_VERSION = 3`）；消除 `app.py` 顶层无鉴权实例与 `_require_admin` Fail-Open；封堵 `/api/v1/config/models` 跨源 Key 泄露与元数据 SSRF；认证支持 `scrypt$`/`pbkdf2_sha256$` 哈希、动态 `Secure` Cookie、可信反代 IP 限流隔离与内存上限；`api_requests.log` 增加 20MB 轮转；SSE 与 AI 报错对外脱敏。
- **核心引擎与压缩基线**：修复前 3 章压缩反而膨胀、自动压缩超限不回滚、二次压缩撤销丢章及无用 `previous_full_context` 膨胀；修复主持人工具循环新章节倒插击穿 KV Cache 与单回合连跳 6 章问题；`notes(delete)` 强制先 `view` 校验 `revision`；开启 `stream_options={"include_usage": True}` 回填 `_last_prompt_tokens` 并捕获 AI 玩家 `reasoning_content`；打通单人流式 `cancel_event` 取消穿透。
- **联机与前端基线**：拆分 `RoomRecord.turn_lock` 与 `record.lock`，消除 LLM 推理期间阻塞同房读写和全站 `list_rooms`；联机房间禁用 Host 孤儿 `notes` 工具并在读档时校验 `script_root`；AI 失败改写 `role="system"` 不再污染上下文；删除单人会话同步清理 `.bin` 存档；解除前端「全体 AI」前 3 人硬编码截断。

---

## 1. 优化总览与依赖关系

```mermaid
flowchart TD
    P1["Phase 1: 上下文事件化与三层记忆架构"]
    P2["Phase 2: 分层模型路由与供应商兼容适配"]
    P3["Phase 3: 工具生态扩展 (主持人 + AI 玩家 + 关系板/白板)"]
    P4["Phase 4: 子 Agent 智能调度、并发预演与主持人控场升级"]
    P5["Phase 5: 多模态线索理解、SQLite 存储与可观测性闭环"]

    P1 --> P3
    P2 --> P1
    P2 --> P4
    P3 --> P4
    P1 --> P5
```

| 优化域 | 核心收益 | 涉及主要模块 | 当前审定状态 |
| --- | --- | --- | --- |
| **议题 1：上下文存储与分层压缩** | 事件化时间线 + 三层记忆 + 方案 A 批聚合 + Usage 校准 + 多模态方案 B（自动降级）+ SQLite WAL | `game_state.py`, `history.py`, `context_compression.py`, `game_service.py`, `agents.py`, `sqlite_store.py` | **已完成并验证** |
| **议题 2：工具调用体系升级** | 跨回合 `tool_audit`、主持人全工具矩阵（`advance_script` 不限单轮次数、`read_chapter`/`search_script` 不限章节进度）、联机公共白板笔记、关系板草案、AI 玩家轻量工具循环 | `agents.py`, `notes.py`, `relation_board.py`, `room_service.py`, `routes.py`, `room_routes.py` | **已完成并验证** |
| **议题 3：子 Agent 协作与调度** | 动态发言调度器（规则高优 + 单次无剧透路由选人）、剧本杀玩家性格标签库（开局手选/自动分配后冻结） | `turn_director.py`, `prompt_engine.py`, `game_state.py`, `game_service.py`, `room_service.py`, `routes.py`, `room_routes.py`, `web/` | **已完成并验证** |
| **议题 4：主持人 DM 能力增强** | 三层解耦 System Prompt 组合引擎、分级扶车状态机（L0→L3）、`verified_points` 软自检 + 隐蔽人工应急推进阀 | `prompt_engine.py`, `agents.py`, `game_state.py`, `game_service.py`, `room_service.py`, `routes.py`, `room_routes.py`, `web/` | **已完成并验证** |
| **议题 5：分层模型路由与兼容** | 可选三档模型路由（默认继承主配置）+ 供应商能力自适应兼容层（防 400 自动降级与能力缓存） | `config.py`, `llm.py`, `agents.py`, `game_service.py`, `turn_director.py`, `settings-panel.tsx` | **已完成并验证** |
| **议题 6：运行时治理与可观测性** | 联机取消穿透、LRU 冷热懒加载解除 32 硬上限、分级成本/缓存命中率/压缩节省可观测性、文档契约同步 | `room_routes.py`, `room_service.py`, `registry.py`, `api_log.py`, `usage_stats.py`, `web/routes/stats.tsx`, `docs/` | **已完成并验证** |

---

## 2. 六大优化域详细设计

### 议题 1：上下文存储与分层记忆压缩（Context Storage & Hierarchical Compaction）

#### 1.1 现状痛点与代码锚点
- **两套坐标系混用**：`juben_killer/agents.py` 中 `_chapter_anchors` 记录的是过滤 `system` 后的 `history_len` 下标，而 `deepseek_app/application/game_service.py` 中 `summarized_raw_message_count` 记录的是含 `system` 的原始列表长度；一旦出现编辑/撤回/重排，锚点极易漂移。
- **连续 `user` 消息堆叠**：`deepseek_app/application/history.py` 将所有非己方发言都映射为独立 `role="user"` 消息，7 人本中两次发言之间常出现连续 8~15 条 `user`，导致注意力衰减并触发部分模型/网关的严格角色交替校验报错。
- **粗粒度单点压缩与长局膨胀**：`DEFAULT_RECENT_ACT_SPAN = 3` 未按 Token 预算控制，且压缩摘要采用通用 6 段模板，缺乏剧本杀核心的**时间线、不在场证明、谜题进度、秘密保护边界**；此外 `estimate_message_tokens` 未接入真实 `_last_prompt_tokens` 校准。
- **图片线索盲区**：`juben_killer/juben_loader.py` 只向模型注入 `.md` 文本，忽略章节图片线索，AI 玩家与主持人对平面图/验尸图/手写日记图完全失明。

#### 1.2 目标架构：事件化时间线 + 三层记忆

```mermaid
flowchart LR
    subgraph Timeline["统一事件流 (ChatMessage v2)"]
        M["id, seq, act, kind, role, visibility, content, timestamp"]
    end

    subgraph Layers["按 Actor 投影组装 (保持前缀稳定)"]
        S["[Fixed] System Prompt (三层拼接)"]
        L2["[L2 Warm] 早期已完成章节的冻结摘要 (按 act 顺序追加)"]
        L1["[L1 Hot] Token 预算内的近期章节原文 + 回合聚合对话"]
        T["[Runtime] 当前触发语 / 工具回查结果 (L3 按需)"]
    end

    Timeline --> L2
    Timeline --> L1
```

1. **事件化 `ChatMessage` 取代下标锚点**：
   - 扩展 `ChatMessage` 字段：`act: int = 0`、`kind: Literal["speech", "chapter_unlock", "tool_audit", "system"] = "speech"`、`visibility: str = "public"`（支持 `"public"`、`"host_only"`、`"private:player{pid}"`）。
   - 章节推进时直接在时间线写入一条不可变的 `kind="chapter_unlock", act=next_act` 标记事件。构造某 Actor 上下文时，遇到 `chapter_unlock` 自动展开该 Actor 对应章节的剧本正文——**完全消灭 `_chapter_anchors` 整数下标**，任意压缩/撤销/读档都 100% 保持严格时间顺序。
2. **三层分层记忆 + 按章冻结摘要（Frozen Chapter Digest）**：
   - **L2（按章冻结摘要）**：每当章节从 `k` 推进到 `k + 1`，在后台异步使用辅助模型为已完结的第 `k` 章生成各 Actor 视角的不可变章节摘要（缓存于 `chapter_digests[actor][k]`）。因为历史章节摘要一旦生成就不再改动，后续所有回合的前缀都保持**字节稳定**，极大提高 Prefix Cache 命中率。
   - **L1（Token 预算驱动热窗口）**：以 `target_context_tokens`（由 `auto_compress_token_limit` 推导，如默认目标压缩到上限的 60%）为预算，自最新章节往前装入「章节原文 + 原始对话」，超出预算的更早章节自动无缝降级为对应的 L2 冻结摘要，彻底摆脱硬编码 `3` 章的僵硬限制。
   - **剧本杀专属摘要 Schema**：将 6 段通用模板升级为 7 个强结构槽位：
     1. 章节进度与过关要点
     2. 确认时间线与不在场证明
     3. 已验证公开线索（含关键物证编号/位置）
     4. 人物关系与动机推断
     5. 未解谜题与矛盾点
     6. 我的对外立场与承诺
     7. 我的核心秘密与当前暴露程度（仅 AI 玩家视角）
3. **相邻他人发言的回合批聚合（Turn Coalescing）——已采用方案 A**：
   - 在构造发送给 LLM 的消息列表阶段，按「同章/相邻非己方普通发言」聚合为单条带说话人前缀的 `user` 块（不跨越 `assistant` 回复、不跨越 `chapter_unlock` 章节注入、不跨越摘要消息与多模态内容块），既保证 `role` 交替整洁，又保持已冻结前缀字节不变、兼容 Prefix Cache。
4. **真实 Usage 校准的 Token 估算器——已采用**：
   - 每次模型调用返回 `usage.prompt_tokens` 后，按 Actor 维护滑动校准系数 `calibration_ratio = actual_prompt_tokens / estimated_tokens`（钳制在 `[0.6, 1.8]`），将 `tools` schema token 纳入 `estimate_message_tokens`，提升自动压缩阈值准确度。
5. **多模态图片线索接入——已采用方案 B（自动降级）**：
   - 在章节注入文本中告知本章节附带的图片清单，提供 `inspect_image(act, image_name)` 工具以 `image_url`（base64 data URI）按需多模态查看图片线索；
   - 按 `(base_url, model)` 维护视觉能力缓存：若上游模型返回 400/422 拒绝图片消息，自动标记该模型不支持视觉、降级为纯文本占位提示并无缝重试当前回合，绝不因模型不支持视觉导致对局中断。
6. **存储底座升级——已采用 SQLite WAL 方案**：
   - 新增 `deepseek_app/storage/sqlite_store.py`（基于标准库 `sqlite3`，开启 `PRAGMA journal_mode=WAL` 与 `synchronous=NORMAL`），统一承载单人会话（`sessions`）、联机房间（`rooms`）、显式存档（`saves`）与章节冻结摘要（`chapter_digests`）；启动时自动平滑迁移存量 `api_sessions/*.json`、`api_rooms/*.json` 与 JSON 存档文件，兼顾零数据丢失与事务并发安全。

---

### 议题 2：工具调用体系升级（Tool Calling Architecture）

#### 2.1 现状痛点与代码锚点
- **工具跨回合失忆**：`juben_killer/agents.py` 中 `conversation` 仅在单次 `stream_chat` 存活，回合结束后即丢弃；主持人下一轮忘记自己刚查过或修改过什么笔记。
- **压缩后无法回查早期细节**：一旦早期章节被压缩为摘要，主持人与 AI 玩家都没有工具去查回某句原话或某个精确时间点。
- **前端已有能力未对 Agent 开放**：项目已有完备的 `RelationBoardService`（[relation_board.py](../deepseek_app/application/relation_board.py)）和联机房间私密笔记，但 Agent 完全无法联动；联机房间内目前因隔离已关闭 Host 的 `notes` 工具，缺少「公共白板笔记」承载主持人板书。

#### 2.2 优化方案
1. **跨回合工具审计摘要（`tool_audit`）**：
   - 当主持人执行有副作用的工具（推进章节、创建/修改/删除笔记、更新公共白板）后，在时间线写入一条 `visibility="host_only", kind="tool_audit"` 的精简记录（例如 `[工具记录] 已更新笔记「时间线」(revision=3)`），只对主持人可见、不污染玩家视角，且不占用大量 Token。
2. **主持人（DM）工具矩阵升级（已审定并按用户要求放宽 DM 通读权限与多章推进）**：

| 工具名 | 作用 | 安全与权限边界 |
| --- | --- | --- |
| `advance_script` | 推进到下一章（支持可选 `verified_points: list[str]` 核对要点；新章节内容直接随 tool 结果返回并写入 `chapter_unlock` 事件） | **不限制单回合推进次数**（允许剧本在开场或特定节点连续推进多章），仅校验不超过 `max_act` |
| `read_chapter(act, player_id=None)` | 按需查阅任意章节主持人原文（或指定 `player_id` 角色剧本） | **不限制 `act <= current_act`**（DM 本就应可通读全本；仍禁止对玩家泄露未解锁剧情） |
| `search_script(query, scope="host")` | 在全部章节中按关键词检索原段落 | **不限制 `act <= current_act`**，支持全剧本检索 |
| `inspect_image(act, image_name, player_id=None)` | 以多模态方式查看指定章节图片线索 | 遵循白名单图片路径；模型不支持视觉时自动降级为纯文本提示 |
| `notes` / `public_notes` | 单人模式操作玩家笔记；联机房间操作独立的**房间公共白板笔记**（与成员私密笔记彻底隔离） | 修改/删除均需先 `view` + 校验 `revision` |
| `suggest_relation_board` | 提出人物节点/关系边增补草案，前端在关系板提供「主持人板书建议」供玩家查看、一键采纳或忽略 | 不直接覆盖玩家手动布局，避免误改 |
| `whisper_player(player_id, content)` | 向指定玩家发送私密线索或单独回答（写入 `visibility="private:player{pid}"`） | 仅目标玩家与主持人可见 |

3. **AI 玩家（子 Agent）工具矩阵（轻量化、防滥用——已采用）**：
   - 将 AI 玩家的 `chat/stream_chat` 接入轻量工具循环（上限 `PLAYER_TOOL_MAX_ROUNDS = 2`）：
     - `read_my_chapter(act)`：回查自己已解锁章节原文（严格限制 `0 <= act <= current_act`，严禁剧透）；
     - `inspect_image(act, image_name)`：按需以多模态方式查看自己已解锁章节的图片线索（严格限制 `0 <= act <= current_act`，非视觉模型自动降级）；
     - `my_notebook(command="view"|"update", content=...)`：每个 AI 维护 1 份固定上限（≤ 1500 字）的**角色私密备忘录**，跨回合持久化在会话状态中；
     - `yield_turn(reason)`：允许 AI 主动放弃本轮发言，前端呈现轻量系统提示，避免强行凑字数。

---

### 议题 3：子 Agent（AI 玩家）协作方式升级（Multi-Agent Orchestration）

#### 3.1 现状痛点与代码锚点
- **机械串行轮询**：`routes.py`（`_discuss_turn_job`）和 `room_service.py`（`ai_turn`）按 `ai_player_ids[:ai_replies]` 固定编号顺序串行调用，且前端每次只触发静态序列，没有「谁该接话」的动态决策，长讨论中等待时间线性叠加（5 个 AI × 10 秒 = 50 秒）。
- **角色扮演扁平化**：所有 AI 共享同一份通用系统提示（且 `juben/1..6/system.md` 6 个文件完全相同、甚至误贴了 `"murder mystery game host"` 英文指令），缺少隐藏思考与公开发言分离，容易直接自爆秘密或千人一面。

#### 3.2 优化方案（Round 3 已审定）
1. **动态发言调度器（Turn Director）——已采用（单次无剧透路由优化版）**：
   - 新增讨论模式选项：`智能接力（auto）` / `全体依次（all）` / `指定单人（single）`（完全兼容旧请求参数）。
   - `auto` 模式采用**规则高优 + 单次无剧透极简选人**两级调度（**摒弃 6 次全上下文竞价，也不依赖轻量小模型**）：
     1. **规则高优（0 模型调用）**：最新消息中明确 `@角色名`、直呼某 AI 角色名/「玩家N」或直接指向质问时，直接锁定对应 AI 发言；
     2. **单次无剧透选人（仅 1 次约 400~800 token 无状态调用）**：无明确点名时，仅将**最近 6~8 轮公开对话（不含任何剧本正文或私有线索）+ 候选 AI 角色名与玩家性格标签 + 近期发言冷却情况**发送给当前配置的主模型（关闭 `thinking`、`temperature=0`、`max_tokens=128`），直接返回 JSON `{"speakers": [pid1, ...], "reason": "..."}` 选出 1~2 位最该接话的 AI；若模型不可用或解析失败则自动平滑回退到冷却轮转策略。
     - **开销对比**：6 人本从「6 次全上下文 Prefill（约 6 × 10K~20K token）」降至「1 次 ~600 token 无状态请求」，Token 消耗下降 **95%+**；若被选中的 AI 结合自身秘密后确实无新线索可讲，可通过 Round 2 的 `yield_turn` 优雅跳过。
2. **「私下思考 + 公开表态」双阶段扮演——本轮不改（复审确认已原生具备）**：
   - 经代码复审：`juben_killer/agents.py` 默认开启 `thinking="enabled"`（`reasoning_content` 仅记录至日志，绝不向玩家或其他 Agent 暴露，公开发言仅输出 `content`），且 `juben/1..6/system.md` 已明确引导 `<think>` 思考过程；再叠加 Round 2 的 `my_notebook` 私密备忘录，**在主推理模型下系统本身就已经具备完整的「私下思考 + 公开表态」双通道**，无需再额外强塞非推理模型才需要的双阶段 JSON 格式。
3. **群体环节并发预生成——已跳过（不采用）**：
   - 独立分享与辩论接力难以可靠自动区分，且单线程逐个流式体验已足够流畅，本项跳过。
4. **角色差异化配置（剧本杀玩家性格标签库）——已采用（克制桌游玩家定位）**：
   - 明确模拟的是**同桌一起推理通关的剧本杀玩家**，而非过度戏剧化的剧本 NPC；内置 6 个克制、均衡的玩家风格标签库（理性逻辑派、细节考据派、直觉发散派、谨慎求证派、节奏推进派、温和整合派），仅微调发言节奏、盘问习惯与合作倾向，绝不破坏推理体验。
   - **开局锁定、全盘冻结**：单人开局与联机房间开局均支持手动为各 AI 角色指定性格标签或选择「自动分配」（自动分配时尽量错开标签避免撞型）；开局写入固定 System Prompt 并随会话/存档持久化，整局不再变更，100% 保持 KV Prefix Cache 稳定。

---

### 议题 4：主持人 Agent（DM）能力升级（Host / Moderator Capabilities）

#### 4.1 现状痛点与代码锚点
- **System Prompt 互斥覆盖**：`juben_killer/agents.py` 中 `self._script_system_prompt or config.system_prompt or HOST_BASE_SYSTEM` 属于整段覆盖——一旦剧本写了 `0/system.md` 或配置了 `config.ini`，就会丢失系统内置的视角映射与工具协议约束。
- **扶车缺少梯度控制**：当前没有按章节统计扶车进度，主持人难以判断该给方向暗示还是给具体证据聚焦。

#### 4.2 优化方案（Round 3 已审定）
1. **三层解耦的 System Prompt 组合引擎——已采用**：
   - 新增 `juben_killer/prompt_engine.py`，将主持人与 AI 玩家的 System Prompt 统一拆解为稳定拼接的三层（整局缓存冻结，绝不在中途动态改写，确保 Prefix Cache 命中）：
     1. **引擎协议层（不可覆盖）**：Actor 视角映射规则、工具调用规范（贴合 Round 2 实装工具矩阵）、防剧透与输出格式纪律；
     2. **身份与风格层**：主持人拼接核心 DM 职责与 `config.ini` 自定义 `system_prompt`；AI 玩家拼接角色编号/展示名与开局锁定的**玩家性格标签**；
     3. **剧本自定义层**：无损拼接 `<script>/0/system.md` 或 `<script>/<pid>/system.md`（若剧本未提供则使用默认职责模板）。
2. **结构化过关校验——Round 4 已采用「主模型软自检 + 隐蔽人工应急放行阀」**：
   - 不引入小模型或硬性关键词拦截网关，避免复杂推理本误伤卡死玩家。
   - **软自检**：保留并强化 `advance_script(verified_points=[...])` 提示，由主模型在调用推进工具前自行核对过关条件（零额外调用）。
   - **隐蔽应急放行阀**：新增 `POST /api/v1/sessions/{sid}/advance`（单人）与 `POST /api/v1/rooms/{room_id}/advance`（联机仅房主），支持二次确认后手动强制推进一章（同步写入 `chapter_unlock` 事件、重置 `hint_level=0`、写入 `tool_audit` 与前端系统提示）；前端入口隐藏在折叠/角落应急菜单内，绝不干扰正常游玩界面。
3. **分级扶车状态机（Hint Ladder）——已采用**：
   - 在 `GameState` 中按章节维护 `hint_level`（`0..3`，随 `advance_to(next_act)` 自动归零并持久化至快照与 SQLite）；
   - 仅当玩家主动点击「请求提示」按钮（或 API 传 `request_hint=True`）时递增 `hint_level`（封顶 3 级），并在**当次请求尾部触发语**中注入分级指令（不修改 System Prompt，零缓存击穿）：
     - **L1（方向提醒）**：指出尚未深挖的线索方向或人物关系，严禁点破答案；
     - **L2（证据聚焦）**：点名 1~2 个具体已解锁证据或时间线矛盾点，引导交叉比对；
     - **L3（半步推演）**：梳理现有关键事实并完成半步逻辑推导，把最后一步留给玩家亲自确认。
4. **主动控场与一键收敛——已跳过（不采用）**：
   - 玩家卡关时直接使用「请求提示」即可，不再增加多余控场按钮避免界面臃肿。

---

### 议题 5：分层模型路由与供应商兼容（Model Tiering & Provider Compatibility）

#### 5.1 现状痛点
- `deepseek_app/config.py` 全局只有一套 `api_key / base_url / model / thinking / reasoning_effort`，主持人、6 名 AI 玩家和上下文压缩全部跑在同一个最贵的强推理模型上。
- `agents.py` 与 `game_service.py` 无条件发送 `extra_body={"thinking": ...}`，切换到标准 OpenAI / Claude 兼容代理 / Ollama 等端点时易因未知字段报 400。

#### 5.2 优化方案
1. **三档模型路由配置（完全向下兼容）**：
   - 在 `config.ini` 与 `/api/v1/config` 中保留现有主配置作为 `default/host`，新增两个**可选**覆盖档位（留空即继承主配置）：
     - `player_model`（+ 可选独立 `player_thinking` / `player_reasoning_effort` / `player_base_url` / `player_api_key`）：用于 AI 玩家扮演，推荐中低推理强度或高性价比对话模型；
     - `utility_model`（+ 可选端点/Key，强制关闭 thinking）：专责上下文压缩、按章冻结摘要、动态发言调度、过关核验与图片描述。
   - **预期收益**：以 6 人本 20 轮对局估算，单局总 Token 费用可下降 **50%~70%**，压缩与调度耗时降至 **1~3 秒**。
2. **供应商能力适配层（`deepseek_app/llm.py`）**：
   - 引入轻量 `ProviderProfile`（按 `base_url` / `model` 自动识别或显式配置 `api_dialect = auto | deepseek | openai | compatible`）：
     - 自动决定是否注入 `extra_body.thinking`、`reasoning_effort`、`stream_options.include_usage`；
     - 首次遇到不支持 `stream_options` 或 `extra_body.thinking` 的 400 错误时自动降级并缓存该端点的能力标记，避免反复报错。

---

### 议题 6：运行时稳定性、可观测性与产品契约对齐（Runtime & Ops）

1. **联机房间端到端取消穿透**：补齐 `room_routes.py` 与 `room_service.py` 的 `cancel_event` 支持（与单人模式对齐），允许房主中止卡住的生成回合。
2. **会话与房间 TTL 生命周期管理**：
   - 当前上限硬编码 `max_sessions = 32` / `max_rooms = 32` 且无回收，长期运行满额后新用户全部 429。
   - 改为「内存活跃 LRU 缓存 + 磁盘按需懒加载恢复（Cold/Hot 分离）」，既解除 32 个历史会话的硬限制，又控制常驻内存占用；对长期归档会话提供一键清理。
3. **可观测性与统计页升级**：
   - 在 `api_usage.log` 与 `usage_stats.py` 中补充记录 `session_id/room_id`（脱敏哈希）、`compaction_saved_tokens` 与 `provider_tier (host/player/utility)`；
   - 前端 `stats.tsx` 新增：**按角色/模型档位成本占比**、**Prefix Cache 命中率曲线**（直接验证工具循环与分层摘要优化效果）、**单局累计消耗估算**。
4. **API 文档与权限契约对齐**：
   - 同步更新 `docs/api-inventory.md`（修正当前与代码不一致的联机房间存档权限说明）及 `docs/authentication.md`（补充 `scrypt$` 密码生成命令、`JUBEN_TRUST_PROXY`、`JUBEN_COOKIE_SECURE`、`JUBEN_BLOCK_PRIVATE_BASE_URL` 环境变量文档）。

---

## 3. 分阶段实施路线图（供下一轮立项确认）

| 阶段 | 包含议题 | 核心交付物 | 验收指标 |
| --- | --- | --- | --- |
| **Phase 1（优先）** | 议题 1（事件化时间线 + L1/L2 按章冻结摘要 + 真实 Usage 校准 + 回合批聚合） | `ChatMessage v2`、无下标章节投影、`ChapterDigest` 缓存、预算驱动热窗口 | 24 章长局单次输入 Token 稳定在预算内；多次压缩/撤销 100% 不丢章不乱序；Prefix Cache 命中率 ≥ 75% |
| **Phase 2（高性价比）** | 议题 5（三档模型路由 + 供应商能力自适应） | `ProviderProfile`、设置页多档模型配置、兼容 OpenAI/DeepSeek/vLLM | 切换任意 OpenAI 兼容端点零 400 报错；综合单局成本下降 ≥ 50% |
| **Phase 3（核心玩法）** | 议题 2（工具审计 + 回查工具 + 联机公共白板笔记 + 关系板建议）+ 议题 4（三层 Prompt + 过关清单 + 扶车梯度） | `read_chapter`、`search_script`、`public_notes`、`suggest_relation_board`、`HintLadder` | 主持人压缩后仍可准确引用第 0 章细节；误推进率显著下降；联机房间恢复公共白板工具 |
| **Phase 4（多 Agent 质变）** | 议题 3（智能发言调度 + AI 私有笔记/回查/跳过 + 群体并发预演 + 角色 Persona） | `TurnDirector`、AI 工具循环、`my_notebook`、并发群体发言 | 6 人本全体发言延迟下降 ≥ 60%；被点名/被质疑 AI 自动精准响应；秘密保护与辩论自然度显著提升 |
| **Phase 5（工程底座）** | 议题 1.5（多模态图片描述缓存）+ 议题 6（SQLite WAL + 懒加载解除 32 上限 + 联机取消 + 统计升级） | SQLite 存储层、图片 Caption 缓存、统计页缓存命中看板 | 历史会话不受 32 上限阻塞；AI 可基于图片线索参与推理；长局落盘延迟 < 5ms |

---

## 4. 决策状态与下一轮待拍板清单（Decision Checklist）

### 已审定决策（Round 2 ~ Round 4）
- [x] **存储演进**：直接升级为 **SQLite WAL**（并自动兼容迁移存量 JSON 清单）。
- [x] **多模态线索策略**：采用 **方案 B（按需多模态原图 `inspect_image`）**，不支持视觉的模型自动优雅降级。
- [x] **连续 `user` 消息聚合**：采用 **方案 A（未冻结尾段回合批聚合）**。
- [x] **主持人工具权限**：`advance_script` 不限制单回合次数；`read_chapter` / `search_script` 不限制 `act <= current_act`；新增 `tool_audit`、联机房间 `public_notes`、`suggest_relation_board`（草案采纳模式）、`whisper_player`。
- [x] **AI 玩家工具矩阵**：接入轻量工具循环（`read_my_chapter`、`inspect_image`、`my_notebook`、`yield_turn`）。
- [x] **动态发言调度器**：支持 `auto` / `all` / `single`；`auto` 模式采用「规则高优 + 单次无剧透极简选人 + 冷却轮转兜底」（若配置了 `utility_model` 自动走 utility 档位，未配置直接沿用主模型）。
- [x] **AI 玩家性格标签库**：定位为克制的「剧本杀桌游玩家推理风格」标签库，开局手选或自动分配，写入固定 System Prompt 后整局冻结。
- [x] **三层解耦 System Prompt 组合引擎**：引擎协议层 + 身份/风格层 + 剧本自定义层稳定拼接、整局冻结。
- [x] **分级扶车状态机（L0→L3）**：按章追踪 `hint_level`、切章归零、尾部触发语注入（不击穿 Prefix Cache），前端提供单按钮按需申请提示。
- [x] **过关防卡死方案（Round 4）**：主模型 `verified_points` 软自检 + 隐蔽的「手动应急推进」安全阀（单人玩家 / 联机房主可用）。
- [x] **分层模型路由与供应商兼容（Round 4）**：可选三档模型路由（`host` / `player` / `utility`，留空即继承主配置，设置页默认折叠不显臃肿）+ `ProviderProfile` 供应商方言自适应与 400 自动降级缓存。
- [x] **运行时稳定性、可观测性与契约对齐（Round 4）**：联机房间端到端 `cancel_event` 取消穿透；会话与房间冷热 LRU 缓存 + SQLite 懒加载恢复（解除默认 32 上限）；`api_usage.log` / `usage_stats.py` / 统计页补充按档位占比、Prefix Cache 命中率曲线、压缩节省估算与单局汇总（简洁不臃肿）；同步 `docs/api-inventory.md` 与 `docs/authentication.md`。
- [x] **明确跳过项**：群体并发预生成、主动控场与一键收敛；「双阶段扮演」确认已由推理模型原生 `<think>` + `my_notebook` 满足，暂不改动。
