# 页面 spec · 服务与统计

- **路由**：`/stats`。
- **实现**：`web/src/routes/stats.tsx`。
- **目的**：本地后端运行时状态 + 接口清单，用于排查问题与确认前端能力边界。

> 当前页面已复用设置页的 API 用量面板，包含汇总、最近 24 小时趋势和分页明细；
> 完整数据契约见 [`backend-api.md`](./backend-api.md) 的 API 用量统计一节。

## 数据来源

| 接口 | 时机 | 字段 |
| --- | --- | --- |
| `GET /health` | 进入页面（`useHealth`） | `status`、`sessions` |
| `GET /config/status` | 进入页面（`useConfigStatus`） | `configured`、`model` |
| `GET /sessions` | 进入页面（`useSessions`） | 长度 = 活动会话数 |

页面内的接口清单是**前端硬编码的静态表**（不是接口返回）。

## 结构与状态

- 页头：标题「服务与统计」。
- 三张指标卡：服务状态（在线/未连接）、活动会话数（大数 + 上限 32）、模型配置（已配置/未配置 + 模型名）。
- API 用量：无缓存输入、缓存输入、输出、总计、最近 24 小时趋势和最近
  300 条调用明细（每页 30 条）。
- 接口清单表：方法（按 HTTP 动词着色）、路径、用途、前端位置、状态徽标。
- 页脚：Base URL `/api/v1` + 错误信封说明。

### 状态
| 态 | 表现 |
| --- | --- |
| health loading | 指标卡内 loading |
| health error | 大号「未连接」+ `ErrorState` |

## 交互

- 无写操作；主要是只读展示。

## 错误与边界

- 后端没起：指标卡显示「未连接」，其余静态内容仍展示。
- 不展示任何请求正文、提示词、API Key、完整日志（日志含剧本，属敏感数据）。

## 依赖组件

`common/states`、`common/page-header`、`common/status-dot`、`ui/card`、`ui/badge`。

## 设计稿对照

> 后续可补充来源占比环形图等更密集的展示；当前已接入以下只读接口，数据来自脱敏的 `api_usage.log`：
> `GET /api/v1/usage/summary`、`GET /api/v1/usage/timeseries` 和
> `GET /api/v1/usage/records`。所有登录用户都可访问。
