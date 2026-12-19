# 页面 spec · 设置

- **路由**：`/settings`。
- **实现**：`web/src/routes/settings.tsx`。
- **目的**：界面主题、后端连接与模型配置。改完保存立即生效，不用重启后端。

## 数据来源

| 接口 | 时机 | 字段 |
| --- | --- | --- |
| `GET /health` | 进入页面（`useHealth`） | `status`、`sessions` |
| `GET /config` | 进入页面（`useConfig`） | 全部表单初值（`api_key_set` 只回布尔） |
| `GET /config/status` | 进入页面（`useConfigStatus`） | `configured`、`model` |
| `POST /config` | 「保存配置」 | 请求只提交要改的字段；`api_key` 留空=保持原 Key |
| `POST /config/models` | 「从 API 拉取模型」 | 请求可用表单里未保存的 Key/Base URL；响应 `{models, error}` |

> **密钥安全**：前端**永远拿不到**真实 API Key，表单里 Key 输入框始终为空，占位提示「已保存 · 留空则保持原 Key 不变」。

## 结构与状态

四张卡片：
1. **界面主题**：深色沉浸 / 浅色樱花（Tabs，记浏览器本地）。
2. **后端服务**：服务状态徽标、活动会话数、以及「前端如何找到后端」的说明条。
3. **模型配置**：
   - 连接与模型：API Key（密码框）、Base URL、Beta Base URL、模型名称（带 datalist + 「从 API 拉取模型」按钮）。
   - 生成参数：深度思考（enabled/disabled）、推理强度（low/medium/high/xhigh/max）、Temperature、Max Tokens、Top P。
   - 底部：保存说明 + 主按钮「保存配置」。
4. **服务与统计入口**：跳 `/stats`。

### 状态
| 态 | 表现 |
| --- | --- |
| health/config loading | `LoadingState` |
| error | `ErrorState` + 重试 |
| 未配置 | 徽标「未就绪」（红）；已配置「可用」（绿） |
| 拉模型 loading | 按钮 loading；成功提示「拉取到 N 个模型」；失败显示原因 |
| 保存成功 | 绿条：已保存到 `config_path`（区分是否已就绪） |
| 保存失败 | 红条 + 错误文案 |

## 交互

- 拉模型：把当前 Base URL / Key 发给后端代理拉取（Key 为空则用已保存的）。
- 保存：组装 `ConfigSaveRequest`（Key 非空才带上）→ `POST /config`。
  - 副作用：写 `config.ini` + 热更新客户端；**所有已开局会话原地重建 Agent**（保留进度），改完即可用。
- 模型名在拉取列表之外时给「留空会退回默认模型，建议先拉取一次」的提示。

## 错误与边界

- `api_key_missing`(400) / `base_url_missing`(400)：拉模型缺参数，内联红字。
- 校验错误(422)：字段内联。
- **任何位置不回显完整 Key，也不提供「复制 Key」**。
- 影响费用的选项（深度思考、推理强度）要有代价提示。

## 依赖组件

`common/states`、`common/page-header`、`ui/card`、`ui/input`、`ui/tabs`、`ui/separator`、`ui/badge`、`ui/button`、`lib/theme`。

## 设计稿对照

> 后续可选改进：将设置改为抽屉，并补齐系统提示词、调试开关与连接测试。`POST /config` 已支持 `system_prompt`；连接测试需要新增后端探测接口。
