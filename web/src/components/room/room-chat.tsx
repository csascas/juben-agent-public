import { Check, Lightbulb, MessagesSquare, Radio, RefreshCw, Sparkles, Square, Wand2 } from "lucide-react"
import { useMemo, useState } from "react"
import { toast } from "sonner"

import { ChatComposer, ChatMessageList } from "@/components/common/chat"
import { EmptyState, InlineNotice } from "@/components/common/states"
import { Button } from "@/components/ui/button"
import type { ChatMessage, RoomState } from "@/lib/api-types"
import { useCollapsed } from "@/lib/collapse"
import { roomChatDraftKey, useDraft } from "@/lib/draft-store"
import {
  describeError,
  useCancelRoomTurn,
  useCompressRoomContext,
  useRoomAiTurn,
  useRoomHostTurn,
  useSendRoomMessage,
  useUndoRoomContext,
} from "@/lib/queries"
import { useRoomStore, type RoomBubble } from "@/lib/room-store"
import {
  SLASH_COMMANDS,
  invalidCommandCopy,
  parseSlashInput,
} from "@/lib/slash-commands"
import { roomChatViewKey } from "@/lib/view-state-store"

type Target = "auto" | "all" | number

function clientId(): string {
  return `c${Date.now().toString(36)}${Math.random().toString(36).slice(2, 8)}`
}

