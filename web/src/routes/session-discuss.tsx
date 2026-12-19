import { Check, ChevronDown, ChevronUp, MessagesSquare, Radio, Wand2 } from "lucide-react"
import { useEffect, useMemo, useState } from "react"
import { Link, useParams } from "react-router-dom"
import { toast } from "sonner"

import { ChatComposer, ChatMessageList } from "@/components/common/chat"
import { EmptyState, ErrorState, InlineNotice, LoadingState } from "@/components/common/states"
import { Badge } from "@/components/ui/badge"
import { Button } from "@/components/ui/button"
import type { DiscussTurnRequest } from "@/lib/api-types"
import { useCollapsed } from "@/lib/collapse"
import { sessionDraftKey, useDraft } from "@/lib/draft-store"
import {
  describeError,
  useCompressSessionContext,
  useSession,
  useUndoSessionContext,
} from "@/lib/queries"
import { useTurnStore } from "@/lib/turn-store"
import { mergeMessages, useTurnStream } from "@/lib/use-turn-stream"
import {
  SLASH_COMMANDS,
  invalidCommandCopy,
  parseSlashInput,
} from "@/lib/slash-commands"
import { cn } from "@/lib/utils"
import { sessionChatViewKey, useViewStateStore } from "@/lib/view-state-store"

type Target = "none" | "auto" | "all" | number

const DISCUSS_STREAM_PATH = (sid: string) => `/sessions/${sid}/turns/discuss/stream`

