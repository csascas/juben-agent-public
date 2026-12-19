import { Activity, Database, RefreshCw, ShieldCheck, TrendingUp } from "lucide-react"
import { Link } from "react-router-dom"

import { ErrorState, LoadingState } from "@/components/common/states"
import { UsagePanel } from "@/components/settings/usage-panel"
import { Badge } from "@/components/ui/badge"
import { Button } from "@/components/ui/button"
import { Card } from "@/components/ui/card"
import { Segmented } from "@/components/ui/segmented"
import { Table, TableBody, TableCell, TableHead, TableHeaderCell, TableRow } from "@/components/ui/table"
import { useConfigStatus, useHealth, useSessions } from "@/lib/queries"
import { useState } from "react"

interface Endpoint {
  method: string
  path: string
  purpose: string
  usedBy: string
}

const ENDPOINTS: Endpoint[] = [
  { method: "GET", path: "/health", purpose: "服务健康与配置状态", usedBy: "顶栏" },
  { method: "POST", path: "/api/v1/auth/login", purpose: "登录", usedBy: "登录页" },
  { method: "POST", path: "/api/v1/auth/logout", purpose: "退出登录", usedBy: "顶栏" },
  { method: "GET", path: "/api/v1/auth/me", purpose: "当前用户与角色", usedBy: "全站" },
  { method: "GET", path: "/config/status", purpose: "配置是否可用（不含 Key）", usedBy: "设置" },
  { method: "GET", path: "/sessions", purpose: "对局列表", usedBy: "对局" },
  { method: "POST", path: "/sessions", purpose: "新建对局", usedBy: "对局" },
  { method: "GET", path: "/sessions/{sid}", purpose: "对局状态 + 讨论记录 + 笔记", usedBy: "全站" },
  { method: "DELETE", path: "/sessions/{sid}", purpose: "删除对局", usedBy: "对局" },
  { method: "GET", path: "/sessions/{sid}/bootstrap", purpose: "角色清单与章节总数", usedBy: "开局" },
  { method: "POST", path: "/sessions/{sid}/start", purpose: "选择角色并开局", usedBy: "开局" },
  { method: "GET", path: "/sessions/{sid}/clues/{act}", purpose: "章节正文 + 图片清单", usedBy: "已知线索" },
  { method: "GET", path: "/sessions/{sid}/clues/{act}/images/{name}", purpose: "章节图片（白名单）", usedBy: "已知线索" },
  { method: "GET", path: "/sessions/{sid}/notes", purpose: "笔记列表 / 搜索", usedBy: "玩家笔记" },
  { method: "POST", path: "/sessions/{sid}/notes", purpose: "新建笔记", usedBy: "玩家笔记" },
  { method: "GET", path: "/sessions/{sid}/notes/{id}", purpose: "笔记详情", usedBy: "玩家笔记" },
  { method: "PATCH", path: "/sessions/{sid}/notes/{id}", purpose: "保存笔记（乐观锁）", usedBy: "玩家笔记" },
  { method: "DELETE", path: "/sessions/{sid}/notes/{id}", purpose: "删除笔记", usedBy: "玩家笔记" },
  { method: "POST", path: "/sessions/{sid}/turns/host/stream", purpose: "主持人回合（SSE）", usedBy: "玩家与主持人" },
  { method: "POST", path: "/sessions/{sid}/turns/discuss/stream", purpose: "讨论回合（SSE）", usedBy: "玩家讨论区" },
  { method: "GET", path: "/sessions/{sid}/saves", purpose: "存档列表", usedBy: "存档管理" },
  { method: "POST", path: "/sessions/{sid}/saves", purpose: "保存当前进度", usedBy: "存档管理" },
  { method: "POST", path: "/sessions/{sid}/saves/{save_id}/load", purpose: "读取存档", usedBy: "存档管理" },
  { method: "DELETE", path: "/sessions/{sid}/saves/{save_id}", purpose: "删除存档", usedBy: "存档管理" },
]

const METHOD_TONE: Record<string, string> = {
  GET: "text-info",
  POST: "text-success",
  PATCH: "text-warning",
  DELETE: "text-danger",
}

