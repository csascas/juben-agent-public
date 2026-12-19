import {
  ArrowDown,
  ChevronDown,
  ChevronUp,
  History,
  Loader2,
  Send,
  Square,
} from "lucide-react"
import type { ReactNode } from "react"
import {
  Fragment,
  memo,
  useCallback,
  useEffect,
  useLayoutEffect,
  useMemo,
  useRef,
  useState,
} from "react"
import { toast } from "sonner"

import { Markdown } from "@/components/common/markdown"
import { SlashCommandMenu } from "@/components/common/slash-menu"
import { Button } from "@/components/ui/button"
import { Textarea } from "@/components/ui/textarea"
import type { ChatMessage } from "@/lib/api-types"
import { formatClock } from "@/lib/format"
import { matchSlashCommands, type SlashCommandSpec } from "@/lib/slash-commands"
import type { StreamingBubble } from "@/lib/use-turn-stream"
import { cn } from "@/lib/utils"
import { useViewStateStore } from "@/lib/view-state-store"

export type SpeakerKind = "host" | "player" | "system"

export interface Speaker {
  name: string
  kind: SpeakerKind
  pid?: string
  isHuman: boolean
}

/** 把讨论记录里 "host" / "player3" / "system" 这类 role 翻译成展示信息。 */
export function speakerFor(
  role: string,
  playerNames: Record<string, string>,
  humanPid: number | null | undefined,
): Speaker {
  if (role === "host") return { name: "主持人", kind: "host", isHuman: false }
  if (role === "system") return { name: "系统", kind: "system", isHuman: false }
  if (role.startsWith("player")) {
    const pid = role.slice("player".length)
    return {
      name: playerNames[pid] ?? `玩家 ${pid}`,
      kind: "player",
      pid,
      isHuman: humanPid !== null && humanPid !== undefined && pid === String(humanPid),
    }
  }
  return { name: role, kind: "system", isHuman: false }
}

/** 玩家 1..10 依次使用 10 个色调，更多玩家循环复用。 */
function playerTone(pid: string | undefined): number | undefined {
  if (!pid) return undefined
  const numeric = Number.parseInt(pid, 10)
  if (Number.isFinite(numeric)) {
    const index = numeric > 0 ? numeric - 1 : Math.abs(numeric)
    return index % 10
  }
  let hash = 0
  for (const char of pid) hash = (hash * 31 + char.charCodeAt(0)) | 0
  return Math.abs(hash) % 10
}

function BubbleShell({
  speaker,
  timestamp,
  children,
  footer,
  highlighted = false,
  dataMsgIndex,
}: {
  speaker: Speaker
  timestamp?: number
  children: ReactNode
  footer?: ReactNode
  highlighted?: boolean
  dataMsgIndex?: number
}) {
  const alignRight = speaker.isHuman
  const tone = speaker.kind === "player" ? playerTone(speaker.pid) : undefined
  return (
    <li
      data-player-tone={tone}
      data-msg-index={dataMsgIndex}
      className={cn(
        "chat-message flex gap-3",
        alignRight && "flex-row-reverse",
        highlighted && "chat-message-jump-highlight",
      )}
    >
      <span
        className={cn(
          "chat-message-avatar mt-0.5 flex size-8 shrink-0 items-center justify-center rounded-full border text-caption font-medium",
          speaker.kind === "host"
            ? "border-primary/50 bg-primary/15 text-accent"
            : alignRight
              ? "border-info/40 bg-info/12 text-info"
              : "border-border bg-surface-soft text-muted-foreground",
        )}
      >
        {speaker.name.slice(0, 1)}
      </span>
      <div
        className={cn(
          "chat-message-bubble max-w-[min(60rem,85%)] min-w-0 rounded-card border px-4 py-3",
          alignRight ? "border-info/30 bg-info/8" : "border-border bg-surface-soft",
          speaker.kind === "host" && "border-primary/25 bg-primary/6",
        )}
      >
        <div className={cn("flex items-center gap-2", alignRight && "flex-row-reverse")}>
          <span className="text-caption font-medium text-foreground">
            {speaker.name}
            {alignRight ? "（你）" : ""}
          </span>
          {timestamp ? (
            <span className="font-mono text-[11px] text-muted-foreground">
              {formatClock(timestamp)}
            </span>
          ) : null}
        </div>
        {children}
        {footer}
      </div>
    </li>
  )
}

