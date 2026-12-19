import {
  Activity,
  ArrowDownToLine,
  ArrowUpFromLine,
  ChevronLeft,
  ChevronRight,
  Database,
  RefreshCw,
  Sparkles,
  Zap,
} from "lucide-react"
import { useEffect, useMemo, useState } from "react"

import { LineChart } from "@/components/common/line-chart"
import { ErrorState, LoadingState } from "@/components/common/states"
import { Badge } from "@/components/ui/badge"
import { Button } from "@/components/ui/button"
import { Card } from "@/components/ui/card"
import { Collapsible } from "@/components/ui/collapsible"
import { Progress } from "@/components/ui/progress"
import { Segmented } from "@/components/ui/segmented"
import {
  Table,
  TableBody,
  TableCell,
  TableHead,
  TableHeaderCell,
  TableRow,
} from "@/components/ui/table"
import type { UsageRecord, UsageRecordsQuery } from "@/lib/api-types"
import { useAuth } from "@/lib/auth"
import { formatClock, formatDateTime } from "@/lib/format"
import { useUsageRecords, useUsageSummary, useUsageTimeseries } from "@/lib/queries"
import { cn } from "@/lib/utils"

const PAGE_SIZE = 30
const MAX_RECORDS = 300

function formatNumber(value: number | null | undefined): string {
  return new Intl.NumberFormat("zh-CN").format(Math.max(0, value ?? 0))
}

function compactNumber(value: number | null | undefined): string {
  const number = Math.max(0, value ?? 0)
  if (number < 1000) return String(number)
  if (number < 1_000_000) return `${(number / 1000).toFixed(number < 10_000 ? 1 : 0)}K`
  return `${(number / 1_000_000).toFixed(1)}M`
}

function actorLabel(actor: string): string {
  if (actor === "host") return "主持人"
  if (actor === "director") return "发言调度"
  if (actor === "single_chat") return "单聊"
  const match = /^player(\d+)$/.exec(actor)
  return match ? `AI 玩家 ${match[1]}` : actor || "未知来源"
}

function tierLabel(tier: string): string {
  if (tier === "host") return "主持人 (Host)"
  if (tier === "player") return "AI 玩家 (Player)"
  if (tier === "utility") return "辅助工具 (Utility)"
  return tier || "其他"
}

function kindLabel(kind: string): string {
  if (kind === "stream") return "流式"
  if (kind === "stream_followup") return "工具后续"
  if (kind === "chat") return "普通请求"
  if (kind === "context_compress") return "上下文压缩"
  if (kind === "chapter_digest") return "章节摘要"
  if (kind === "turn_select") return "发言调度"
  return kind || "调用"
}

function sourceLabel(record: UsageRecord): string {
  return `${actorLabel(record.actor)} · ${kindLabel(record.kind)}`
}

function durationLabel(value: number | null): string {
  if (value === null) return "--"
  if (value < 1000) return `${value}ms`
  return `${(value / 1000).toFixed(1)}s`
}

function statusLabel(record: UsageRecord): string {
  if (record.status === "success") return "成功"
  if (record.error_code === "timeout") return "超时"
  if (record.error_code === "rate_limited") return "限流"
  if (record.error_code === "authentication_error") return "鉴权失败"
  if (record.error_code === "connection_error") return "连接失败"
  return "失败"
}

function pageItems(current: number, total: number): Array<number | "ellipsis"> {
  if (total <= 7) return Array.from({ length: total }, (_, index) => index + 1)
  const items: Array<number | "ellipsis"> = [1]
  const start = Math.max(2, current - 1)
  const end = Math.min(total - 1, current + 1)
  if (start > 2) items.push("ellipsis")
  for (let page = start; page <= end; page += 1) items.push(page)
  if (end < total - 1) items.push("ellipsis")
  items.push(total)
  return items
}