export function SessionDiscussRoute() {
  const { sid = "" } = useParams()
  const session = useSession(sid)
  const {
    value: draft,
    setValue: setDraft,
  } = useDraft(sessionDraftKey(sid, "discuss"))
  const [target, setTarget] = useState<Target>("none")
  const [scrollSignal, setScrollSignal] = useState(0)
  const setLastChatTab = useViewStateStore((s) => s.setLastChatTab)
  useEffect(() => {
    if (sid) setLastChatTab(sid, "discuss")
  }, [sid, setLastChatTab])

  const turn = useTurnStream(sid)
  const compactContext = useCompressSessionContext(sid)
  const undoContext = useUndoSessionContext(sid)
  const header = useCollapsed("discuss-header")
  const composer = useCollapsed("discuss-composer")
  const state = session.data
  const playerNames = state?.player_names ?? {}
  const humanPid = state?.human_player_id

  const participants = useMemo(() => {
    if (!state) return []
    return Object.entries(state.player_names)
      .map(([pid, name]) => ({
        pid: Number(pid),
        name,
        isHuman: Number(pid) === state.human_player_id,
      }))
      .sort((a, b) => a.pid - b.pid)
  }, [state])

  const aiParticipants = useMemo(
    () => participants.filter((item) => !item.isHuman),
    [participants],
  )
  const messages = useMemo(
    () => mergeMessages(state?.discuss_messages ?? [], turn.liveMessages),
    [state?.discuss_messages, turn.liveMessages],
  )

  const streaming = turn.status === "streaming"
  const compacting = compactContext.isPending || undoContext.isPending
  const canSend = draft.trim().length > 0 || target !== "none"
  const aiCount = aiParticipants.length

  const handleCompactionCommand = (content: string): boolean => {
    const parsed = parseSlashInput(content)
    if (parsed.kind === "text") return false
    if (parsed.kind === "unknown") {
      // 指令无效：保留草稿，让用户自己改，绝不发给模型
      const copy = invalidCommandCopy(parsed.text)
      toast.error(copy.title, { description: copy.description })
      return true
    }
    if (streaming || compacting) {
      toast.warning("当前回合尚未结束，请稍后再执行压缩命令。")
      return true
    }
    const command = parsed.id === "compact" ? compactContext : undoContext
    command.mutate("players", {
      onSuccess: (result) => {
        setDraft("")
        const skipped = result.skipped_actors.length
        const suffix = skipped ? `，跳过 ${skipped} 个未压缩角色` : ""
        toast.success(
          parsed.id === "compact"
            ? `已压缩 ${result.count} 个 AI 玩家上下文${suffix}`
            : `已撤销 ${result.count} 个 AI 玩家的上下文压缩${suffix}`,
        )
      },
      onError: (error) => {
        const copy = describeError(error)
        toast.error(copy.title, { description: copy.description })
      },
    })
    return true
  }

  const handleSend = () => {
    const content = draft.trim()
    if (!content && target === "none") return
    if (content && handleCompactionCommand(content)) return

    const payload: DiscussTurnRequest = { content }
    if (target === "auto") {
      payload.mode = "auto"
      payload.max_speakers = 2
    } else if (target === "all") {
      payload.mode = "all"
      payload.ai_replies = Math.min(aiCount, 8)
    } else if (typeof target === "number") {
      payload.mode = "single"
      payload.player_id = target
    }

    const originalDraft = draft
    setDraft("")
    setScrollSignal((n) => n + 1)
    void turn.send(DISCUSS_STREAM_PATH(sid), payload).then(() => {
      if (useTurnStore.getState().tracks[sid]?.error) setDraft(originalDraft)
    })
  }

  const hasNotice =
    Boolean(state && !state.started) ||
    Boolean(state && state.started && !state.agent_ready) ||
    Boolean(turn.error)

  const playerChips =
    aiParticipants.length === 0 ? (
      <span className="text-caption text-muted-foreground">—</span>
    ) : (
      aiParticipants.map((player) => {
        const active = target === player.pid
        return (
          <button
            key={player.pid}
            type="button"
            aria-pressed={active}
            onClick={() => setTarget(active ? "none" : player.pid)}
            className={cn(
              "inline-flex max-w-36 items-center gap-1.5 truncate rounded-full border px-2.5 py-1 transition-colors duration-[180ms]",
              active
                ? "border-primary bg-primary font-medium text-primary-foreground shadow-sm ring-2 ring-primary/35"
                : "border-border bg-surface-soft text-muted-foreground hover:border-accent/45 hover:text-foreground",
            )}
          >
            {active ? <Check className="size-3.5 shrink-0" /> : null}
            <span className="min-w-0 truncate">{player.name}</span>
          </button>
        )
      })
    )

  return (
    <div className="flex h-full min-h-0 w-full flex-col">
      {header.open ? (
        <header className="shrink-0 border-b border-border px-6 py-4 lg:px-8">
          <div className="flex flex-wrap items-start justify-between gap-3">
            <div className="min-w-0">
              <h1 className="text-h1 text-foreground">玩家讨论区</h1>
              <p className="mt-0.5 text-caption text-muted-foreground">
                你和 AI 玩家之间的自由讨论。这里不推进章节，适合对时间线、动机做交叉盘问。
              </p>
            </div>
            <div className="flex items-center gap-2">
              <Badge variant={streaming ? "success" : "neutral"}>
                {streaming ? "发言中" : `${messages.length} 条发言`}
              </Badge>
              <Button
                variant="ghost"
                size="icon-sm"
                aria-label="向上折叠标题栏"
                onClick={header.toggle}
              >
                <ChevronUp className="size-3.5" />
              </Button>
            </div>
          </div>

        </header>
      ) : (
        <header className="shrink-0 border-b border-border px-6 py-2 lg:px-8">
          <div className="flex items-center gap-2">
            <span className="min-w-0 truncate text-caption text-muted-foreground">
              玩家讨论区 · {streaming ? "发言中" : `${messages.length} 条发言`}
            </span>
            <Button
              variant="ghost"
              size="icon-sm"
              className="ml-auto"
              aria-label="展开标题栏"
              onClick={header.toggle}
            >
              <ChevronDown className="size-3.5" />
            </Button>
          </div>
        </header>
      )}

      {hasNotice ? (
        <div className="shrink-0 space-y-3 px-6 pt-4 lg:px-8">
          {state && !state.started ? (
            <InlineNotice tone="warning" title="还没有选择角色">
              请先
              <Link to={`/sessions/${sid}/start`} className="mx-1 text-accent underline">
                开局 / 选择角色
              </Link>
              。
            </InlineNotice>
          ) : null}

          {state && state.started && !state.agent_ready ? (
            <InlineNotice tone="danger" title="AI 玩家未就绪">
              后端没能创建 Agents，请到
              <Link to="/settings" className="mx-1 text-accent underline">
                设置
              </Link>
              检查 API 配置；保存后这一局会自动就绪。
            </InlineNotice>
          ) : null}

          {turn.error ? (
            <InlineNotice tone="danger" title={turn.error.title}>
              {turn.error.description}
            </InlineNotice>
          ) : null}
        </div>
      ) : null}

      <section className="flex min-h-0 flex-1 flex-col">
        {session.isPending ? (
          <LoadingState label="载入讨论记录" />
        ) : session.isError ? (
          <div className="px-6 py-6 lg:px-8">
            <ErrorState error={session.error} onRetry={() => void session.refetch()} />
          </div>
        ) : (
          <ChatMessageList
            className="px-6 py-5 lg:px-8"
            viewKey={sessionChatViewKey(sid, "discuss")}
            currentAct={state?.started ? state.current_act : undefined}
            jumpSessionId={sid}
            scrollToBottomSignal={scrollSignal}
            messages={messages}
            playerNames={playerNames}
            humanPid={humanPid}
            markdownPlayerIds={state?.ai_player_ids}
            streaming={turn.streaming}
            pending={compacting ? "正在压缩 AI 玩家上下文…" : undefined}
            emptyState={
              <EmptyState
                icon={MessagesSquare}
                title="还没有讨论记录"
                description="抛个问题给 AI 玩家，或者点名下一位嫌疑人。"
              />
            }
          />
        )}
      </section>

      <div
        className={cn(
          "shrink-0 bg-background px-6 lg:px-8",
          composer.open ? "py-4" : "py-3",
        )}
      >
        {composer.open && streaming ? (
          <p className="mb-2 flex items-center gap-2 text-[11px] text-warning">
            <Radio className="size-3 animate-pulse-soft" />
            实时讨论广播连接中（SSE 实时同步通道开启）· 即将开放连麦
          </p>
        ) : null}
        <ChatComposer
          collapsed={!composer.open}
          onToggleCollapsed={composer.toggle}
          heightKey="discuss-composer"
          value={draft}
          onChange={setDraft}
          onSend={handleSend}
          onCancel={turn.cancel}
          streaming={streaming}
          commands={SLASH_COMMANDS}
          disabled={!state?.started || !state.agent_ready || compacting}
          sendLabel="发表意见"
          placeholder="与 AI 玩家讨论：你怎么看昨晚的时间线？"
          hint="点名后可以直接让该玩家发言 · Ctrl / Cmd + Enter 发送"
          toolbar={
            <div className="flex w-full flex-col gap-2 md:flex-row md:items-center">
              <div className="flex min-w-0 flex-1 flex-wrap items-center gap-2 text-caption text-muted-foreground">
                <span className="inline-flex items-center gap-1.5">
                  <Wand2 className="size-3.5" />
                  AI 接管
                </span>
                <button
                  type="button"
                  aria-pressed={target === "none"}
                  onClick={() => setTarget("none")}
                  className={cn(
                    "inline-flex items-center gap-1.5 rounded-full border px-2.5 py-1 transition-colors duration-[180ms]",
                    target === "none"
                      ? "border-primary bg-primary font-medium text-primary-foreground shadow-sm ring-2 ring-primary/35"
                      : "border-border bg-surface-soft text-muted-foreground hover:border-accent/45 hover:text-foreground",
                  )}
                >
                  {target === "none" ? <Check className="size-3.5 shrink-0" /> : null}
                  只发消息
                </button>
                <button
                  type="button"
                  aria-pressed={target === "auto"}
                  onClick={() => setTarget("auto")}
                  className={cn(
                    "inline-flex items-center gap-1.5 rounded-full border px-2.5 py-1 transition-colors duration-[180ms]",
                    target === "auto"
                      ? "border-primary bg-primary font-medium text-primary-foreground shadow-sm ring-2 ring-primary/35"
                      : "border-border bg-surface-soft text-muted-foreground hover:border-accent/45 hover:text-foreground",
                  )}
                >
                  {target === "auto" ? <Check className="size-3.5 shrink-0" /> : null}
                  智能接力
                </button>
                <button
                  type="button"
                  aria-pressed={target === "all"}
                  onClick={() => setTarget("all")}
                  className={cn(
                    "inline-flex items-center gap-1.5 rounded-full border px-2.5 py-1 transition-colors duration-[180ms]",
                    target === "all"
                      ? "border-primary bg-primary font-medium text-primary-foreground shadow-sm ring-2 ring-primary/35"
                      : "border-border bg-surface-soft text-muted-foreground hover:border-accent/45 hover:text-foreground",
                  )}
                >
                  {target === "all" ? <Check className="size-3.5 shrink-0" /> : null}
                  全体 AI
                </button>
                {playerChips}
              </div>
              <div className="flex flex-wrap items-center justify-end gap-2 md:ml-auto md:shrink-0">
                <Button
                  variant="secondary"
                  size="sm"
                  disabled={!canSend || streaming || compacting}
                  onClick={handleSend}
                >
                  仅让 AI 发言
                </Button>
              </div>
            </div>
          }
        />
      </div>
    </div>
  )
}
