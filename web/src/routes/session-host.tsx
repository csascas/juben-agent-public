import {
  ChevronDown,
  ChevronUp,
  FastForward,
  Hourglass,
  Lightbulb,
  Lock,
  MoreHorizontal,
  Radio,
  RefreshCw,
  RotateCcw,
  Sparkles,
  TriangleAlert,
} from "lucide-react"
import { useEffect, useMemo, useRef, useState } from "react"
import { Link, useParams } from "react-router-dom"
import { toast } from "sonner"

import { ChatComposer, ChatMessageList } from "@/components/common/chat"
import { EmptyState, ErrorState, InlineNotice, LoadingState } from "@/components/common/states"
import { StatusDot } from "@/components/common/status-dot"
import { Badge } from "@/components/ui/badge"
import { Button } from "@/components/ui/button"
import type { HostTurnRequest } from "@/lib/api-types"
import { useCollapsed } from "@/lib/collapse"
import { sessionDraftKey, useDraft } from "@/lib/draft-store"
import {
  describeError,
  useCompressSessionContext,
  useHealth,
  useManualAdvanceSession,
  useScriptName,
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

const HOST_STREAM_PATH = (sid: string) => `/sessions/${sid}/turns/host/stream`

export function SessionHostRoute() {
  const { sid = "" } = useParams()
  const session = useSession(sid)
  const health = useHealth()
  const {
    value: draft,
    setValue: setDraft,
    clear: clearDraft,
  } = useDraft(sessionDraftKey(sid, "host"))
  const retryRef = useRef<HostTurnRequest | null>(null)

  const turn = useTurnStream(sid)
  const compactContext = useCompressSessionContext(sid)
  const undoContext = useUndoSessionContext(sid)
  const manualAdvance = useManualAdvanceSession(sid)
  const [moreMenuOpen, setMoreMenuOpen] = useState(false)
  const [confirmAdvance, setConfirmAdvance] = useState(false)
  const [scrollSignal, setScrollSignal] = useState(0)
  const setLastChatTab = useViewStateStore((s) => s.setLastChatTab)
  useEffect(() => {
    if (sid) setLastChatTab(sid, "host")
  }, [sid, setLastChatTab])
  const advancedTo = turn.advancedTo
  const header = useCollapsed("host-header")
  const composer = useCollapsed("host-composer")

  const state = session.data
  const hintLevel = state?.hint_level ?? 0
  const scriptName = useScriptName(state?.script_root)
  const messages = useMemo(
    () => mergeMessages(state?.discuss_messages ?? [], turn.liveMessages),
    [state?.discuss_messages, turn.liveMessages],
  )
  const streaming = turn.status === "streaming"
  const compacting = compactContext.isPending || undoContext.isPending

  const sendTurn = (payload: HostTurnRequest, restoreDraft?: string) => {
    retryRef.current = payload
    setScrollSignal((n) => n + 1)
    void turn.send(HOST_STREAM_PATH(sid), payload).then(() => {
      if (restoreDraft !== undefined && useTurnStore.getState().tracks[sid]?.error) {
        setDraft(restoreDraft)
      }
    })
  }

  const handleSend = () => {
    const message = draft.trim()
    if (!message) return
    const parsed = parseSlashInput(message)
    if (parsed.kind === "unknown") {
      const copy = invalidCommandCopy(parsed.text)
      toast.error(copy.title, { description: copy.description })
      return
    }
    if (parsed.kind === "command") {
      if (streaming || compacting) {
        toast.warning("主持人仍在生成，请稍后再执行压缩命令。")
        return
      }
      const command =
        parsed.id === "compact" ? compactContext : undoContext
      command.mutate("host", {
        onSuccess: (result) => {
          clearDraft()
          toast.success(
            parsed.id === "compact"
              ? `已压缩主持人上下文（${result.count} 个 Actor）`
              : `已撤销主持人上下文压缩（${result.count} 个 Actor）`,
          )
        },
        onError: (error) => {
          const copy = describeError(error)
          toast.error(copy.title, { description: copy.description })
        },
      })
      return
    }
    const originalDraft = draft
    clearDraft()
    sendTurn({ message }, originalDraft)
  }

  const handleRequestHint = () => {
    if (!state?.started || !state.agent_ready || streaming || compacting) return
    const extra = draft.trim()
    const originalDraft = extra ? draft : undefined
    if (extra) clearDraft()
    sendTurn({ message: extra, request_hint: true }, originalDraft)
  }

  const handleManualAdvance = () => {
    if (!state?.started || streaming || compacting || manualAdvance.isPending) return
    if (!confirmAdvance) {
      setConfirmAdvance(true)
      return
    }
    manualAdvance.mutate("玩家确认卡关应急推进", {
      onSuccess: (res) => {
        setConfirmAdvance(false)
        setMoreMenuOpen(false)
        toast.success(`已手动推进至第 ${res.current_act} 章`, {
          description: "新线索已解锁，可前往「已知线索」查看。",
        })
      },
      onError: (error) => {
        setConfirmAdvance(false)
        const copy = describeError(error)
        toast.error(copy.title, { description: copy.description })
      },
    })
  }

  const apiStatus = health.data?.api_status
  const apiBroken =
    apiStatus === "auth_error" || apiStatus === "quota_error" || apiStatus === "error"
  const hostStatusLabel = apiBroken
    ? apiStatus === "auth_error"
      ? "API Key 失效"
      : apiStatus === "quota_error"
        ? "API 额度不足"
        : "API 连接异常"
    : state?.agent_ready
      ? "主持决策 AI 已就绪"
      : "主持人 AI 未就绪"
  const hostShortLabel = apiBroken
    ? apiStatus === "auth_error"
      ? "Key 失效"
      : apiStatus === "quota_error"
        ? "额度不足"
        : "API 异常"
    : state?.agent_ready
      ? "AI 已就绪"
      : "AI 未就绪"

  const hasNotice =
    Boolean(state && !state.started) ||
    Boolean(state && state.started && !state.agent_ready) ||
    apiBroken ||
    advancedTo !== null

  return (
    <div className="flex h-full min-h-0 w-full flex-col">
      {header.open ? (
        <header className="flex shrink-0 flex-wrap items-start justify-between gap-3 border-b border-border px-6 py-4 lg:px-8">
          <div className="min-w-0">
            <h1 className="text-h1 text-foreground">AI 主持人协作间</h1>
            <p className="mt-0.5 text-caption text-muted-foreground">
              {state
                ? `当前剧本：《${scriptName}》 · ${
                    state.started ? `进度第 ${state.current_act} 章` : "尚未开局"
                  }`
                : "载入对局状态"}
            </p>
          </div>
          <div className="relative flex items-center gap-2">
            <Badge
              variant={
                apiBroken ? "danger" : state?.agent_ready ? "success" : "warning"
              }
            >
              <StatusDot
                tone={
                  apiBroken ? "offline" : state?.agent_ready ? "online" : "warning"
                }
                pulse={streaming}
              />
              {hostStatusLabel}
            </Badge>
            {state?.started ? (
              <div className="relative">
                <Button
                  variant="ghost"
                  size="icon-sm"
                  aria-label="更多操作"
                  title="更多操作"
                  onClick={() => {
                    setMoreMenuOpen((open) => !open)
                    setConfirmAdvance(false)
                  }}
                >
                  <MoreHorizontal className="size-3.5 text-muted-foreground" />
                </Button>
                {moreMenuOpen ? (
                  <div className="absolute right-0 top-full z-20 mt-1 w-56 rounded-card border border-border bg-surface p-2 shadow-lg">
                    <p className="px-2 py-1 text-[11px] text-muted-foreground">
                      卡关应急工具（仅在模型未触发推进时使用）
                    </p>
                    <Button
                      variant={confirmAdvance ? "danger" : "ghost"}
                      size="sm"
                      className="mt-1 w-full justify-start"
                      disabled={streaming || compacting}
                      loading={manualAdvance.isPending}
                      onClick={handleManualAdvance}
                    >
                      <FastForward className="size-3.5" />
                      {confirmAdvance
                        ? `确认跳过至第 ${(state.current_act ?? 0) + 1} 章`
                        : "应急手动推进下一章"}
                    </Button>
                  </div>
                ) : null}
              </div>
            ) : null}
            <Button
              variant="ghost"
              size="icon-sm"
              aria-label="向上折叠标题栏"
              onClick={header.toggle}
            >
              <ChevronUp className="size-3.5" />
            </Button>
          </div>
        </header>
      ) : (
        <header className="flex h-9 shrink-0 items-center gap-2 border-b border-border px-6 lg:px-8">
          <span className="min-w-0 truncate text-caption text-muted-foreground">
            AI 主持人协作间 ·{" "}
            {state ? (state.started ? `第 ${state.current_act} 章` : "尚未开局") : "载入中…"}
          </span>
          <span className="ml-auto flex shrink-0 items-center gap-1.5 text-caption text-muted-foreground">
            <StatusDot
              tone={
                apiBroken ? "offline" : state?.agent_ready ? "online" : "warning"
              }
              pulse={streaming}
            />
            {hostShortLabel}
          </span>
          <Button
            variant="ghost"
            size="icon-sm"
            aria-label="展开标题栏"
            onClick={header.toggle}
          >
            <ChevronDown className="size-3.5" />
          </Button>
        </header>
      )}

      {hasNotice ? (
        <div className="shrink-0 space-y-3 px-6 pt-4 lg:px-8">
          {state && !state.started ? (
            <InlineNotice tone="warning" title="还没有选择角色">
              对局开始前无法与主持人对话，请先
              <Link to={`/sessions/${sid}/start`} className="mx-1 text-accent underline">
                开局 / 选择角色
              </Link>
              。
            </InlineNotice>
          ) : null}

          {state && state.started && !state.agent_ready ? (
            <InlineNotice tone="danger" title="主持人与 AI 玩家未就绪">
              后端没能创建 Agent，通常是 API Key / 模型不可用。请到
              <Link to="/settings" className="mx-1 text-accent underline">
                设置
              </Link>
              保存；这一局会自动就绪，不用重新开局。
            </InlineNotice>
          ) : apiBroken ? (
            <InlineNotice tone="danger" title={hostStatusLabel}>
              {health.data?.api_error_message || "模型接口异常，请检查 API Key 与额度。"}
              请前往
              <Link to="/settings" className="mx-1 text-accent underline">
                设置
              </Link>
              更新并测试连接。
            </InlineNotice>
          ) : null}

          {advancedTo !== null ? (
            <InlineNotice tone="success" title={`章节推进到第 ${advancedTo} 章`}>
              新的线索已解锁，
              <Link to={`/sessions/${sid}/clues`} className="mx-1 text-accent underline">
                去已知线索看看
              </Link>
              。
              <button
                type="button"
                className="ml-2 text-accent underline"
                onClick={turn.clearAdvanced}
              >
                知道了
              </button>
            </InlineNotice>
          ) : null}
        </div>
      ) : null}

      <section className="flex min-h-0 flex-1 flex-col">
        {session.isPending ? (
          <LoadingState label="载入对话记录" />
        ) : session.isError ? (
          <div className="px-6 py-6 lg:px-8">
            <ErrorState error={session.error} onRetry={() => void session.refetch()} />
          </div>
        ) : (
          <ChatMessageList
            className="px-6 py-5 lg:px-8"
            viewKey={sessionChatViewKey(sid, "host")}
            currentAct={state?.started ? state.current_act : undefined}
            jumpSessionId={sid}
            scrollToBottomSignal={scrollSignal}
            messages={messages}
            playerNames={state?.player_names ?? {}}
            humanPid={state?.human_player_id}
            markdownPlayerIds={state?.ai_player_ids}
            streaming={turn.streaming}
            pending={compacting ? "正在压缩主持人上下文…" : undefined}
            emptyState={
              <EmptyState
                className="border-0 py-10"
                icon={Hourglass}
                title="主持人 AI 助手聊天视窗"
                description={
                  state?.started
                    ? "让主持人念开场白，把所有人拉进故事里。"
                    : "选好角色后就能开始。"
                }
                action={
                  state?.started ? (
                    <Button
                      variant="primary"
                      size="sm"
                      disabled={streaming || !state.agent_ready}
                      onClick={() => sendTurn({ opening: true })}
                    >
                      <Sparkles className="size-3.5" />
                      让主持人开场
                    </Button>
                  ) : (
                    <Button asChild variant="secondary" size="sm">
                      <Link to={`/sessions/${sid}/start`}>去选择角色</Link>
                    </Button>
                  )
                }
              />
            }
          />
        )}
      </section>

      {turn.error ? (
        <div className="mx-6 mb-3 rounded-card border border-danger/40 bg-danger/8 p-4 lg:mx-8">
          <p className="flex items-center gap-2 text-body font-medium text-danger">
            <TriangleAlert className="size-4 shrink-0" />
            {turn.error.title}
          </p>
          <p className="mt-1 text-caption text-muted-foreground">
            {turn.error.description}
          </p>
          {retryRef.current ? (
            <Button
              variant="danger"
              size="sm"
              className="mt-3"
              onClick={() => {
                const payload = retryRef.current
                if (!payload) return
                const restoreDraft =
                  payload.message && draft.trim() === payload.message ? draft : undefined
                if (restoreDraft !== undefined) clearDraft()
                sendTurn(payload, restoreDraft)
              }}
            >
              <RotateCcw className="size-3.5" />
              重新生成回答
            </Button>
          ) : null}
        </div>
      ) : null}

      <div
        className={cn(
          "shrink-0 bg-background px-6 lg:px-8",
          composer.open ? "py-4" : "py-3",
        )}
      >
        <ChatComposer
          collapsed={!composer.open}
          onToggleCollapsed={composer.toggle}
          heightKey="host-composer"
          value={draft}
          onChange={setDraft}
          onSend={handleSend}
          onCancel={turn.cancel}
          streaming={streaming}
          commands={SLASH_COMMANDS}
          disabled={!state?.started || !state.agent_ready || compacting}
          sendLabel="发送行动"
          placeholder={
            state?.started
              ? '输入你的行动或质问，如："拿出油画给阿里看"…'
              : "选好角色后即可发言"
          }
          hint={
            <span className="inline-flex items-center gap-1.5">
              <RefreshCw className="size-3" />
              Ctrl / Cmd + Enter 发送 · Esc 取消生成 · 上边缘可拖高
            </span>
          }
          toolbar={
            state?.started ? (
              <div className="flex w-full items-center justify-between gap-2 text-caption text-muted-foreground">
                <span>
                  本章提示等级：L{hintLevel}/3（切章自动重置）
                </span>
                <Button
                  variant="secondary"
                  size="sm"
                  disabled={!state.agent_ready || streaming || compacting}
                  onClick={handleRequestHint}
                >
                  <Lightbulb className="size-3.5" />
                  {hintLevel >= 3 ? "再次请求提示 (L3)" : `请求提示 (L${hintLevel + 1}/3)`}
                </Button>
              </div>
            ) : undefined
          }
        />
        {composer.open ? (
          <p className="mt-2 flex items-center gap-1.5 text-[11px] text-muted-foreground">
            {streaming ? (
              <>
                <Radio className="size-3 animate-pulse-soft" />
                主持人生成中…
              </>
            ) : (
              <>
                <Lock className="size-3" />
                语音实时输入、AI 剧本朗读器（即将开放）
              </>
            )}
          </p>
        ) : null}
      </div>
    </div>
  )
}
