import { ArrowLeft, Check, Info, Loader2, Play, ShieldAlert, UserRound } from "lucide-react"
import { useEffect, useState } from "react"
import { Link, useNavigate, useParams } from "react-router-dom"
import { toast } from "sonner"

import { EmptyState, ErrorState, InlineNotice, LoadingRows } from "@/components/common/states"
import { Avatar } from "@/components/ui/avatar"
import { Badge } from "@/components/ui/badge"
import { Button } from "@/components/ui/button"
import {
  Dialog,
  DialogContent,
  DialogDescription,
  DialogFooter,
  DialogHeader,
  DialogTitle,
} from "@/components/ui/dialog"
import { Progress } from "@/components/ui/progress"
import { Switch } from "@/components/ui/switch"
import {
  describeError,
  useBootstrap,
  useConfigStatus,
  usePersonas,
  useScriptName,
  useSession,
  useStartSession,
} from "@/lib/queries"
import { cn } from "@/lib/utils"

const STEPS = ["选择剧本", "选择角色", "确认开局"]

/**
 * 开局向导（设计稿 P2）。
 *
 * 后端只支持 1 个真人玩家（`POST /start {human_pid}`），所以「AI / 玩家」开关是
 * 互斥的单选：把某个角色切成「玩家本人」，其余自动回到「AI 托管」。
 */