export function UsagePanel({ className }: { className?: string }) {
  const { isAdmin } = useAuth()
  const [username, setUsername] = useState("")
  const [page, setPage] = useState(1)
  const [jumpPage, setJumpPage] = useState("")
  const [chartMetric, setChartMetric] = useState<"tokens" | "cache">("tokens")

  const scope = isAdmin ? username : ""
  const summary = useUsageSummary("all", scope)
  const trend = useUsageTimeseries("24h", scope)
  const recordsQuery = useMemo<UsageRecordsQuery>(
    () => ({
      window: "all",
      username: scope,
      page,
      size: PAGE_SIZE,
      sort: "timestamp",
      order: "desc",
    }),
    [page, scope],
  )
  const records = useUsageRecords(recordsQuery)

  const visibleTotal = Math.min(records.data?.total ?? 0, MAX_RECORDS)
  const pageCount = Math.max(1, Math.ceil(visibleTotal / PAGE_SIZE))

  useEffect(() => {
    setPage(1)
  }, [username])

  useEffect(() => {
    if (page > pageCount) setPage(pageCount)
  }, [page, pageCount])

  const refresh = () => {
    void summary.refetch()
    void trend.refetch()
    void records.refetch()
  }

  const refreshing =
    summary.isFetching || trend.isFetching || records.isFetching
  const users = summary.data?.available_users ?? []
  const trendPoints = trend.data?.points ?? []
  const trendValues = trendPoints.map((point) =>
    chartMetric === "cache"
      ? Math.round((point.cache_hit_rate ?? 0) * 1000) / 10
      : point.total_tokens,
  )
  const tiers = (summary.data?.by_tier ?? []).filter((item) => item.requests > 0)
  const scopes = summary.data?.by_scope ?? []
  const compactionSaved = summary.data?.compaction_saved_tokens ?? 0
  const estimatedCost = summary.data?.estimated_cost_cny ?? 0
  const trendLabels = trendPoints.map((point, index) => {
    const last = trendPoints.length - 1
    return index === 0 || index === 6 || index === 12 || index === 18 || index === last
      ? formatClock(point.start)
      : ""
  })

  return (
    <div className={cn("space-y-5", className)}>
      <div className="flex flex-wrap items-center justify-between gap-3">
        <div>
          <h2 className="text-h2 text-foreground">API 用量</h2>
          <p className="mt-1 text-caption text-muted-foreground">
            {isAdmin
              ? "查看全部用户或指定用户的模型调用与 Token 消耗。"
              : "当前仅展示你自己的模型调用与 Token 消耗。"}
          </p>
        </div>
        <div className="flex flex-wrap items-center gap-2">
          {isAdmin ? (
            <select
              aria-label="选择用量用户"
              value={username}
              onChange={(event) => setUsername(event.target.value)}
              className="h-8 rounded-control border border-border bg-surface-soft px-3 text-caption text-foreground outline-none focus-visible:ring-2 focus-visible:ring-ring/50"
            >
              <option value="">全部用户</option>
              {users.map((name) => (
                <option key={name} value={name}>
                  {name}
                </option>
              ))}
            </select>
          ) : null}
          <Button
            variant="secondary"
            size="sm"
            loading={refreshing}
            onClick={refresh}
          >
            <RefreshCw className="size-3.5" />
            刷新
          </Button>
        </div>
      </div>

      <Card className="overflow-hidden">
        {summary.isPending ? (
          <LoadingState label="读取用量汇总" className="py-12" />
        ) : summary.isError ? (
          <ErrorState
            error={summary.error}
            onRetry={() => void summary.refetch()}
            className="py-10"
          />
        ) : (
          <>
            <div className="grid gap-6 p-5 lg:grid-cols-[minmax(0,1fr)_22rem] lg:items-center">
              <div className="flex items-center gap-4">
                <span className="grid size-14 shrink-0 place-items-center rounded-[14px] bg-info/12 text-info">
                  <Zap className="size-7" />
                </span>
                <div className="min-w-0">
                  <p className="text-body text-muted-foreground">真实消耗 Tokens</p>
                  <p className="mt-1 font-mono text-display text-foreground">
                    {formatNumber(summary.data?.total_tokens)}
                  </p>
                  <p className="mt-1 text-caption text-muted-foreground">
                    无缓存输入与缓存输入合计 {compactNumber(
                      (summary.data?.input_tokens ?? 0) +
                        (summary.data?.cache_input_tokens ?? 0),
                    )}{" "}
                    prompt tokens
                    {estimatedCost > 0 ? ` · 参考估算 ¥${estimatedCost.toFixed(3)}` : ""}
                    {compactionSaved > 0 ? ` · 压缩约省 ${compactNumber(compactionSaved)}` : ""}
                  </p>
                </div>
              </div>

              <div className="grid grid-cols-2 divide-x divide-border rounded-card border border-border bg-surface-soft px-2 py-3">
                <div className="px-4">
                  <p className="text-caption text-muted-foreground">总请求数</p>
                  <p className="mt-1 flex items-center gap-2 font-mono text-h1 text-foreground">
                    <Activity className="size-4 text-info" />
                    {formatNumber(summary.data?.requests)}
                  </p>
                </div>
                <div className="px-4">
                  <p className="text-caption text-muted-foreground">缓存命中率</p>
                  <p className="mt-1 font-mono text-h1 text-success">
                    {((summary.data?.cache_hit_rate ?? 0) * 100).toFixed(1)}%
                  </p>
                </div>
              </div>
            </div>

            <div className="grid border-t border-border sm:grid-cols-2 xl:grid-cols-4">
              <Metric
                icon={ArrowDownToLine}
                label="输入（无缓存）"
                value={summary.data?.input_tokens}
              />
              <Metric
                icon={Database}
                label="缓存输入"
                value={summary.data?.cache_input_tokens}
              />
              <Metric
                icon={ArrowUpFromLine}
                label="Output"
                value={summary.data?.output_tokens}
                tone="info"
              />
              <Metric
                icon={Sparkles}
                label="总计"
                value={summary.data?.total_tokens}
              />
            </div>

            <div className="border-t border-border px-5 py-4">
              <div className="flex items-center justify-between gap-3">
                <span className="text-caption text-muted-foreground">缓存命中率</span>
                <span className="font-mono text-caption font-medium text-success">
                  {((summary.data?.cache_hit_rate ?? 0) * 100).toFixed(1)}%
                </span>
              </div>
              <Progress
                className="mt-3"
                value={(summary.data?.cache_hit_rate ?? 0) * 100}
                tone="success"
              />
            </div>
          </>
        )}
      </Card>

      <Card className="p-5">
        <div className="flex flex-wrap items-center justify-between gap-3">
          <div>
            <h3 className="text-h2 text-foreground">
              {chartMetric === "cache"
                ? "最近 24 小时 Prefix Cache 命中率 (%)"
                : "最近 24 小时 Token 趋势"}
            </h3>
            <p className="mt-1 text-caption text-muted-foreground">
              {scope ? `用户：${scope}` : isAdmin ? "全部用户" : "当前用户"} · 按小时聚合
            </p>
          </div>
          <Segmented<"tokens" | "cache">
            value={chartMetric}
            onChange={setChartMetric}
            options={[
              { value: "tokens", label: "Token 消耗" },
              { value: "cache", label: "缓存命中率" },
            ]}
          />
        </div>
        <div className="mt-4">
          {trend.isPending ? (
            <LoadingState label="读取趋势" className="py-12" />
          ) : trend.isError ? (
            <ErrorState
              error={trend.error}
              onRetry={() => void trend.refetch()}
              className="py-8"
            />
          ) : trendValues.length > 1 ? (
            <LineChart values={trendValues} labels={trendLabels} height={220} />
          ) : (
            <p className="grid min-h-40 place-items-center text-caption text-muted-foreground">
              暂无趋势数据
            </p>
          )}
        </div>
      </Card>

      {tiers.length > 0 || scopes.length > 0 ? (
        <Collapsible
          title="按档位与单局消耗明细"
          hint={
            tiers.length > 0
              ? `${tiers.length} 个档位${scopes.length > 0 ? ` · 最近 ${scopes.length} 局` : ""}`
              : undefined
          }
        >
          <div className="space-y-4 pt-2">
            {tiers.length > 0 ? (
              <div className="grid gap-3 sm:grid-cols-3">
                {tiers.map((item) => (
                  <div
                    key={item.tier}
                    className="rounded-control border border-border bg-surface-soft px-3.5 py-3"
                  >
                    <p className="text-caption font-medium text-foreground">
                      {tierLabel(item.tier)}
                    </p>
                    <p className="mt-1 font-mono text-body font-medium text-foreground">
                      {compactNumber(item.total_tokens)} tokens
                      <span className="ml-1.5 text-caption text-muted-foreground">
                        ({(item.token_share * 100).toFixed(0)}%)
                      </span>
                    </p>
                    <p className="mt-1 text-[11px] text-muted-foreground">
                      {item.requests} 次 · 缓存 {(item.cache_hit_rate * 100).toFixed(0)}% · 约 ¥
                      {item.estimated_cost_cny.toFixed(3)}
                    </p>
                  </div>
                ))}
              </div>
            ) : null}

            {scopes.length > 0 ? (
              <div className="space-y-1.5">
                <p className="text-caption text-muted-foreground">
                  近期单局累计估算（已脱敏）
                </p>
                <div className="divide-y divide-border rounded-control border border-border bg-surface-soft">
                  {scopes.map((item) => (
                    <div
                      key={item.scope_id}
                      className="flex flex-wrap items-center justify-between gap-2 px-3.5 py-2 text-caption"
                    >
                      <span className="font-mono text-foreground">{item.scope_id}</span>
                      <span className="font-mono text-muted-foreground">
                        {item.requests} 次 · {compactNumber(item.total_tokens)} tok · 缓存{" "}
                        {(item.cache_hit_rate * 100).toFixed(0)}%
                        {item.compaction_saved_tokens > 0
                          ? ` · 省 ${compactNumber(item.compaction_saved_tokens)}`
                          : ""}{" "}
                        · 约 ¥{item.estimated_cost_cny.toFixed(3)}
                      </span>
                    </div>
                  ))}
                </div>
              </div>
            ) : null}
          </div>
        </Collapsible>
      ) : null}

      <Card className="overflow-hidden">
        <div className="flex flex-wrap items-center justify-between gap-3 border-b border-border px-5 py-4">
          <div>
            <h3 className="text-h2 text-foreground">调用记录</h3>
            <p className="mt-1 text-caption text-muted-foreground">
              共 {formatNumber(records.data?.total)} 条
              {records.data && records.data.total > MAX_RECORDS
                ? `，仅展示最近 ${MAX_RECORDS} 条`
                : ""}
            </p>
          </div>
        </div>

        {records.isPending ? (
          <LoadingState label="读取调用记录" className="py-12" />
        ) : records.isError ? (
          <ErrorState
            error={records.error}
            onRetry={() => void records.refetch()}
            className="py-10"
          />
        ) : (
          <>
            <Table className="min-w-[920px] text-body">
              <TableHead>
                <TableRow>
                  <TableHeaderCell className="pl-5">时间</TableHeaderCell>
                  {isAdmin ? <TableHeaderCell>用户</TableHeaderCell> : null}
                  <TableHeaderCell>来源</TableHeaderCell>
                  <TableHeaderCell>模型</TableHeaderCell>
                  <TableHeaderCell className="text-right">
                    输入（无缓存）
                  </TableHeaderCell>
                  <TableHeaderCell className="text-right">缓存输入</TableHeaderCell>
                  <TableHeaderCell className="text-right">输出</TableHeaderCell>
                  <TableHeaderCell className="text-right">总计</TableHeaderCell>
                  <TableHeaderCell className="text-right">耗时</TableHeaderCell>
                  <TableHeaderCell className="pr-5">状态</TableHeaderCell>
                </TableRow>
              </TableHead>
              <TableBody>
                {records.data?.items.length ? (
                  records.data.items.map((record) => (
                    <TableRow key={record.call_id}>
                      <TableCell className="pl-5 whitespace-nowrap text-muted-foreground">
                        {formatDateTime(record.timestamp)}
                      </TableCell>
                      {isAdmin ? (
                        <TableCell className="whitespace-nowrap font-mono text-foreground">
                          {record.username || "未归属"}
                        </TableCell>
                      ) : null}
                      <TableCell className="whitespace-nowrap text-foreground">
                        {sourceLabel(record)}
                      </TableCell>
                      <TableCell className="max-w-[15rem] truncate font-mono text-foreground">
                        {record.model || "--"}
                      </TableCell>
                      <TableCell className="text-right font-mono text-foreground">
                        {formatNumber(record.input_tokens)}
                      </TableCell>
                      <TableCell className="text-right font-mono text-foreground">
                        {formatNumber(record.cache_input_tokens)}
                      </TableCell>
                      <TableCell className="text-right font-mono text-foreground">
                        {formatNumber(record.output_tokens)}
                      </TableCell>
                      <TableCell className="text-right font-mono font-medium text-foreground">
                        {formatNumber(record.total_tokens)}
                      </TableCell>
                      <TableCell className="text-right font-mono text-muted-foreground">
                        {durationLabel(record.latency_ms)}
                      </TableCell>
                      <TableCell className="pr-5">
                        <Badge variant={record.status === "success" ? "success" : "danger"}>
                          {statusLabel(record)}
                        </Badge>
                      </TableCell>
                    </TableRow>
                  ))
                ) : (
                  <TableRow>
                    <TableCell
                      colSpan={isAdmin ? 10 : 9}
                      className="py-12 text-center text-muted-foreground"
                    >
                      还没有调用记录
                    </TableCell>
                  </TableRow>
                )}
              </TableBody>
            </Table>

            <div className="flex flex-wrap items-center justify-between gap-3 border-t border-border px-5 py-4">
              <p className="text-caption text-muted-foreground">
                {visibleTotal
                  ? `显示第 ${(page - 1) * PAGE_SIZE + 1} 到 ${Math.min(
                      page * PAGE_SIZE,
                      visibleTotal,
                    )} 条，共 ${visibleTotal} 条`
                  : "暂无记录"}
              </p>
              <div className="flex flex-wrap items-center gap-1.5">
                <Button
                  variant="outline"
                  size="icon-sm"
                  disabled={page <= 1}
                  onClick={() => setPage((value) => Math.max(1, value - 1))}
                  aria-label="上一页"
                >
                  <ChevronLeft className="size-4" />
                </Button>
                {pageItems(page, pageCount).map((item, index) =>
                  item === "ellipsis" ? (
                    <span
                      key={`ellipsis-${index}`}
                      className="grid size-8 place-items-center text-caption text-muted-foreground"
                    >
                      ...
                    </span>
                  ) : (
                    <button
                      key={item}
                      type="button"
                      onClick={() => setPage(item)}
                      aria-current={item === page ? "page" : undefined}
                      className={cn(
                        "grid size-8 place-items-center rounded-control border text-caption transition-colors",
                        item === page
                          ? "border-primary bg-primary text-primary-foreground"
                          : "border-border bg-surface-soft text-foreground hover:bg-muted",
                      )}
                    >
                      {item}
                    </button>
                  ),
                )}
                <Button
                  variant="outline"
                  size="icon-sm"
                  disabled={page >= pageCount}
                  onClick={() => setPage((value) => Math.min(pageCount, value + 1))}
                  aria-label="下一页"
                >
                  <ChevronRight className="size-4" />
                </Button>
                <form
                  className="ml-1 flex items-center gap-1.5"
                  onSubmit={(event) => {
                    event.preventDefault()
                    const next = Number.parseInt(jumpPage, 10)
                    if (Number.isFinite(next)) {
                      setPage(Math.min(pageCount, Math.max(1, next)))
                      setJumpPage("")
                    }
                  }}
                >
                  <input
                    aria-label="跳转页码"
                    inputMode="numeric"
                    value={jumpPage}
                    onChange={(event) => setJumpPage(event.target.value)}
                    placeholder="页码"
                    className="h-8 w-16 rounded-control border border-border bg-surface-soft px-2 text-center font-mono text-caption text-foreground outline-none focus-visible:ring-2 focus-visible:ring-ring/50"
                  />
                  <Button type="submit" variant="outline" size="sm">
                    跳转
                  </Button>
                </form>
              </div>
            </div>
          </>
        )}
      </Card>
    </div>
  )
}

function Metric({
  icon: Icon,
  label,
  value,
  tone = "neutral",
}: {
  icon: React.ComponentType<{ className?: string }>
  label: string
  value: number | string | null | undefined
  tone?: "neutral" | "info"
}) {
  return (
    <div className="border-b border-border px-5 py-5 last:border-b-0 sm:border-r xl:border-b-0">
      <p className="flex items-center gap-2 text-body text-muted-foreground">
        <Icon className={cn("size-4", tone === "info" ? "text-info" : "text-muted-foreground")} />
        {label}
      </p>
      <p className="mt-2 font-mono text-h1 text-foreground">
        {typeof value === "number" ? formatNumber(value) : value ?? "--"}
      </p>
    </div>
  )
}
