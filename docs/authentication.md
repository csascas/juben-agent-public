# 登录、会话与多账号隔离

本文说明 Web/FastAPI 版本的登录、认证、登录限流和账号隔离行为。

## 1. 功能概览

- 账号保存在项目根目录的 JSON 文件 `auth.json` 中，推荐使用 `scrypt$` 或 `pbkdf2_sha256$` 加盐哈希存储密码（同时向下兼容旧版明文密码）。
- 登录页由后端直接提供，不经过 React 前端。
- 登录成功后服务端创建一个内存 Session，并通过 `juben_session` Cookie 识别客户端。
- 未登录访问受保护页面会跳转到 `/login`；未登录访问 API 会收到 `401`。
- 普通用户只能查看和操作自己创建的对局。
- `admin` 用户可以查看全部对局，并访问模型配置接口。
- 登录失败按“客户端 IP + 用户名”限流（反代部署时可配置 `JUBEN_TRUST_PROXY` 识别真实客户端 IP）。
- 认证 Session 不写入数据库，服务重启后需要重新登录。游戏会话与房间状态通过
  SQLite WAL（`juben_state.db`）持久化，两者不是同一份数据。

## 2. 认证配置

首次启动前，从模板生成配置：

```powershell
pnpm init:auth
```

默认配置格式：

```json
{
  "sessions": {
    "idle_minutes": 120,
    "absolute_hours": 12
  },
  "login": {
    "max_failures": 5,
    "window_minutes": 15
  },
  "users": {
    "admin": {
      "password": "change-admin-password",
      "role": "admin"
    },
    "alice": {
      "password": "change-alice-password",
      "role": "user"
    }
  }
}
```

| 字段 | 含义 |
| --- | --- |
| `sessions.idle_minutes` | Session 空闲多久后失效 |
| `sessions.absolute_hours` | Session 从创建起最长存活多久 |
| `login.max_failures` | 限流窗口内允许的连续失败次数 |
| `login.window_minutes` | 登录失败计数的滑动窗口 |
| `users.<username>.password` | 推荐 `scrypt$<salt_b64>$<hash_b64>` 或 `pbkdf2_sha256$<iter>$<salt_b64>$<hash_b64>` 哈希（兼容明文） |
| `users.<username>.role` | `admin` 或普通用户角色 |

### 2.1 生成 `scrypt$` 密码哈希

推荐使用内置工具为 `auth.json` 生成加盐 `scrypt$` 密码哈希，避免在文件中保存明文密码：

```powershell
python -c "import getpass; from deepseek_app.api.auth import hash_password; print(hash_password(getpass.getpass('Password: ')))"
```

将输出的 `scrypt$...` 字符串直接填入 `auth.json` 中对应用户的 `password` 字段即可。

### 2.2 安全与部署环境变量

| 环境变量 | 默认值 | 说明 |
| --- | --- | --- |
| `JUBEN_AUTH_FILE` | `<project_root>/auth.json` | 自定义账号配置文件路径（相对路径基于项目根目录） |
| `JUBEN_TRUST_PROXY` | `0` | 设为 `1`/`true` 时信任上游可信反代传入的 `X-Forwarded-For` 与 `X-Forwarded-Proto`，用于真实客户端 IP 限流与 HTTPS 识别；裸奔公网时务必保持关闭 |
| `JUBEN_COOKIE_SECURE` | `auto` | 控制登录 Cookie 的 `Secure` 标记：`auto`（自动按 HTTPS / 可信反代 `X-Forwarded-Proto: https` 开启）、`1`/`true`（强制开启）、`0`/`false`（强制关闭） |
| `JUBEN_BLOCK_PRIVATE_BASE_URL` | `0` | 设为 `1`/`true` 时禁止将模型 `base_url` 指向私网、回环或保留 IP（元数据地址 `169.254.169.254` 等始终默认拦截） |

默认读取 `<project_root>/auth.json`。可以用 `JUBEN_AUTH_FILE` 指向其他文件；
相对路径仍以项目根目录为基准。