/** 逐字生成中的气泡：内容为空时显示等待动画。 */
export function StreamingMessage({
  bubble,
}: {
  bubble: { role: string; text: string; playerId?: number; name?: string; waiting: boolean }
}) {
  const speaker: Speaker =
    bubble.role === "host"
      ? { name: "主持人", kind: "host", isHuman: false }
      : {
          name: bubble.name ?? `玩家 ${bubble.playerId ?? "?"}`,
          kind: "player",
          pid: bubble.playerId !== undefined ? String(bubble.playerId) : undefined,
          isHuman: false,
        }

  return (
    <BubbleShell speaker={speaker}>
      {bubble.text ? (
        <div className="markdown-streaming mt-1.5">
          <Markdown content={bubble.text} enableMath={false} />
        </div>
      ) : (
        <p className="mt-1 flex items-center gap-2 text-caption text-muted-foreground">
          <Loader2 className="size-3.5 animate-spin" />
          {bubble.waiting ? "正在思考…" : "正在输入…"}
        </p>
      )}
    </BubbleShell>
  )
}

/** 正在压缩上下文时的占位气泡：旋转弧 + 文字微光扫过。 */
export function CompactingBubble({ label }: { label: string }) {
  return (
    <li className="chat-message flex gap-3" aria-live="polite">
      <span className="chat-message-avatar mt-0.5 flex size-8 shrink-0 items-center justify-center rounded-full border border-primary/50 bg-primary/15 text-accent">
        <Loader2 className="size-4 animate-spin" />
      </span>
      <div className="chat-message-bubble max-w-[min(60rem,85%)] min-w-0 rounded-card border border-primary/25 bg-primary/6 px-4 py-3">
        <div className="flex items-center gap-2">
          <span className="text-caption font-medium text-foreground">系统</span>
        </div>
        <p className="mt-1.5 text-[0.9375rem] leading-[1.75]">
          <span className="compaction-sweep">{label}</span>
        </p>
      </div>
    </li>
  )
}

const DEFAULT_PAGE_SIZE = 20
const BOTTOM_THRESHOLD_PX = 48

interface WindowRange {
  start: number
  end: number
}

type PendingScrollAnchor =
  | { kind: "prepend"; prevScrollHeight: number; prevScrollTop: number }
  | { kind: "restore"; scrollTop: number }
  | { kind: "bottom" }
  | { kind: "jump"; targetIndex: number }

function messageAct(message: ChatMessage): number {
  return typeof message.act === "number" && message.act >= 0 ? message.act : -1
}

function stableMessageKey(message: ChatMessage, index: number): string {
  if (message.id) return message.id
  return `${message.role}-${message.timestamp}-${index}`
}

/**
 * 计算默认展示窗口：
 * - 有章节元数据时，只渲染当前章（currentAct）的对话，上限 pageSize（默认 20 条）；
 * - 刚推进到新章节、本章尚无对话时返回空窗口 [total, total)，由界面展示空状态 + 顶部「加载上一章」；
 * - 主持人调用 advance_script 触发新章写下的回复其 act 已是 currentAct，会自动保留在窗口内；
 * - 老存档无 act 元数据时兜底展示最近 pageSize 条。
 */
export function computeDefaultChatWindow(
  messages: readonly ChatMessage[],
  currentAct: number | undefined,
  pageSize: number = DEFAULT_PAGE_SIZE,
): WindowRange {
  const total = messages.length
  if (total === 0) return { start: 0, end: 0 }
  if (currentAct === undefined || currentAct < 0) {
    return { start: Math.max(0, total - pageSize), end: total }
  }
  const hasActMetadata = messages.some((item) => messageAct(item) >= 0)
  if (!hasActMetadata) {
    return { start: Math.max(0, total - pageSize), end: total }
  }
  const firstCurrentActIdx = messages.findIndex(
    (item) => messageAct(item) === currentAct,
  )
  if (firstCurrentActIdx < 0) {
    return { start: total, end: total }
  }
  return {
    start: Math.max(firstCurrentActIdx, total - pageSize),
    end: total,
  }
}

const MemoChatBubble = memo(function MemoChatBubble({
  message,
  index,
  speaker,
  highlighted,
}: {
  message: ChatMessage
  index: number
  speaker: Speaker
  highlighted: boolean
}) {
  return (
    <BubbleShell
      speaker={speaker}
      timestamp={message.timestamp}
      highlighted={highlighted}
      dataMsgIndex={index}
    >
      <Markdown content={message.content} enableMath={false} className="mt-1" />
    </BubbleShell>
  )
})

function ChapterDivider({ act }: { act: number }) {
  return (
    <li className="flex items-center gap-3 py-1 select-none" aria-label={`第 ${act} 章`}>
      <span className="h-px flex-1 bg-border/70" />
      <span className="rounded-full border border-border/80 bg-surface-soft px-2.5 py-0.5 text-[11px] font-medium text-muted-foreground">
        第 {act} 章
      </span>
      <span className="h-px flex-1 bg-border/70" />
    </li>
  )
}

