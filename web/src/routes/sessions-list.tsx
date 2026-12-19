import {
  Ellipsis,
  FolderOpen,
  Play,
  Plus,
  RefreshCw,
  Search,
  Trash2,
} from "lucide-react"
import { useMemo, useState } from "react"
import { Link } from "react-router-dom"
import { toast } from "sonner"

import { EmptyState, ErrorState, LoadingRows } from "@/components/common/states"
import { ScriptCover } from "@/components/common/script-cover"
import { Badge } from "@/components/ui/badge"
import { Button } from "@/components/ui/button"
import { Card } from "@/components/ui/card"
import { Dialog, DialogContent, DialogDescription, DialogFooter, DialogHeader, DialogTitle } from "@/components/ui/dialog"
import { Input } from "@/components/ui/input"
import { Menu, MenuItem, MenuSeparator } from "@/components/ui/menu"
import { Progress } from "@/components/ui/progress"
import { Segmented } from "@/components/ui/segmented"
import type { ScriptSummary, SessionSummary } from "@/lib/api-types"
import { forgetSession } from "@/lib/current-session"
import { formatRelative } from "@/lib/format"
import {
  describeError,
  useDeleteSession,
  useHealth,
  useSessionBootstraps,
  useSessions,
  useScripts,
} from "@/lib/queries"
import { useTurnStore } from "@/lib/turn-store"

type Filter = "all" | "active" | "done"
type Sort = "recent" | "created"

type Status = "not-started" | "active" | "done"

const STATUS_META: Record<Status, { label: string; variant: "neutral" | "success" | "primary" }> = {
  "not-started": { label: "未开局", variant: "neutral" },
  active: { label: "进行中", variant: "success" },
  done: { label: "已完成", variant: "primary" },
}

function statusOf(session: SessionSummary, maxAct: number | undefined): Status {
  if (!session.started) return "not-started"
  if (maxAct !== undefined && maxAct > 0 && session.current_act >= maxAct) return "done"
  return "active"
}

function SessionCard({
  session,
  script,
  maxAct,
  onDelete,
  deleting,
}: {
  session: SessionSummary
  script: ScriptSummary | undefined
  maxAct: number | undefined
  onDelete: (session: SessionSummary) => void
  deleting: boolean
}) {
  const status = statusOf(session, maxAct)
  const meta = STATUS_META[status]
  const total = maxAct !== undefined ? maxAct + 1 : undefined
  const done = session.started ? session.current_act + 1 : 0
  const percent = total ? Math.round((done / total) * 100) : 0
  const continueTo = session.started
    ? `/sessions/${session.session_id}/host`
    : `/sessions/${session.session_id}/start`

  return (
    <Card className="flex flex-col overflow-visible transition-colors duration-[180ms] hover:border-accent/40">
      <ScriptCover
        name={script?.name ?? session.script_root}
        coverUrl={script?.cover_url}
        className="rounded-t-card"
      />
      <div className="flex flex-1 flex-col gap-4 p-5">
        <div className="flex items-start justify-between gap-3">
          <div className="min-w-0">
            <h2 className="truncate text-h2 text-card-foreground">
              《{script?.name ?? session.script_root}》
            </h2>
            <p className="mt-0.5 text-caption text-muted-foreground">
              会话 {session.session_id.slice(0, 8)}
            </p>
          </div>
          <Badge variant={meta.variant}>{meta.label}</Badge>
        </div>

        <div>
          <div className="flex items-center justify-between text-caption text-muted-foreground">
            <span>
              进度 {session.started ? `${done}/${total ?? "?"}` : "未开局"}
              {total ? " 章" : ""}
            </span>
            <span className="font-mono">{total ? `${percent}%` : "—"}</span>
          </div>
          <Progress
            className="mt-2"
            value={done}
            max={Math.max(total ?? 1, 1)}
            tone={status === "done" ? "success" : "primary"}
          />
        </div>

        <div className="mt-auto flex items-center justify-between gap-2 border-t border-border pt-3">
          <span className="text-caption text-muted-foreground">
            {formatRelative(session.last_seen_at)}活跃
          </span>
          <div className="flex items-center gap-1.5">
            <Button asChild variant="primary" size="sm">
              <Link to={continueTo}>
                <Play className="size-3.5" />
                {session.started ? "继续对局" : "选择角色"}
              </Link>
            </Button>
            <Menu
              trigger={
                <Button variant="ghost" size="icon-sm" aria-label="更多操作">
                  <Ellipsis className="size-3.5" />
                </Button>
              }
            >
              <MenuItem disabled>重命名（即将开放）</MenuItem>
              <MenuSeparator />
              <MenuItem
                destructive
                icon={Trash2}
                disabled={deleting}
                onClick={() => onDelete(session)}
              >
                删除对局
              </MenuItem>
            </Menu>
          </div>
        </div>
      </div>
    </Card>
  )
}