默认监听 `127.0.0.1` 时，如果没有 `auth.json`，服务自动进入本地模式：
无需登录，前端使用本地管理员身份，可直接选择剧本、创建对局和配置模型。
本地模式也适用于 `localhost`、`::1` 等回环地址。

已有 `auth.json` 或设置了 `JUBEN_AUTH_FILE` 时，仍使用账号登录并校验配置。
JSON 无效或字段不合法会拒绝启动。监听 `0.0.0.0` 等非回环地址时必须提供
有效的认证配置；缺失时提示运行 `pnpm init:auth`。

`auth.json` 包含明文密码，已加入 `.gitignore`，不能提交或公开。

## 3. 登录流程

```mermaid
sequenceDiagram
    participant B as Browser
    participant A as FastAPI AuthMiddleware
    participant L as Static login page

    B->>A: GET /
    A-->>B: 303 /login?next=/
    B->>L: GET /login
    L-->>B: 登录表单
    B->>A: POST /api/v1/auth/login
    A->>A: 校验账号、密码和失败次数
    A-->>B: Set-Cookie juben_session=... + 303 或 200 JSON
    B->>A: GET /api/v1/sessions（携带 Cookie）
    A->>A: 恢复 Session 与用户角色
    A-->>B: 只返回该用户有权访问的数据
```

HTML 登录表单提交 `application/x-www-form-urlencoded`；接口也接受 JSON：

```json
{
  "username": "alice",
  "password": "change-alice-password",
  "next": "/"
}
```

成功后的 JSON 响应：

```json
{
  "username": "alice",
  "role": "user",
  "expires_at": 1758000000.0
}
```

页面表单登录成功时返回 `303`，并跳转到安全的站内 `next` 地址；如果未提供
`next`，跳转到 `/`。`next` 只接受站内绝对路径，协议地址、`//` 和反斜杠路径
都会被拒绝。

## 4. Session Cookie

| 属性 | 当前值 | 说明 |
| --- | --- | --- |
| 名称 | `juben_session` | 服务端 Session 的随机令牌 |
| `HttpOnly` | 是 | JavaScript 不能通过 `document.cookie` 读取 |
| `SameSite` | `Lax` | 降低跨站请求携带 Cookie 的风险 |
| `Path` | `/` | 整个站点生效 |
| `Max-Age` | 等于 `absolute_hours * 3600` 秒 | 浏览器侧的最长保存时间 |
| `Secure` | 动态（默认 `auto`） | 默认在 HTTPS 或可信反代 `X-Forwarded-Proto: https` 下自动启用，也可通过 `JUBEN_COOKIE_SECURE` 显式覆盖 |

Session 令牌由 `secrets.token_urlsafe(32)` 生成，只保存在当前 Python 进程的
内存字典中。Session 同时受空闲超时和绝对超时限制，任一超时后必须重新登录。
服务重启也会使所有认证 Session 失效。

`HttpOnly` 只阻止前端 JavaScript 读取 Cookie，**不能防止网络监听**。当前使用
纯 HTTP，链路上的攻击者可以读取登录密码、`Set-Cookie` 和后续请求中的 Cookie，
然后重放 Session。登录限流也无法阻止已经窃取凭据或 Cookie 的攻击者。公网部署
必须在外层使用 HTTPS、Cloudflare Tunnel、Tailscale 或等价的可信传输方案。

## 5. 后端认证 API

这 3 个接口设置了 `include_in_schema=False`，2 个静态页面也不会进入 API
schema，因此它们都不会出现在 FastAPI 自动生成的 OpenAPI 文档和前端生成类型中。

### `GET /login`

- 公开访问。
- 已登录时返回 `303` 到安全的 `next` 或 `/`。
- 未登录时返回后端托管的静态登录页，并设置 `Cache-Control: no-store`。

### `GET /logout`

- 公开访问。
- 返回后端托管的静态退出确认页，不执行退出。
- 实际退出需要向 `/api/v1/auth/logout` 发送 POST。

### `POST /api/v1/auth/login`