export function StatsRoute() {
  const health = useHealth()
  const config = useConfigStatus()
  const sessions = useSessions()
  const [scope, setScope] = useState<"all" | "session">("all")

  const rows = scope === "session" ? ENDPOINTS.slice(1, 12) : ENDPOINTS

  return (
    <div className="mx-auto w-full max-w-[1100px] px-4 py-8 lg:px-8">
      <header className="flex flex-wrap items-end justify-between gap-3">
        <div>
          <h1 className="text-display text-foreground">API 调用及 AI 引擎统计</h1>
          <p className="mt-1 text-caption text-muted-foreground">
            监控当前对局的运行状态、接口可用性与调用面。
          </p>
        </div>
        <Button
          variant="secondary"
          size="sm"
          onClick={() => {
            void health.refetch()
            void sessions.refetch()
          }}
          disabled={health.isFetching}
        >
          <RefreshCw className={health.isFetching ? "size-3.5 animate-spin" : "size-3.5"} />
          刷新统计
        </Button>
      </header>

      <div className="mt-6 grid gap-4 sm:grid-cols-2 xl:grid-cols-4">
        <MetricCard
          icon={Activity}
          label="服务状态"
          value={health.isPending ? "—" : health.isError ? "未连接" : (health.data?.status ?? "—")}
          tone={health.isError ? "danger" : "success"}
          foot={health.isError ? "无法连接本地后端" : "本地单进程运行"}
        />
        <MetricCard
          icon={Database}
          label="活动会话"
          value={sessions.data?.length ?? "—"}
          foot="LRU 冷热自动缓存"
        />
        <MetricCard
          icon={ShieldCheck}
          label="已实现接口"
          value={ENDPOINTS.length}
          foot="认证 3 + 业务 26"
        />
        <MetricCard
          icon={TrendingUp}
          label="模型配置"
          value={
            !config.data?.configured
              ? "未配置"
              : config.data.api_status === "auth_error"
                ? "Key 失效"
                : config.data.api_status === "quota_error"
                  ? "额度不足"
                  : config.data.api_status === "error"
                    ? "连接异常"
                    : config.data.api_status === "ok"
                      ? "可用（已验证）"
                      : "已配置（未验证）"
          }
          tone={
            !config.data?.configured
              ? "warning"
              : config.data.api_status === "auth_error" ||
                  config.data.api_status === "quota_error" ||
                  config.data.api_status === "error"
                ? "danger"
                : "success"
          }
          foot={
            config.data?.api_error_message || config.data?.model || "—"
          }
        />
      </div>

      {health.isError ? (
        <ErrorState
          className="mt-5"
          error={health.error}
          onRetry={() => void health.refetch()}
        />
      ) : null}

      <UsagePanel className="mt-5" />

      <Card className="mt-5">
        <div className="flex flex-wrap items-center justify-between gap-3 p-5 pb-3">
          <h2 className="flex items-center gap-2 text-h2 text-foreground">
            接口清单
            <Badge variant="success">{ENDPOINTS.length} 个可用</Badge>
          </h2>
          <Segmented<"all" | "session">
            value={scope}
            onChange={setScope}
            options={[
              { value: "all", label: "全部" },
              { value: "session", label: "对局相关" },
            ]}
          />
        </div>
        {health.isPending ? (
          <LoadingState label="载入中" className="py-8" />
        ) : (
          <Table>
            <TableHead>
              <TableRow>
                <TableHeaderCell className="pl-5">方法</TableHeaderCell>
                <TableHeaderCell>路径</TableHeaderCell>
                <TableHeaderCell>用途</TableHeaderCell>
                <TableHeaderCell className="pr-5">前端位置</TableHeaderCell>
              </TableRow>
            </TableHead>
            <TableBody>
              {rows.map((endpoint) => (
                <TableRow key={`${endpoint.method}-${endpoint.path}`}>
                  <TableCell
                    className={`pl-5 font-mono font-medium ${METHOD_TONE[endpoint.method] ?? ""}`}
                  >
                    {endpoint.method}
                  </TableCell>
                  <TableCell className="font-mono whitespace-nowrap text-foreground">
                    {endpoint.path}
                  </TableCell>
                  <TableCell className="text-muted-foreground">{endpoint.purpose}</TableCell>
                  <TableCell className="pr-5 text-muted-foreground">{endpoint.usedBy}</TableCell>
                </TableRow>
              ))}
            </TableBody>
          </Table>
        )}
      </Card>

      <p className="mt-4 text-caption text-muted-foreground">
        Base URL：<span className="font-mono">/api/v1</span> · 错误统一为{" "}
        <span className="font-mono">{"{ error: { code, message, details } }"}</span> ·{" "}
        <Link to="/sessions" className="text-accent underline">
          返回对局列表
        </Link>
      </p>
    </div>
  )
}

function MetricCard({
  icon: Icon,
  label,
  value,
  foot,
  tone = "neutral",
}: {
  icon: React.ComponentType<{ className?: string }>
  label: string
  value: string | number
  foot?: string
  tone?: "neutral" | "success" | "warning" | "danger"
}) {
  const toneClass = {
    neutral: "text-foreground",
    success: "text-success",
    warning: "text-warning",
    danger: "text-danger",
  }[tone]

  return (
    <Card className="p-5">
      <p className="flex items-center gap-2 text-caption text-muted-foreground">
        <Icon className="size-3.5" />
        {label}
      </p>
      <p className={`mt-2 font-mono text-display ${toneClass}`}>{value}</p>
      {foot ? (
        <p className="mt-1 truncate text-caption text-muted-foreground">{foot}</p>
      ) : null}
    </Card>
  )
}