export function SessionStartRoute() {
  const { sid = "" } = useParams()
  const navigate = useNavigate()
  const bootstrap = useBootstrap(sid)
  const scriptName = useScriptName(bootstrap.data?.script_root)
  const session = useSession(sid)
  const configStatus = useConfigStatus()
  const personas = usePersonas()
  const startSession = useStartSession(sid)

  const players = bootstrap.data?.players ?? []
  const personaList = personas.data ?? []
  const alreadyStarted = Boolean(bootstrap.data?.started)
  const currentPid = bootstrap.data?.human_player_id ?? null
  const modelUnavailable = alreadyStarted
    ? session.data?.agent_ready === false
    : configStatus.data?.configured === false

  const [selected, setSelected] = useState<number | null>(null)
  const [personaMap, setPersonaMap] = useState<Record<number, string>>({})
  const [confirmSwitch, setConfirmSwitch] = useState<number | null>(null)
  const [initializing, setInitializing] = useState(false)
  const [progress, setProgress] = useState(0)

  useEffect(() => {
    if (currentPid != null) setSelected(currentPid)
  }, [currentPid])

  useEffect(() => {
    if (!initializing) return
    const timer = window.setInterval(() => {
      setProgress((value) =>
        value >= 92 ? value : value + Math.max(1, Math.round((92 - value) / 8)),
      )
    }, 180)
    return () => window.clearInterval(timer)
  }, [initializing])

  const selectedName = players.find((player) => player.pid === selected)?.name ?? "该角色"

  const doStart = (pid: number) => {
    setInitializing(true)
    setProgress(6)
    const aiPersonasPayload: Record<string, string> = {}
    for (const player of players) {
      if (player.pid === pid) continue
      const chosen = personaMap[player.pid]
      if (chosen && chosen !== "auto") {
        aiPersonasPayload[String(player.pid)] = chosen
      }
    }
    startSession.mutate(
      {
        human_pid: pid,
        ai_personas: Object.keys(aiPersonasPayload).length > 0 ? aiPersonasPayload : null,
      },
      {
      onSuccess: (result) => {
        setProgress(100)
        toast.success(`已选择角色：${selectedName}`, {
          description: result.agent_ready
            ? "AI 主持人已就绪，正在进入主持人对局界面。"
            : "模型客户端未就绪，请到「设置」检查 API 配置。",
        })
        window.setTimeout(() => navigate(`/sessions/${sid}/host`), 320)
      },
      onError: (error) => {
        setInitializing(false)
        setProgress(0)
        const copy = describeError(error)
        toast.error(copy.title, { description: copy.description })
      },
    })
  }

  const onConfirm = () => {
    if (selected == null) return
    if (alreadyStarted && selected === currentPid) return
    if (alreadyStarted) {
      setConfirmSwitch(selected)
      return
    }
    doStart(selected)
  }

  const onToggleRole = (pid: number, next: boolean) => {
    if (!next) return // 至少要有一个人扮演真人角色
    setSelected(pid)
  }

  return (
    <div className="mx-auto flex w-full max-w-[1100px] flex-col px-4 py-7 lg:px-8">
      <header className="flex flex-wrap items-start justify-between gap-4">
        <div>
          <h1 className="text-display text-foreground">配置新对局</h1>
          <p className="mt-1 text-caption text-muted-foreground">
            你将扮演其中一个角色，其余角色由 AI 玩家扮演，全程由一位 AI 主持人引导。
          </p>
        </div>
        {bootstrap.data ? (
          <p className="text-caption text-muted-foreground">
            《{scriptName || bootstrap.data.script_root}》 · {bootstrap.data.max_act + 1} 章 /{" "}
            {players.length} 角色
          </p>
        ) : null}
      </header>

      <ol className="mt-5 flex flex-wrap items-center gap-2 text-caption">
        {STEPS.map((label, index) => {
          const active = index === 1
          const done = index === 0
          return (
            <li key={label} className="flex items-center gap-2">
              {index > 0 ? <span className="text-muted-foreground/50">›</span> : null}
              <span
                className={cn(
                  "inline-flex items-center gap-1.5 rounded-full border px-2.5 py-1",
                  active
                    ? "border-primary/45 bg-primary/12 text-accent"
                    : done
                      ? "border-border bg-surface-soft text-muted-foreground"
                      : "border-border bg-transparent text-muted-foreground/60",
                )}
              >
                <span className="font-mono">{index + 1}</span>
                {label}
              </span>
            </li>
          )
        })}
      </ol>

      <div className="mt-6">
        {bootstrap.isPending ? (
          <LoadingRows rows={2} className="md:grid md:grid-cols-2 md:gap-4 md:space-y-0 xl:grid-cols-3" />
        ) : bootstrap.isError ? (
          <ErrorState error={bootstrap.error} onRetry={() => void bootstrap.refetch()} />
        ) : players.length === 0 ? (
          <EmptyState
            icon={UserRound}
            title="剧本里没有可选角色"
            description="这个剧本目录下没有解析到角色文件，请检查剧本目录结构。"
          />
        ) : (
          <>
            <h2 className="text-h2 text-foreground">请分配各个角色的扮演者（AI / 玩家）</h2>

            {alreadyStarted ? (
              <InlineNotice tone="info" className="mt-3">
                本局已经开始，你当前扮演
                <span className="mx-1 font-medium text-foreground">
                  {players.find((player) => player.pid === currentPid)?.name ??
                    `角色 ${currentPid}`}
                </span>
                。重新选择会重置进度。
              </InlineNotice>
            ) : null}

            <div className="mt-4 grid gap-3 sm:grid-cols-2 xl:grid-cols-3">
              {players.map((player) => {
                const isHuman = selected === player.pid
                const isCurrent = currentPid === player.pid
                return (
                  <button
                    key={player.pid}
                    type="button"
                    onClick={() => setSelected(player.pid)}
                    aria-pressed={isHuman}
                    className={cn(
                      "flex flex-col gap-3 rounded-card border bg-card p-4 text-left transition-[border-color,background-color,box-shadow] duration-[180ms] ease-out-soft",
                      isHuman
                        ? "border-primary bg-primary/8 shadow-[0_0_0_1px_var(--primary)]"
                        : "border-border hover:border-accent/45 hover:bg-surface-soft",
                    )}
                  >
                    <div className="flex items-start gap-3">
                      <Avatar name={player.name} kind={isHuman ? "human" : "player"} size="lg" />
                      <div className="min-w-0 flex-1">
                        <p className="truncate text-body font-medium text-foreground">
                          {player.name}
                        </p>
                        <p className="font-mono text-caption text-muted-foreground">
                          pid {player.pid}
                        </p>
                      </div>
                      {isCurrent ? <Badge variant="primary">当前</Badge> : null}
                    </div>

                    <div
                      className="mt-auto flex flex-col gap-2.5 border-t border-border pt-3"
                      onClick={(event) => event.stopPropagation()}
                    >
                      <div className="flex items-center justify-between gap-2">
                        <span className="inline-flex items-center gap-1.5 text-caption text-muted-foreground">
                          {isHuman ? (
                            <>
                              <Check className="size-3.5" />
                              玩家本人扮演
                            </>
                          ) : (
                            "AI Agent 托管中"
                          )}
                        </span>
                        <Switch
                          checked={isHuman}
                          onCheckedChange={(next) => onToggleRole(player.pid, next)}
                          aria-label={`${player.name} 由玩家还是 AI 扮演`}
                        />
                      </div>
                      {!isHuman && personaList.length > 0 ? (
                        <label className="flex items-center justify-between gap-2 text-caption text-muted-foreground">
                          <span className="shrink-0">玩家风格</span>
                          <select
                            aria-label={`${player.name} AI 玩家风格`}
                            value={personaMap[player.pid] ?? "auto"}
                            onChange={(event) =>
                              setPersonaMap((prev) => ({
                                ...prev,
                                [player.pid]: event.target.value,
                              }))
                            }
                            className="h-7 min-w-0 flex-1 rounded-control border border-border bg-surface-soft px-2 text-caption text-foreground focus:border-primary focus:outline-none"
                          >
                            <option value="auto">自动分配（推荐）</option>
                            {personaList.map((tag) => (
                              <option key={tag.id} value={tag.id} title={tag.summary}>
                                {tag.label}
                              </option>
                            ))}
                            <option value="none">不加风格标签</option>
                          </select>
                        </label>
                      ) : null}
                    </div>
                  </button>
                )
              })}
            </div>

            <div className="mt-5 flex items-start gap-3 rounded-card border border-border bg-card p-4">
              <ShieldAlert className="mt-0.5 size-4 shrink-0 text-muted-foreground" />
              <div className="min-w-0">
                <p className="text-body text-foreground">
                  开局后只能看到你角色的剧本，且章节需随进度解锁。
                </p>
                <p className="mt-0.5 text-caption text-muted-foreground">
                  防剧透是硬约束：未解锁章节不会返回正文，也不会显示标题。
                </p>
              </div>
            </div>

            {modelUnavailable ? (
              <InlineNotice tone="warning" title="模型客户端未就绪" className="mt-3">
                <span className="inline-flex items-center gap-1.5">
                  <Info className="size-3.5" />
                  后端没有读到可用的 API Key / 模型名 / Base URL。到「设置」保存后这一局会自动就绪，不用重新开局。
                </span>
              </InlineNotice>
            ) : null}
          </>
        )}
      </div>

      <div className="sticky bottom-0 mt-6 flex items-center justify-between gap-3 border-t border-border bg-background/90 py-4 backdrop-blur">
        <Button asChild variant="ghost" size="sm">
          <Link to="/dashboard">
            <ArrowLeft className="size-3.5" />
            上一步
          </Link>
        </Button>
        <Button
          variant="primary"
          size="md"
          disabled={selected == null || (alreadyStarted && selected === currentPid)}
          loading={startSession.isPending}
          onClick={onConfirm}
        >
          <Play className="size-4" />
          {alreadyStarted && selected === currentPid
            ? "已开局"
            : alreadyStarted
              ? "重置并切换角色"
              : "确认开局"}
        </Button>
      </div>

      <Dialog
        open={confirmSwitch != null}
        onOpenChange={(open) => (open ? undefined : setConfirmSwitch(null))}
      >
        <DialogContent>
          <DialogHeader>
            <DialogTitle>重置这局并切换角色？</DialogTitle>
            <DialogDescription>
              这局已经进行到第 {session.data?.current_act ?? 0} 章。切换角色会清空当前进度与讨论记录。
            </DialogDescription>
          </DialogHeader>
          <DialogFooter>
            <Button variant="ghost" size="sm" onClick={() => setConfirmSwitch(null)}>
              取消
            </Button>
            <Button
              variant="danger"
              size="sm"
              onClick={() => {
                const pid = confirmSwitch
                setConfirmSwitch(null)
                if (pid != null) doStart(pid)
              }}
            >
              确认重置
            </Button>
          </DialogFooter>
        </DialogContent>
      </Dialog>

      {initializing ? (
        <div className="fixed inset-0 z-50 grid place-items-center bg-black/60 backdrop-blur-[2px]">
          <div className="w-[min(100vw-2rem,26rem)] rounded-overlay border border-border bg-popover p-7 text-center shadow-overlay">
            <Loader2 className="mx-auto size-7 animate-spin text-primary" />
            <h2 className="mt-4 text-h1 text-popover-foreground">正在初始化对局…</h2>
            <p className="mt-1 text-caption text-muted-foreground">
              AI 正在构建本场故事线及线索库
            </p>
            <div className="mt-5 text-left">
              <div className="mb-1.5 flex items-center justify-between text-caption text-muted-foreground">
                <span>进度</span>
                <span className="font-mono">{progress}%</span>
              </div>
              <Progress value={progress} />
            </div>
          </div>
        </div>
      ) : null}
    </div>
  )
}