- 公开访问。
- 请求体支持表单和 JSON，字段为 `username`、`password`、可选 `next`。
- 成功时创建 Session 并设置 `juben_session` Cookie。
- 表单请求返回 `303`，JSON 请求返回用户名、角色和过期时间。
- 密码错误返回 `401 invalid_credentials`；表单请求会重定向到
  `/login?error=invalid_credentials`。
- 超过限流阈值返回 `429 login_rate_limited`，响应包含 `Retry-After`。

### `POST /api/v1/auth/logout`

- 公开访问，但只有请求携带有效 Cookie 时才能注销对应 Session。
- 从服务端内存删除 Session，并删除浏览器 Cookie。
- JSON 请求返回 `204`；表单请求返回 `303 /login`。

### `GET /api/v1/auth/me`

- 需要有效 Session。
- 返回当前用户的 `username`、`role` 和 `expires_at`。
- 未登录返回 `401 authentication_required`。

## 6. 访问控制规则

中间件会对所有 HTTP 请求恢复 Session。以下路径无需登录：

```text
/login
/logout
/api/v1/auth/login
/api/v1/auth/logout
/api/v1/health
```

其余 API 未登录时返回：

```json
{
  "error": {
    "code": "authentication_required",
    "message": "请先登录",
    "details": {}
  }
}
```

其余非 API 页面未登录时会返回 `303` 到 `/login?next=...`。

角色规则：

| 角色 | 对局列表/查看/操作 | 模型配置 | 说明 |
| --- | --- | --- | --- |
| 普通用户 | 仅自己的 `owner_id == username` 的对局 | 只能读 `/config/status` | `GET/POST /config` 和模型列表返回 `403` |
| `admin` | 全部对局 | 可读写 | 不受 `owner_id` 过滤 |

普通用户访问其他用户的对局时统一返回 `404 session_not_found`，避免通过错误码
判断对局是否真实存在。创建对局时会把当前用户名写入 `owner_id`，并保存到
`api_sessions/<session_id>.json`；旧版没有 `owner_id` 的会话清单按 `admin`
归属处理，避免升级后丢失历史对局。

## 7. 登录限流

失败记录以 `(client_ip, username)` 为键保存在当前进程内存中：

- 只统计失败登录，成功登录会清除该键的失败记录。
- 达到 `max_failures` 后，在 `window_minutes` 窗口内返回 `429`。
- 响应包含 `Retry-After`，客户端应等待指定秒数再重试。
- 限流记录会随服务重启清空，也不会在多个 Uvicorn worker 之间共享。

当前应用仍只支持单进程部署，不应直接启动多个 Uvicorn worker。

## 8. 调用示例

使用 Cookie 文件保存登录状态：

```bash
curl -i -c cookies.txt \
  -d 'username=alice&password=change-alice-password' \
  http://127.0.0.1:8000/api/v1/auth/login

curl -i -b cookies.txt \
  http://127.0.0.1:8000/api/v1/auth/me

curl -i -b cookies.txt \
  -X POST \
  http://127.0.0.1:8000/api/v1/auth/logout
```

示例中的密码会出现在 shell 历史中；真实环境不要直接照抄明文密码，且纯 HTTP
不能安全地通过不可信网络传输这些内容。

## 9. 测试与相关文件

认证的 HTTP 级测试位于 `tests/test_auth.py`，覆盖登录页、成功/失败登录、
限流、退出、Session 恢复、账号隔离和管理员权限。

相关实现：

| 文件 | 职责 |
| --- | --- |
| `auth.example.json` | 多账号配置模板 |
| `deepseek_app/api/auth.py` | 配置解析、密码校验、Session 和登录限流 |
| `deepseek_app/api/auth_routes.py` | 静态页面、认证路由和 ASGI 中间件 |
| `deepseek_app/api/auth_login.html` | 后端静态登录页 |
| `deepseek_app/api/auth_logout.html` | 后端静态退出确认页 |
| `deepseek_app/api/registry.py` | 对局 `owner_id` 过滤和持久化 |
| `deepseek_app/api/routes.py` | 用户归属与管理员权限检查 |

运行认证测试：

```powershell
python -m unittest -v tests.test_auth
```