export function RoomChat({
  room,
  me,
  streaming,
  turnActive,
}: {
  room: RoomState
  me: string
  streaming: RoomBubble[]
  turnActive: boolean
}) {
  const {
    value: draft,
    setValue: setDraft,
    clear: clearDraft,
  } = useDraft(roomChatDraftKey(room.room_id, me))
  const [target, setTarget] = useState<Target>("auto")
  const [scrollSignal, setScrollSignal] = useState(0)
  const composer = useCollapsed("room-composer")

  const sendMessage = useSendRoomMessage(room.room_id)
  const hostTurn = useRoomHostTurn(room.room_id)
  const aiTurn = useRoomAiTurn(room.room_id)
  const cancelTurn = useCancelRoomTurn(room.room_id)
  const compactContext = useCompressRoomContext(room.room_id)
  const undoContext = useUndoRoomContext(room.room_id)
  const setTurnActive = useRoomStore((s) => s.setTurnActive)

  const roles = useMemo(
    () =>
      Object.entries(room.player_names)
        .map(([pid, name]) => ({ pid: Number(pid), name }))
        .sort((a, b) => a.pid - b.pid),
    [room.player_names],
  )

  const myPid = roles.find((role) => room.role_owners[String(role.pid)] === me)?.pid ?? null
  const aiRoles = roles.filter((role) => !room.role_owners[String(role.pid)])

  const messages = useMemo<ChatMessage[]>(
    () =>
      room.messages.map((message) => ({
        id: message.id,
        role: message.role,
        content: message.content,
        timestamp: message.timestamp,
        act: message.act,
        visibility: message.visibility,
      })),
    [room.messages],
  )

  const compacting = compactContext.isPending || undoContext.isPending
  const busy = turnActive || hostTurn.isPending || aiTurn.isPending || compacting

  const report = (error: unknown) => {
    const copy = describeError(error)
    toast.error(copy.title, { description: copy.description })
  }

  const send = () => {
    const text = draft.trim()
    if (!text) return
    const parsed = parseSlashInput(text)
    if (parsed.kind === "unknown") {
      const copy = invalidCommandCopy(parsed.text)
      toast.error(copy.title, { description: copy.description })
      return
    }
    if (parsed.kind === "command") {
      if (room.owner_id !== me) {
        toast.error("只有房主能执行上下文压缩命令。")
        return
      }
      if (turnActive || compacting) {
        toast.warning("当前回合尚未结束，请稍后再执行压缩命令。")
        return
      }
      const command = parsed.id === "compact" ? compactContext : undoContext
      command.mutate("all", {
        onSuccess: (result) => {
          clearDraft()
          const skipped = result.skipped_actors.length
          const suffix = skipped ? `，跳过 ${skipped} 个未压缩角色` : ""
          toast.success(
            parsed.id === "compact"
              ? `已压缩房间内 ${result.count} 个 Actor 的上下文`
              : `已撤销房间内 ${result.count} 个 Actor 的上下文压缩${suffix}`,
          )
        },
        onError: report,
      })
      return
    }
    setScrollSignal((n) => n + 1)
    sendMessage.mutate(
      { message: text, client_message_id: clientId() },
      { onSuccess: clearDraft, onError: report },
    )
  }

  const hintLevel = room.hint_level ?? 0

  const runHost = (opening = false, requestHint = false) => {
    setTurnActive(true)
    hostTurn.mutate(
      {
        message: "",
        opening,
        request_hint: requestHint,
        client_message_id: clientId(),
      },
      { onSettled: () => setTurnActive(false), onError: report },
    )
  }

  const runAi = () => {
    setTurnActive(true)
    const payload =
      typeof target === "number"
        ? { mode: "single" as const, player_id: target }
        : target === "auto"
          ? { mode: "auto" as const, max_speakers: 2 }
          : { mode: "all" as const, ai_replies: Math.min(Math.max(aiRoles.length, 1), 8) }
    aiTurn.mutate(
      { ...payload, client_message_id: clientId() },
      { onSettled: () => setTurnActive(false), onError: report },
    )
  }

  return (
    <div className="flex h-full min-h-0 flex-col">
      <section className="flex min-h-0 flex-1 flex-col">
        <ChatMessageList
          className="px-6 py-5 lg:px-8"
          viewKey={roomChatViewKey(room.room_id)}
          currentAct={room.started ? room.current_act : undefined}
          scrollToBottomSignal={scrollSignal}
          messages={messages}
          playerNames={room.player_names}
          humanPid={myPid}
          markdownPlayerIds={room.ai_player_ids}
          streaming={turnActive ? streaming : []}
          pending={compacting ? "正在压缩房间上下文…" : undefined}
          emptyState={
            <EmptyState
              className="border-0 py-10"
              icon={MessagesSquare}
              title="对局刚开始"
              description="让主持人念开场白，把所有人拉进故事里。"
              action={
                <Button
                  variant="primary"
                  size="sm"
                  disabled={busy}
                  onClick={() => runHost(true)}
                >
                  <Sparkles className="size-3.5" />
                  让主持人开场
                </Button>
              }
            />
          }
        />
      </section>

      <div
        className={
          composer.open
            ? "shrink-0 px-6 pb-5 lg:px-8"
            : "shrink-0 px-6 pb-4 lg:px-8"
        }
      >
        <ChatComposer
          collapsed={!composer.open}
          onToggleCollapsed={composer.toggle}
          heightKey="room-composer"
          value={draft}
          onChange={setDraft}
          onSend={send}
          onCancel={() => undefined}
          streaming={false}
          commands={SLASH_COMMANDS}
          disabled={myPid === null}
          placeholder={
            myPid === null
              ? "你还没有选角色，只能旁观"
              : "和大家讨论：你怀疑谁？"
          }
          hint={
            <span className="inline-flex items-center gap-1.5">
              <RefreshCw className="size-3" />
              Enter 在输入框内换行 · 点「发送」发言
            </span>
          }
          toolbar={
            <div className="flex w-full flex-col gap-2 md:flex-row md:items-center">
              {aiRoles.length > 0 ? (
                <div className="flex min-w-0 flex-1 flex-wrap items-center gap-2 text-caption text-muted-foreground">
                  <span className="inline-flex items-center gap-1.5">
                    <Wand2 className="size-3.5" />
                    AI 接管
                  </span>
                  <button
                    type="button"
                    aria-pressed={target === "auto"}
                    onClick={() => setTarget("auto")}
                    className={
                      target === "auto"
                        ? "inline-flex items-center gap-1.5 rounded-full border border-primary bg-primary px-2.5 py-1 font-medium text-primary-foreground shadow-sm ring-2 ring-primary/35"
                        : "inline-flex items-center gap-1.5 rounded-full border border-border bg-surface-soft px-2.5 py-1 text-muted-foreground hover:border-accent/45 hover:text-foreground"
                    }
                  >
                    {target === "auto" ? <Check className="size-3.5 shrink-0" /> : null}
                    智能接力
                  </button>
                  <button
                    type="button"
                    aria-pressed={target === "all"}
                    onClick={() => setTarget("all")}
                    className={
                      target === "all"
                        ? "inline-flex items-center gap-1.5 rounded-full border border-primary bg-primary px-2.5 py-1 font-medium text-primary-foreground shadow-sm ring-2 ring-primary/35"
                        : "inline-flex items-center gap-1.5 rounded-full border border-border bg-surface-soft px-2.5 py-1 text-muted-foreground hover:border-accent/45 hover:text-foreground"
                    }
                  >
                    {target === "all" ? <Check className="size-3.5 shrink-0" /> : null}
                    全体 AI
                  </button>
                  {aiRoles.map((role) => {
                    const active = target === role.pid
                    return (
                      <button
                        key={role.pid}
                        type="button"
                        aria-pressed={active}
                        onClick={() => setTarget(active ? "auto" : role.pid)}
                        className={
                          active
                            ? "inline-flex max-w-36 items-center gap-1.5 truncate rounded-full border border-primary bg-primary px-2.5 py-1 font-medium text-primary-foreground shadow-sm ring-2 ring-primary/35"
                            : "inline-flex max-w-36 items-center gap-1.5 truncate rounded-full border border-border bg-surface-soft px-2.5 py-1 text-muted-foreground hover:border-accent/45 hover:text-foreground"
                        }
                      >
                        {active ? <Check className="size-3.5 shrink-0" /> : null}
                        <span className="min-w-0 truncate">{role.name}</span>
                      </button>
                    )
                  })}
                </div>
              ) : (
                <div className="min-w-0 flex-1" />
              )}
              <div className="flex flex-wrap items-center justify-end gap-2 md:ml-auto md:shrink-0">
                <Button
                  variant="secondary"
                  size="sm"
                  disabled={busy}
                  loading={hostTurn.isPending}
                  onClick={() => runHost(false, false)}
                >
                  <Sparkles className="size-3.5" />
                  让主持人发言
                </Button>
                <Button
                  variant="secondary"
                  size="sm"
                  disabled={busy}
                  loading={hostTurn.isPending}
                  onClick={() => runHost(false, true)}
                >
                  <Lightbulb className="size-3.5" />
                  {hintLevel >= 3 ? "提示 (L3)" : `请求提示 (L${hintLevel + 1}/3)`}
                </Button>
                <Button
                  variant="secondary"
                  size="sm"
                  disabled={busy || aiRoles.length === 0}
                  loading={aiTurn.isPending}
                  onClick={runAi}
                >
                  <Wand2 className="size-3.5" />
                  {typeof target === "number"
                    ? `让 ${
                        room.player_names[String(target)] ?? `玩家${target}`
                      } 发言`
                    : target === "auto"
                      ? "智能让 AI 接话"
                      : "全体 AI 发言"}
                </Button>
                {busy ? (
                  <span className="inline-flex items-center gap-1.5 text-caption text-warning">
                    <Radio className="size-3 animate-pulse-soft" />
                    正在生成…
                    <Button
                      variant="ghost"
                      size="sm"
                      className="h-6 px-2 text-caption text-muted-foreground hover:text-danger"
                      loading={cancelTurn.isPending}
                      onClick={() =>
                        cancelTurn.mutate(undefined, {
                          onSuccess: (res) => {
                            if (res.cancelled) toast.info("已发送中止生成指令")
                          },
                          onError: report,
                        })
                      }
                    >
                      <Square className="size-3" />
                      中止
                    </Button>
                  </span>
                ) : null}
              </div>
            </div>
          }
        />
      </div>

      {myPid === null ? (
        <div className="px-6 pb-4 lg:px-8">
          <InlineNotice tone="warning">
            你在这个房间里没有角色，可以旁观但不能发言。
          </InlineNotice>
        </div>
      ) : null}
    </div>
  )
}