export function ChatMessageList({
  messages,
  playerNames,
  humanPid,
  streaming = [],
  pending,
  emptyState,
  className,
  viewKey,
  currentAct,
  jumpSessionId,
  scrollToBottomSignal,
  pageSize = DEFAULT_PAGE_SIZE,
}: {
  messages: ChatMessage[]
  playerNames: Record<string, string>
  humanPid: number | null | undefined
  streaming?: Array<StreamingBubble>
  /** 压缩等长耗时操作进行中的占位气泡文案 */
  pending?: string
  emptyState?: ReactNode
  className?: string
  /** 兼容保留，当前所有角色（含真人与 AI）均支持安全的 Markdown 渲染 */
  markdownPlayerIds?: readonly number[]
  /** 视图持久化键（例如 session:sid:host），用于切页保留窗口与滚动位置 */
  viewKey?: string
  /** 当前所处章节号；用于默认只渲染当前章（≤ 20 条） */
  currentAct?: number
  /** 当前会话 ID；用于接收右侧边栏「章节速览」的跳转指令 */
  jumpSessionId?: string
  /** 玩家主动发送消息时递增，强制回到最新窗口并贴底 */
  scrollToBottomSignal?: number
  /** 每批加载的消息上限（默认 20） */
  pageSize?: number
}) {
  const scrollRef = useRef<HTMLDivElement>(null)
  const pendingAnchorRef = useRef<PendingScrollAnchor | null>(null)
  const initializedViewRef = useRef<string | null>(null)
  const isAtBottomRef = useRef(true)
  const lastScrollTopRef = useRef(0)
  const prevTotalRef = useRef(messages.length)
  const prevActRef = useRef<number | undefined>(currentAct)
  const prevSignalRef = useRef(scrollToBottomSignal ?? 0)
  const autoLoadLockRef = useRef(false)

  const [windowRange, setWindowRange] = useState<WindowRange>(() =>
    computeDefaultChatWindow(messages, currentAct, pageSize),
  )
  const windowRangeRef = useRef(windowRange)
  windowRangeRef.current = windowRange

  const [isAtBottom, setIsAtBottom] = useState(true)
  const [highlightedIndex, setHighlightedIndex] = useState<number | null>(null)

  const pendingJump = useViewStateStore((state) => state.pendingJump)
  const clearChapterJump = useViewStateStore((state) => state.clearChapterJump)
  const setChatView = useViewStateStore((state) => state.setChatView)

  const persistCurrentView = useCallback(
    (range: WindowRange, atBottom: boolean, scrollTopValue?: number) => {
      if (!viewKey) return
      const el = scrollRef.current
      const top = scrollTopValue ?? el?.scrollTop ?? 0
      setChatView(viewKey, {
        windowStart: range.start,
        windowEnd: range.end,
        scrollTop: top,
        isAtBottom: atBottom,
        lastTotal: messages.length,
        lastAct: currentAct ?? -1,
      })
    },
    [viewKey, setChatView, messages.length, currentAct],
  )

  // 1) 初始化 / 切换 viewKey 时：恢复上次阅读位置，或按当前章默认窗口瞬时贴底
  useEffect(() => {
    const scopeId = viewKey ?? "__default__"
    if (initializedViewRef.current === scopeId) return
    if (messages.length === 0 && currentAct === undefined) return

    initializedViewRef.current = scopeId
    prevTotalRef.current = messages.length
    prevActRef.current = currentAct

    const saved = viewKey
      ? useViewStateStore.getState().chatViews[viewKey]
      : undefined

    if (saved) {
      const actAdvanced =
        currentAct !== undefined &&
        currentAct >= 0 &&
        saved.lastAct >= 0 &&
        currentAct > saved.lastAct
      if (saved.isAtBottom && saved.windowEnd >= saved.lastTotal) {
        const nextRange = actAdvanced
          ? computeDefaultChatWindow(messages, currentAct, pageSize)
          : {
              start: Math.min(Math.max(0, saved.windowStart), messages.length),
              end: messages.length,
            }
        isAtBottomRef.current = true
        setIsAtBottom(true)
        pendingAnchorRef.current = { kind: "bottom" }
        setWindowRange(nextRange)
        return
      }
      const clampedStart = Math.min(Math.max(0, saved.windowStart), messages.length)
      const clampedEnd = Math.min(
        Math.max(clampedStart, saved.windowEnd),
        messages.length,
      )
      isAtBottomRef.current = false
      setIsAtBottom(false)
      pendingAnchorRef.current = { kind: "restore", scrollTop: saved.scrollTop }
      setWindowRange({ start: clampedStart, end: clampedEnd })
      return
    }

    const initial = computeDefaultChatWindow(messages, currentAct, pageSize)
    isAtBottomRef.current = true
    setIsAtBottom(true)
    pendingAnchorRef.current = { kind: "bottom" }
    setWindowRange(initial)
  }, [viewKey, messages, currentAct, pageSize])

  // 组件卸载前再存一次最新阅读状态
  useEffect(() => {
    return () => {
      if (!viewKey || !initializedViewRef.current) return
      const el = scrollRef.current
      if (!el) return
      const range = windowRangeRef.current
      useViewStateStore.getState().setChatView(viewKey, {
        windowStart: range.start,
        windowEnd: range.end,
        scrollTop: el.scrollTop,
        isAtBottom: isAtBottomRef.current,
        lastTotal: prevTotalRef.current,
        lastAct: currentAct ?? -1,
      })
    }
  }, [viewKey, currentAct])

  // 2) 消息列表增长/缩短（例如新消息到来、读档）时维护窗口
  useEffect(() => {
    const prevTotal = prevTotalRef.current
    const nextTotal = messages.length
    prevTotalRef.current = nextTotal

    if (nextTotal < prevTotal) {
      const reset = computeDefaultChatWindow(messages, currentAct, pageSize)
      isAtBottomRef.current = true
      setIsAtBottom(true)
      pendingAnchorRef.current = { kind: "bottom" }
      setWindowRange(reset)
      return
    }

    if (nextTotal > prevTotal) {
      const range = windowRangeRef.current
      const trackingTail = range.end >= prevTotal
      if (trackingTail) {
        if (isAtBottomRef.current) {
          pendingAnchorRef.current = { kind: "bottom" }
        }
        setWindowRange({ start: range.start, end: nextTotal })
      }
    }
  }, [messages, currentAct, pageSize])

  // 2.5) 原地推进章节时（例如主持人调用 advance_script 或手动应急推进）：
  //      若用户停在底部，自动收拢上一章到历史入口，仅保留新章内容（含主持人触发新章的回复）或空状态
  useEffect(() => {
    const prevAct = prevActRef.current
    prevActRef.current = currentAct
    if (
      prevAct !== undefined &&
      prevAct >= 0 &&
      currentAct !== undefined &&
      currentAct > prevAct &&
      isAtBottomRef.current
    ) {
      const nextRange = computeDefaultChatWindow(messages, currentAct, pageSize)
      pendingAnchorRef.current = { kind: "bottom" }
      setWindowRange(nextRange)
    }
  }, [currentAct, messages, pageSize])

  // 3) 玩家主动发送消息时，回到最新窗口并瞬时贴底
  useEffect(() => {
    const signal = scrollToBottomSignal ?? 0
    if (signal === prevSignalRef.current) return
    prevSignalRef.current = signal
    const nextRange = computeDefaultChatWindow(messages, currentAct, pageSize)
    isAtBottomRef.current = true
    setIsAtBottom(true)
    pendingAnchorRef.current = { kind: "bottom" }
    setWindowRange(nextRange)
  }, [scrollToBottomSignal, messages, currentAct, pageSize])

  // 4) 消费右侧边栏「章节速览」的跳转指令：定长视窗直达该章第一条对话
  useEffect(() => {
    if (!pendingJump || !jumpSessionId || pendingJump.sid !== jumpSessionId) return
    if (messages.length === 0 && currentAct === undefined) return

    clearChapterJump(pendingJump.nonce)
    const targetIndex = messages.findIndex(
      (item) => messageAct(item) === pendingJump.act,
    )
    if (targetIndex < 0) {
      toast.info(`第 ${pendingJump.act} 章暂无对话记录`)
      return
    }
    const nextRange: WindowRange = {
      start: targetIndex,
      end: Math.min(messages.length, targetIndex + pageSize),
    }
    const atTail = nextRange.end >= messages.length
    isAtBottomRef.current = false
    setIsAtBottom(false)
    pendingAnchorRef.current = { kind: "jump", targetIndex }
    setWindowRange(nextRange)
    setHighlightedIndex(targetIndex)
    if (!atTail) {
      persistCurrentView(nextRange, false, 0)
    }
  }, [
    pendingJump,
    jumpSessionId,
    messages,
    currentAct,
    pageSize,
    clearChapterJump,
    persistCurrentView,
  ])

  // 跳转高亮自动淡出
  useEffect(() => {
    if (highlightedIndex === null) return
    const timer = window.setTimeout(() => setHighlightedIndex(null), 1800)
    return () => window.clearTimeout(timer)
  }, [highlightedIndex])

  // 5) 向上加载更早 20 条（类 QQ 滚动锚定）
  const loadOlder = useCallback(() => {
    const el = scrollRef.current
    const range = windowRangeRef.current
    if (range.start <= 0) return
    const nextStart = Math.max(0, range.start - pageSize)
    if (nextStart === range.start) return
    if (el) {
      pendingAnchorRef.current = {
        kind: "prepend",
        prevScrollHeight: el.scrollHeight,
        prevScrollTop: el.scrollTop,
      }
    }
    autoLoadLockRef.current = true
    setWindowRange({ start: nextStart, end: range.end })
  }, [pageSize])

  // 6) 向下加载后续 20 条（用于从早期章节往后翻）
  const loadNewer = useCallback(() => {
    const range = windowRangeRef.current
    if (range.end >= messages.length) return
    const nextEnd = Math.min(messages.length, range.end + pageSize)
    if (nextEnd === range.end) return
    autoLoadLockRef.current = true
    setWindowRange({ start: range.start, end: nextEnd })
  }, [messages.length, pageSize])

  // 7) 回到当前章最新底部
  const jumpToLatest = useCallback(() => {
    const nextRange = computeDefaultChatWindow(messages, currentAct, pageSize)
    isAtBottomRef.current = true
    setIsAtBottom(true)
    pendingAnchorRef.current = { kind: "bottom" }
    setWindowRange(nextRange)
    persistCurrentView(nextRange, true)
  }, [messages, currentAct, pageSize, persistCurrentView])

  // 8) DOM 渲染后同步执行滚动补偿 / 恢复 / 跳转 / 贴底（零闪烁、无慢速动画）
  const tail = streaming.map((bubble) => bubble.text).join("")

  useLayoutEffect(() => {
    const el = scrollRef.current
    if (!el) return
    const anchor = pendingAnchorRef.current
    if (anchor) {
      pendingAnchorRef.current = null
      if (anchor.kind === "prepend") {
        const delta = el.scrollHeight - anchor.prevScrollHeight
        el.scrollTop = anchor.prevScrollTop + Math.max(0, delta)
        lastScrollTopRef.current = el.scrollTop
        autoLoadLockRef.current = false
        persistCurrentView(windowRangeRef.current, false, el.scrollTop)
      } else if (anchor.kind === "restore") {
        el.scrollTop = anchor.scrollTop
        lastScrollTopRef.current = el.scrollTop
        const rafId = window.requestAnimationFrame(() => {
          if (scrollRef.current) {
            scrollRef.current.scrollTop = anchor.scrollTop
            lastScrollTopRef.current = scrollRef.current.scrollTop
          }
          autoLoadLockRef.current = false
        })
        return () => window.cancelAnimationFrame(rafId)
      } else if (anchor.kind === "bottom") {
        el.scrollTop = el.scrollHeight
        lastScrollTopRef.current = el.scrollTop
        autoLoadLockRef.current = false
        persistCurrentView(windowRangeRef.current, true, el.scrollTop)
      } else if (anchor.kind === "jump") {
        const targetNode = el.querySelector<HTMLElement>(
          `[data-msg-index="${anchor.targetIndex}"]`,
        )
        if (targetNode) {
          const offsetTop =
            targetNode.getBoundingClientRect().top -
            el.getBoundingClientRect().top +
            el.scrollTop -
            16
          el.scrollTop = Math.max(0, offsetTop)
        } else {
          el.scrollTop = 0
        }
        lastScrollTopRef.current = el.scrollTop
        autoLoadLockRef.current = false
        persistCurrentView(windowRangeRef.current, false, el.scrollTop)
      }
      return
    }

    // 流式输出或压缩占位期间：仅当用户本来就贴底时跟随贴底，绝不强行打断向上翻看历史
    autoLoadLockRef.current = false
    if (isAtBottomRef.current && windowRangeRef.current.end >= messages.length) {
      el.scrollTop = el.scrollHeight
      lastScrollTopRef.current = el.scrollTop
    }
  }, [windowRange, tail, streaming.length, pending, messages.length, persistCurrentView])

  // 9) 滚动事件：维护贴底状态 + 记住 scrollTop + 类 QQ 触顶/触底自动续载
  const handleScroll = useCallback(() => {
    const el = scrollRef.current
    if (!el || pendingAnchorRef.current) return

    const currentTop = el.scrollTop
    const scrollingUp = currentTop < lastScrollTopRef.current
    const scrollingDown = currentTop > lastScrollTopRef.current
    lastScrollTopRef.current = currentTop

    const distanceToBottom = el.scrollHeight - currentTop - el.clientHeight
    const range = windowRangeRef.current
    const atBottom =
      distanceToBottom <= BOTTOM_THRESHOLD_PX && range.end >= messages.length

    if (atBottom !== isAtBottomRef.current) {
      isAtBottomRef.current = atBottom
      setIsAtBottom(atBottom)
    }
    persistCurrentView(range, atBottom, currentTop)

    // 仅在用户主动向上滚到顶部附近且存在可滚动空间时自动加载上一批历史
    if (
      scrollingUp &&
      !autoLoadLockRef.current &&
      range.start > 0 &&
      currentTop <= 64 &&
      el.scrollHeight > el.clientHeight + 24
    ) {
      loadOlder()
      return
    }

    // 用户从早期章节主动往下滚到底部附近时，自动加载后续消息
    if (
      scrollingDown &&
      !autoLoadLockRef.current &&
      range.end < messages.length &&
      distanceToBottom <= 80 &&
      el.scrollHeight > el.clientHeight + 24
    ) {
      loadNewer()
    }
  }, [messages.length, persistCurrentView, loadOlder, loadNewer])

  const clampedStart = Math.min(Math.max(0, windowRange.start), messages.length)
  const clampedEnd = Math.min(
    Math.max(clampedStart, windowRange.end),
    messages.length,
  )
  const visibleMessages = useMemo(
    () => messages.slice(clampedStart, clampedEnd),
    [messages, clampedStart, clampedEnd],
  )
  const olderCount = clampedStart
  const newerCount = Math.max(0, messages.length - clampedEnd)
  const showingTail = newerCount === 0
  const isNewChapterEmpty =
    messages.length > 0 &&
    visibleMessages.length === 0 &&
    streaming.length === 0 &&
    !pending
  const showBackToBottom =
    messages.length > 0 && (!isAtBottom || !showingTail) && !isNewChapterEmpty

  return (
    <div className="relative flex min-h-0 flex-1 flex-col">
      <div
        ref={scrollRef}
        onScroll={handleScroll}
        className={cn("min-h-0 flex-1 overflow-y-auto", className)}
      >
        {messages.length === 0 && streaming.length === 0 && !pending ? (
          emptyState
        ) : (
          <div className="space-y-4">
            {olderCount > 0 ? (
              <div className="flex justify-center">
                <button
                  type="button"
                  onClick={loadOlder}
                  className="inline-flex cursor-pointer items-center gap-1.5 rounded-full border border-border bg-surface-soft px-3 py-1 text-caption text-muted-foreground transition-colors hover:border-accent/50 hover:text-foreground"
                >
                  <History className="size-3.5" />
                  {isNewChapterEmpty
                    ? `加载上一章对话（还有 ${olderCount} 条历史）`
                    : `加载更早消息（还有 ${olderCount} 条）`}
                </button>
              </div>
            ) : null}

            {isNewChapterEmpty ? (
              <div className="flex flex-col items-center justify-center rounded-card border border-dashed border-border/80 bg-surface-soft/50 px-6 py-10 text-center">
                <p className="text-body font-medium text-foreground">
                  {currentAct !== undefined && currentAct >= 0
                    ? `第 ${currentAct} 章已开启，暂时还没有新对话`
                    : "当前章节还没有新对话"}
                </p>
                <p className="mt-1 text-caption text-muted-foreground">
                  可以直接在下方发言，或点击上方按钮展开上一章历史记录。
                </p>
              </div>
            ) : (
              <ul className="space-y-4">
                {visibleMessages.map((message, offset) => {
                  const globalIndex = clampedStart + offset
                  const act = messageAct(message)
                  const prevAct =
                    offset > 0
                      ? messageAct(visibleMessages[offset - 1])
                      : clampedStart > 0
                        ? messageAct(messages[clampedStart - 1])
                        : -1
                  const showChapterDivider =
                    act >= 0 &&
                    (offset === 0 ? prevAct >= 0 && act !== prevAct : act !== prevAct)
                  const speaker = speakerFor(message.role, playerNames, humanPid)
                  return (
                    <Fragment key={stableMessageKey(message, globalIndex)}>
                      {showChapterDivider ? <ChapterDivider act={act} /> : null}
                      <MemoChatBubble
                        message={message}
                        index={globalIndex}
                        speaker={speaker}
                        highlighted={highlightedIndex === globalIndex}
                      />
                    </Fragment>
                  )
                })}
                {showingTail
                  ? streaming.map((bubble) => (
                      <StreamingMessage key={bubble.role} bubble={bubble} />
                    ))
                  : null}
                {showingTail && pending ? <CompactingBubble label={pending} /> : null}
              </ul>
            )}

            {newerCount > 0 ? (
              <div className="flex justify-center pt-1">
                <button
                  type="button"
                  onClick={loadNewer}
                  className="inline-flex cursor-pointer items-center gap-1.5 rounded-full border border-border bg-surface-soft px-3 py-1 text-caption text-muted-foreground transition-colors hover:border-accent/50 hover:text-foreground"
                >
                  <ChevronDown className="size-3.5" />
                  继续向下加载（还有 {newerCount} 条）
                </button>
              </div>
            ) : null}
          </div>
        )}
      </div>

      {showBackToBottom ? (
        <button
          type="button"
          onClick={jumpToLatest}
          className="absolute right-5 bottom-4 z-10 inline-flex cursor-pointer items-center gap-1.5 rounded-full border border-border bg-popover/95 px-3 py-1.5 text-caption font-medium text-foreground shadow-overlay backdrop-blur-sm transition-colors hover:border-primary/60 hover:text-accent"
        >
          <ArrowDown className="size-3.5" />
          {newerCount > 0 ? `回到最新（+${newerCount} 条）` : "回到底部"}
        </button>
      ) : null}
    </div>
  )
}

