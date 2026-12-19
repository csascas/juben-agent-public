# Juben-Agent · 多智能体剧本杀推理与叙事协同引擎

> **面向长程、非对称信息博弈场景的多智能体（Multi-Agent）协同、分层记忆压缩与动态调度系统**

[![Python 3.10+](https://img.shields.io/badge/Python-3.10%2B-3776AB?logo=python&logoColor=white)](https://www.python.org/)
[![FastAPI](https://img.shields.io/badge/Backend-FastAPI%20%2B%20SQLite%20WAL-009688?logo=fastapi&logoColor=white)](https://fastapi.tiangolo.com/)
[![Tests](https://img.shields.io/badge/Automated%20Tests-205%20Passed-2ea44f)](#测试与验证)
[![Prefix Cache](https://img.shields.io/badge/Prefix%20Cache%20Hit-86.6%25-blue)](#实测运行指标)

---

## 项目简介与核心问题

剧本杀是一类典型的**高难度长程、非对称信息多智能体协作/博弈场景**：在单局持续数小时、跨越 15～46 个章节、包含 6～7 名角色的推演中，主持人（DM）、多名 AI 玩家与真人玩家必须同时维护各自独立的信息边界。直接将传统多 Agent 方案应用于此类场景会迅速暴露四大核心瓶颈：

1. **信息隔离与防剧透难题**：每个角色只能看见自己已解锁的章节、公开讨论与私聊信息；传统共享上下文或下标锚点在编辑、压缩、读档后极易发生漂移或泄露未解锁剧情。
2. **长上下文膨胀与 KV Prefix Cache 击穿**：多轮讨论叠加多章节图文线索后，单局上下文轻易突破数万 Token；粗粒度动态重摘要会反复改写历史前缀，导致大模型推理缓存失效率飙升、成本失控。
3. **多 Agent 机械轮询与高昂调度开销**：固定顺序轮询发言体验生硬，而让所有 AI 各自全上下文“竞价抢话”又会带来成倍的 Prefill 延迟与成本。
4. **工具跨回合失忆与多模态盲区**：纯文本对话无法回查被压缩的早期细节，也难以联动平面图、物证照片、人物关系图谱与推理笔记。

**Juben-Agent** 围绕上述问题从零设计了一套完整的工程与算法解决方案，在真实长局运行中验证了高缓存命中率、低成本调度与严格防剧透边界。

---

## 实测运行指标

基于本地真实多剧本长局运行日志与自动化回归测试套件的实测数据：

| 指标项 | 实测结果 | 技术支撑 |
| :--- | :--- | :--- |
| **累计真实处理 Token** | **57,541,698 Tokens**（1,870 次真实推理请求） | 完整支撑 15～46 章大型剧本的多轮长程推理 |
| **KV Prefix Cache 命中率** | **86.6%**（48.35M 缓存命中 / 55.82M 总输入） | 事件化时间线 + L2 按章冻结摘要 + 字节稳定前缀投影 |
| **55.8M 输入实测参考成本** | **约 ¥29.78**（压缩直接节省约 1.7M Tokens） | 三层记忆预算控制 + 分层模型路由 |
| **多 Agent 发言调度降本** | **单轮调度开销下降 95%+** | 规则高优（0 调用）+ 单次 ~600 Token 无剧透路由选人 |
| **后端自动化回归测试** | **205 / 205 全部通过**（`unittest`，9.6s；含私有剧本回归共 216 项） | 覆盖记忆压缩、权限隔离、工具护栏、联机并发与安全基线 |
| **服务端接口与剧本规模** | **103 个 HTTP/SSE 路由** · **8 套完整剧本** | FastAPI + SQLite WAL + PaddleOCR 剧本结构化管线 |

---

## 核心技术创新

### 1. 事件化多视角时间线与严格防剧透投影
- 以统一不可变事件流（`ChatMessage v2`：`act`, `kind`, `role`, `visibility`）取代脆弱的整数下标锚点，支持 `public`、`host_only`、`private:player{pid}` 三类可见性域。
- 章节推进直接写入 `chapter_unlock` 事件；每次为任意 Actor 构造上下文时按**视角投影规则**（己方→`assistant`，他人→`user` 并注入角色身份前缀，未解锁/私密事件严格过滤）实时生成，同时对相邻非己方发言执行**回合批聚合（Turn Coalescing）**，消除连续多条 `user` 造成的注意力衰减与角色交替报错。

### 2. 三层分层记忆与 Prefix-Cache 友好压缩
- **L2 按章冻结摘要（Frozen Chapter Digest）**：章节推进时异步生成各视角 7 槽位结构化摘要（时间线、不在场证明、公开线索、人物动机、未解矛盾、对外立场、秘密暴露度）。历史摘要生成后**永不改写**，确保后续所有回合前缀字节恒定，实测将 Prefix Cache 命中率稳定在 **86.6%**。
- **L1 Token 预算热窗口 + 真实 Usage 校准**：放弃硬编码章节数，按 `target_context_tokens` 动态保留近期原文；结合上游返回的真实 `usage.prompt_tokens` 维护滑动校准系数（钳制在 `[0.6, 1.8]`），精确控制压缩触发时机。
- **L3 按需工具回查**：被压缩的早期章节与图片线索可通过工具按需精确检索，避免“压缩即失忆”。

### 3. 两级动态发言调度器（Turn Director）
- 摒弃高昂的“N 个 AI 全上下文竞价”，在 `auto` 智能接力模式下采用两级路由：
  1. **规则高优（0 LLM 调用）**：检测到 `@角色名` 或明确点名质问时直接锁定目标 AI。
  2. **单次无剧透路由（~600 Token）**：仅向路由模型传入最近公开对话、性格标签与发言冷却状态（不含任何剧本正文或秘密），输出 JSON 决定 1～2 位最自然接话者；若被选中 AI 确无新信息，可调用 `yield_turn` 优雅让过。

### 4. 工具生态、分级控场与热缓存复用式玩家助手
- **主持人（DM）全工具矩阵与分级扶车状态机（L0→L3）**：支持 `advance_script`（带 `verified_points` 软自检）、`read_chapter`、`search_script`、`inspect_image`、`public_notes`、`suggest_relation_board`、`whisper_player`，并在时间线写入 `host_only` 的 `tool_audit` 消除跨回合失忆。
- **AI 玩家轻量工具循环**：支持严格受限于 `act <= current_act` 的 `read_my_chapter`、`inspect_image`、跨回合私密备忘录 `my_notebook` 与 `yield_turn`。
- **热缓存复用式玩家 AI 助手（`player_assistant.py`）**：一键生成防剧透推理笔记总结与人物关系图谱增量草案；关系板生成复用主持人字节一致的 Warm KV Prefix Cache，配合只读工具拦截保证不污染游戏状态。
- **多模态线索自动降级**：按 `(base_url, model)` 缓存视觉能力，当上游模型不支持图片输入时自动降级为纯文本占位并无缝重试。

### 5. 生产级工程架构与安全治理
- **清晰分层**：`FastAPI API Adapter -> Application Services -> juben_killer Core Engine -> SQLite WAL`，前后端单进程托管。
- **并发与存储**：拆分房间回合锁（`turn_lock`）与元数据锁，避免推理期间阻塞全站读写；采用 SQLite WAL 模式统一管理会话、联机房间、显式存档与章节摘要；支持流式生成 `cancel_event` 实时取消穿透与 LRU 冷热懒加载。
- **安全基线**：`scrypt`/`pbkdf2_sha256` 加盐认证、防 SSRF 校验、原子 JSON 存档（彻底移除 `pickle`）、API Key 严格不出后端、Markdown 原始 HTML 白名单过滤。

---

## 系统架构图

```mermaid
flowchart TB
    subgraph Client["Web 交互层 (React + Vite + SSE)"]
        UI1["主持人协作间 & 分级扶车"]
        UI2["多 Agent 讨论室 & 智能接力"]
        UI3["人物关系图谱 & 推理笔记"]
        UI4["运行时可观测性监控面板"]
    end

    subgraph API["FastAPI 适配层 (103 Routes · Auth · SSE)"]
        R1["单人会话 & 联机房间路由"]
        R2["玩家 AI 笔记/关系板助手 API"]
        R3["配置热更新 & 用量统计 API"]
    end

    subgraph Core["多智能体核心引擎 (juben_killer + application)"]
        TL["统一事件时间线 ChatMessage v2\n(public / host_only / private 隔离)"]
        MEM["三层记忆引擎\nL1 热窗口 + L2 按章冻结摘要 + L3 工具回查"]
        TD["两级无剧透发言调度器 Turn Director"]
        AG["Host DM Agent / AI Player Agents\n(流式工具调用 · 多模态自动降级)"]
    end

    subgraph Storage["持久化与观测底座"]
        DB[("SQLite WAL\nsessions / rooms / saves / chapter_digests")]
        LOG["脱敏请求日志 & Token/Cache 统计"]
        OCR["PaddleOCR 剧本结构化预处理管线"]
    end

    Client <-->|HTTP / SSE Stream| API
    API --> Core
    TL --> MEM
    MEM --> AG
    TD --> AG
    Core <--> DB
    AG --> LOG
    OCR -.-> Core
```

---

## 运行界面截图

### 1. AI 主持人协作间（分级扶车状态机 L0–L3 + 实时上下文分层压缩）
![AI 主持人协作间](docs/screenshots/01-host.png)

### 2. 多 Agent 玩家讨论室（智能接力 / 全体 AI / 点名调度与 6 角色视角隔离）
![多 Agent 玩家讨论室](docs/screenshots/02-discuss.png)

### 3. 人物关系图谱（32 节点 / 39 关系边，支持热缓存复用式 AI 关系整理与草案采纳）
![人物关系图谱](docs/screenshots/03-relations.png)

### 4. 推理笔记工作台（防剧透 AI 章节/全本笔记总结 + 结构化 Markdown 编辑）
![推理笔记工作台](docs/screenshots/04-notes.png)

### 5. 运行时可观测性与成本监控（57.5M+ Tokens · 1,870 次请求 · 86.6% 缓存命中率）
![运行时可观测性与成本监控](docs/screenshots/05-stats.png)

---

## 快速启动

### 环境依赖
- Python 3.10+
- Node.js 20+ 与 pnpm 10+

### 一键启动（本地免登录模式）
未配置 `auth.json` 时，服务监听 `127.0.0.1` 自动进入本地模式：

```bash
# 安装依赖并启动（自动构建前端并打开浏览器）
pip install -r requirements.txt
pnpm --dir web install
pnpm start
```

默认访问地址：`http://127.0.0.1:8000`（API 文档：`http://127.0.0.1:8000/docs`）。

### 多账号与局域网联机模式
```bash
pnpm init:auth    # 生成 auth.json，请务必修改默认密码后再启用局域网监听
pnpm dev          # 开发模式：FastAPI 热重载 (8000) + Vite 热更新 (5173)
```

---

## 目录结构

```text
├── deepseek_app/
│   ├── api/                 # FastAPI 工厂、认证中间件、单人/联机/统计路由与契约
│   ├── application/         # 会话/房间编排、三层记忆压缩、发言调度器、AI 笔记与关系板助手
│   ├── storage/             # SQLite WAL 持久化存储与存量平滑迁移
│   ├── config.py / llm.py   # 分层模型路由与供应商能力自适应兼容层
│   └── api_log.py / usage_stats.py  # 脱敏用量统计与缓存命中率可观测性
├── juben_killer/            # Host/Player Agent、事件化状态机、提示词引擎、工具矩阵、多模态适配
├── scripts/                 # PaddleOCR 剧本 PDF 解析管线与启动脚本
├── web/                     # React + Vite + TypeScript Web 交互端
├── tests/                   # 205 项公开自动化单元测试与集成回归测试
└── docs/                    # 系统优化架构文档、API 清单、前后端契约与运行截图
```

---

## 测试与验证

```bash
# 运行全部 205 项公开后端单元测试与回归测试
python -m unittest discover -s tests -v

# 前端类型检查与生产构建验证
pnpm typecheck
pnpm build
```

更多架构设计细节与接口规范见：
- [六大优化域与三层记忆架构设计文档](docs/optimization-plan.md)
- [HTTP / SSE 接口清单与安全约束](docs/api-inventory.md)
- [认证与权限隔离说明](docs/authentication.md)

---

## 数据安全、版权与隐私说明

- **剧本版权声明**：本公开仓库完整开源了全部多智能体引擎源码、自动化测试套件、架构文档与运行截图；为尊重第三方原创剧本著作权，项目内部长局验证所使用的商业剧本正文**不随公开仓库分发**。仓库内置了一套 100% 原创脱敏演示模板（`juben/demo_lighthouse/`，6 角色 × 12 章节含图片线索格式），克隆后可直接运行体验与验证全套单元测试。
- `config.ini`（模型 API Key）、`auth.json`（账号密码）、`juben_state.db` 与各类运行时日志均已加入 `.gitignore`，**不随代码仓库分发**。
- 前端永远无法获取真实 API Key；公网部署时请在外层配合 HTTPS、Cloudflare Tunnel 或 Tailscale 使用。