export function SessionsListRoute() {
  const sessions = useSessions()
  const scripts = useScripts()
  const health = useHealth()
  const deleteSession = useDeleteSession()

  const [pendingDelete, setPendingDelete] = useState<SessionSummary | null>(null)
  const [filter, setFilter] = useState<Filter>("all")
  const [sort, setSort] = useState<Sort>("recent")
  const [keyword, setKeyword] = useState("")

  const items = useMemo(() => sessions.data ?? [], [sessions.data])
  const scriptByRoot = useMemo(
    () => new Map((scripts.data ?? []).map((script) => [script.script_root, script])),
    [scripts.data],
  )
  const bootstraps = useSessionBootstraps(items.map((item) => item.session_id))
  const maxActs = useMemo(() => {
    const map = new Map<string, number>()
    items.forEach((item, index) => {
      const data = bootstraps[index]?.data
      if (data) map.set(item.session_id, data.max_act)
    })
    return map
  }, [items, bootstraps])

  const visible = useMemo(() => {
    const search = keyword.trim().toLowerCase()
    const filtered = items.filter((item) => {
      const status = statusOf(item, maxActs.get(item.session_id))
      if (filter === "active" && status !== "active") return false
      if (filter === "done" && status !== "done") return false
      if (!search) return true
      return (
        item.script_root.toLowerCase().includes(search) ||
        scriptByRoot.get(item.script_root)?.name.toLowerCase().includes(search) ||
        item.session_id.toLowerCase().includes(search)
      )
    })
    return filtered.sort((a, b) =>
      sort === "recent"
        ? b.last_seen_at - a.last_seen_at
        : b.created_at - a.created_at,
    )
  }, [items, maxActs, filter, keyword, sort, scriptByRoot])

  const handleDelete = () => {
    if (!pendingDelete) return
    const sid = pendingDelete.session_id
    deleteSession.mutate(sid, {
      onSuccess: () => {
        useTurnStore.getState().dropSession(sid)
        forgetSession(sid)
        toast.success("对局已删除")
        setPendingDelete(null)
      },
      onError: (error) => {
        const copy = describeError(error)
        toast.error(copy.title, { description: copy.description })
      },
    })
  }

  return (
    <div className="mx-auto flex w-full max-w-[1440px] flex-col px-4 py-7 lg:px-8">
      <header className="flex flex-wrap items-end justify-between gap-4">
        <div>
          <h1 className="text-display text-foreground">我的对局</h1>
          <p className="mt-1 text-caption text-muted-foreground">
            每个对局都是独立的一次完整游戏，进度、线索解锁和笔记互不影响。
          </p>
        </div>
        <div className="flex items-center gap-2">
          <Button
            variant="secondary"
            size="sm"
            onClick={() => void sessions.refetch()}
            disabled={sessions.isFetching}
          >
            <RefreshCw className={sessions.isFetching ? "size-3.5 animate-spin" : "size-3.5"} />
            刷新
          </Button>
          <Button asChild variant="primary" size="sm">
            <Link to="/dashboard">
              <Plus className="size-4" />
              新建对局
            </Link>
          </Button>
        </div>
      </header>

      <div className="mt-6 flex flex-wrap items-center gap-3">
        <Segmented<Filter>
          value={filter}
          onChange={setFilter}
          options={[
            { value: "all", label: "全部" },
            { value: "active", label: "进行中" },
            { value: "done", label: "已完成" },
          ]}
        />
        <div className="ml-auto flex flex-wrap items-center gap-2">
          <div className="relative">
            <Search className="pointer-events-none absolute top-1/2 left-3 size-3.5 -translate-y-1/2 text-muted-foreground" />
            <Input
              value={keyword}
              onChange={(event) => setKeyword(event.target.value)}
              placeholder="搜索对局、剧本…"
              className="h-10 w-56 pl-9"
            />
          </div>
          <Menu
            align="end"
            trigger={
              <Button variant="secondary" size="md">
                {sort === "recent" ? "按最近活跃排序" : "按创建时间排序"}
              </Button>
            }
          >
            <MenuItem onClick={() => setSort("recent")}>按最近活跃排序</MenuItem>
            <MenuItem onClick={() => setSort("created")}>按创建时间排序</MenuItem>
          </Menu>
        </div>
      </div>

      <div className="mt-5">
        {sessions.isPending ? (
          <LoadingRows rows={4} className="md:grid md:grid-cols-2 md:gap-4 md:space-y-0 xl:grid-cols-3 2xl:grid-cols-4" />
        ) : sessions.isError ? (
          <ErrorState error={sessions.error} onRetry={() => void sessions.refetch()} />
        ) : items.length === 0 ? (
          <EmptyState
            icon={FolderOpen}
            title="还没有对局记录"
            description="去 Dashboard 选择一个已有剧本，再挑选角色开始游戏。"
            action={
              <Button asChild variant="primary" size="sm">
                <Link to="/dashboard">
                  <Plus className="size-4" />
                  选择剧本开启首局
                </Link>
              </Button>
            }
          />
        ) : visible.length === 0 ? (
          <EmptyState
            icon={Search}
            title="没有匹配的对局"
            description="换个关键词，或把筛选切回「全部」。"
          />
        ) : (
          <div className="grid gap-4 md:grid-cols-2 xl:grid-cols-3 2xl:grid-cols-4">
            {visible.map((session) => (
              <SessionCard
                key={session.session_id}
                session={session}
                script={scriptByRoot.get(session.script_root)}
                maxAct={maxActs.get(session.session_id)}
                onDelete={setPendingDelete}
                deleting={
                  deleteSession.isPending && deleteSession.variables === session.session_id
                }
              />
            ))}
          </div>
        )}
      </div>

      <footer className="mt-8 flex flex-wrap items-center justify-between gap-2 border-t border-border pt-4 text-caption text-muted-foreground">
        <span>© 2025 juben-agent 剧本杀主持人助手</span>
        <span className="inline-flex items-center gap-2">
          <span
            className={
              !health.isSuccess ||
              health.data?.api_status === "auth_error" ||
              health.data?.api_status === "quota_error" ||
              health.data?.api_status === "error"
                ? "size-1.5 rounded-full bg-danger"
                : !health.data?.api_configured
                  ? "size-1.5 rounded-full bg-warning"
                  : "size-1.5 rounded-full bg-success"
            }
          />
          {!health.isSuccess
            ? "AI 引擎未连接"
            : !health.data?.api_configured
              ? "AI 引擎未配置 API"
              : health.data?.api_status === "auth_error"
                ? "API Key 失效"
                : health.data?.api_status === "quota_error"
                  ? "API 额度不足"
                  : health.data?.api_status === "error"
                    ? "API 连接异常"
                    : health.data?.api_status === "ok"
                      ? "AI 引擎连接正常"
                      : "AI 引擎已配置（未验证）"}
        </span>
      </footer>

      <Dialog
        open={Boolean(pendingDelete)}
        onOpenChange={(open) => (open ? undefined : setPendingDelete(null))}
      >
        <DialogContent>
          <DialogHeader>
            <DialogTitle>删除这个对局？</DialogTitle>
            <DialogDescription>
              会话 {pendingDelete?.session_id} 的进度与笔记会一起消失，无法恢复。
            </DialogDescription>
          </DialogHeader>
          <DialogFooter>
            <Button variant="ghost" size="sm" onClick={() => setPendingDelete(null)}>
              取消
            </Button>
            <Button
              variant="danger"
              size="sm"
              loading={deleteSession.isPending}
              onClick={handleDelete}
            >
              确认删除
            </Button>
          </DialogFooter>
        </DialogContent>
      </Dialog>
    </div>
  )
}