//: 输入框可拖高度的下限 / 默认值（上限按视口高度动态算）
const MIN_COMPOSER_HEIGHT = 112
const DEFAULT_COMPOSER_HEIGHT = 168

function readStoredHeight(key: string | undefined, fallback: number): number {
  if (!key || typeof window === "undefined") return fallback
  try {
    const value = Number(window.localStorage.getItem(`juben-height-${key}`))
    return Number.isFinite(value) && value > 0 ? value : fallback
  } catch {
    return fallback
  }
}

function maxComposerHeight(): number {
  const viewport = typeof window === "undefined" ? 900 : window.innerHeight
  return Math.max(MIN_COMPOSER_HEIGHT + 48, Math.round(viewport * 0.62))
}

export function ChatComposer({
  value,
  onChange,
  onSend,
  onCancel,
  streaming,
  disabled,
  placeholder,
  hint,
  toolbar,
  sendLabel = "发送",
  className,
  collapsed = false,
  onToggleCollapsed,
  heightKey,
  commands = [],
}: {
  value: string
  onChange: (value: string) => void
  onSend: () => void
  onCancel: () => void
  streaming: boolean
  disabled?: boolean
  placeholder?: string
  hint?: ReactNode
  toolbar?: ReactNode
  sendLabel?: string
  className?: string
  /** 收起输入区，只留一条细栏 */
  collapsed?: boolean
  onToggleCollapsed?: () => void
  /** 记住用户拖出来的高度（localStorage 键前缀） */
  heightKey?: string
  /** 该入口可用的斜杠指令；用于 `/` 预选菜单 */
  commands?: readonly SlashCommandSpec[]
}) {
  const canSend = value.trim().length > 0 && !streaming && !disabled
  const slashMatches = useMemo(
    () => (commands.length > 0 ? matchSlashCommands(value) : []),
    [commands, value],
  )
  const [slashDismissed, setSlashDismissed] = useState(false)
  const [slashIndex, setSlashIndex] = useState(0)
  const textareaRef = useRef<HTMLTextAreaElement>(null)
  const wasCollapsed = useRef(collapsed)
  const [height, setHeight] = useState(() =>
    readStoredHeight(heightKey, DEFAULT_COMPOSER_HEIGHT),
  )
  const heightRef = useRef(height)
  useEffect(() => {
    heightRef.current = height
  }, [height])

  // 输入内容一变就重置预选状态，避免选中项停在已经不存在的候选上
  useEffect(() => {
    setSlashDismissed(false)
    setSlashIndex(0)
  }, [value])

  const slashOpen =
    !slashDismissed &&
    !collapsed &&
    !disabled &&
    !streaming &&
    slashMatches.length > 0
  const activeSlashIndex = slashOpen
    ? Math.min(slashIndex, slashMatches.length - 1)
    : 0

  // 从收起状态展开时自动聚焦，少点一下
  useEffect(() => {
    if (wasCollapsed.current && !collapsed) textareaRef.current?.focus()
    wasCollapsed.current = collapsed
  }, [collapsed])

  /** 按住上边缘拖动：往上拖变高、往下拖变矮。 */
  const startResize = (event: React.PointerEvent<HTMLElement>) => {
    if (event.button !== 0) return
    event.preventDefault()
    const startY = event.clientY
    const startHeight = heightRef.current

    const onMove = (move: PointerEvent) => {
      const next = startHeight - (move.clientY - startY)
      setHeight(Math.min(Math.max(next, MIN_COMPOSER_HEIGHT), maxComposerHeight()))
    }
    const onUp = () => {
      window.removeEventListener("pointermove", onMove)
      window.removeEventListener("pointerup", onUp)
      if (heightKey && typeof window !== "undefined") {
        try {
          window.localStorage.setItem(
            `juben-height-${heightKey}`,
            String(Math.round(heightRef.current)),
          )
        } catch {
          /* 忽略写入失败 */
        }
      }
    }
    window.addEventListener("pointermove", onMove)
    window.addEventListener("pointerup", onUp)
  }

  const handleKeyDown = (event: React.KeyboardEvent<HTMLTextAreaElement>) => {
    if (slashOpen) {
      if (event.key === "ArrowDown") {
        event.preventDefault()
        setSlashIndex((index) => (index + 1) % slashMatches.length)
        return
      }
      if (event.key === "ArrowUp") {
        event.preventDefault()
        setSlashIndex(
          (index) => (index - 1 + slashMatches.length) % slashMatches.length,
        )
        return
      }
      if ((event.key === "Enter" || event.key === "Tab") && !event.shiftKey) {
        event.preventDefault()
        const picked = slashMatches[activeSlashIndex]
        if (picked) onChange(picked.name)
        return
      }
      if (event.key === "Escape") {
        event.preventDefault()
        setSlashDismissed(true)
        return
      }
    }
    if (event.key === "Enter" && (event.metaKey || event.ctrlKey)) {
      event.preventDefault()
      if (canSend) onSend()
      return
    }
    if (event.key === "Escape" && streaming) {
      event.preventDefault()
      onCancel()
    }
  }

  if (collapsed) {
    return (
      <div
        className={cn(
          "relative rounded-card border border-border bg-card px-3 py-2",
          className,
        )}
      >
        {onToggleCollapsed ? (
          <button
            type="button"
            aria-label="展开输入框"
            onClick={onToggleCollapsed}
            className="absolute top-0 left-1/2 z-20 -translate-x-1/2 -translate-y-1/2 cursor-pointer rounded-full border border-border bg-popover p-1 text-muted-foreground shadow-overlay transition-colors hover:text-foreground"
          >
            <ChevronUp className="size-3" />
          </button>
        ) : null}
        <div className="flex items-center gap-2">
          <span className="min-w-0 flex-1 truncate text-caption text-muted-foreground">
            {placeholder ?? "输入框已收起"}
          </span>
          {streaming ? (
            <Button variant="danger" size="sm" onClick={onCancel}>
              <Square className="size-3.5" />
              停止生成
            </Button>
          ) : null}
        </div>
      </div>
    )
  }

  return (
    <div
      style={{ height }}
      className={cn(
        "group/composer relative flex flex-col rounded-card border border-border bg-card p-3",
        className,
      )}
    >
      {/* 上边缘：光标移上来就能按住上下拖动改高度 */}
      <div
        role="separator"
        aria-label="拖动调整输入框高度"
        aria-orientation="horizontal"
        onPointerDown={startResize}
        className="absolute inset-x-0 -top-1 z-10 flex h-3 cursor-ns-resize items-center justify-center"
      >
        <span className="h-[3px] w-10 rounded-full bg-border opacity-0 transition-opacity duration-[150ms] group-hover/composer:opacity-100" />
      </div>

      {/* 上边缘正中：悬停时才浮现的收起按钮 */}
      {onToggleCollapsed ? (
        <button
          type="button"
          aria-label="收起输入框"
          onPointerDown={(event) => event.stopPropagation()}
          onClick={onToggleCollapsed}
          className="absolute top-0 left-1/2 z-20 -translate-x-1/2 -translate-y-1/2 cursor-pointer rounded-full border border-border bg-popover p-1 text-muted-foreground opacity-0 shadow-overlay transition-opacity duration-[150ms] group-hover/composer:opacity-100 hover:text-foreground focus-visible:opacity-100"
        >
          <ChevronDown className="size-3" />
        </button>
      ) : null}

      {slashOpen ? (
        <SlashCommandMenu
          commands={slashMatches}
          activeIndex={activeSlashIndex}
          onHover={setSlashIndex}
          onSelect={(command) => onChange(command.name)}
        />
      ) : null}

      {toolbar ? (
        <div className="mb-2 flex flex-wrap items-center gap-2 px-1">{toolbar}</div>
      ) : null}
      <Textarea
        ref={textareaRef}
        value={value}
        disabled={disabled}
        onChange={(event) => onChange(event.target.value)}
        onKeyDown={handleKeyDown}
        placeholder={placeholder}
        className="min-h-0 flex-1 resize-none border-0 bg-transparent px-1 focus-visible:ring-0"
      />
      <div className="mt-2 flex shrink-0 items-center justify-between gap-3 px-1">
        <p className="min-w-0 text-caption text-muted-foreground">
          {hint ?? "Ctrl / Cmd + Enter 发送 · Esc 取消生成"}
        </p>
        {streaming ? (
          <Button variant="danger" size="sm" onClick={onCancel}>
            <Square className="size-3.5" />
            停止生成
          </Button>
        ) : (
          <Button variant="primary" size="sm" disabled={!canSend} onClick={onSend}>
            <Send className="size-3.5" />
            {sendLabel}
          </Button>
        )}
      </div>
    </div>
  )
}
