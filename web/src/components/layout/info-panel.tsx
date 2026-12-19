import { BookOpen, ChevronDown, ScrollText, Users } from "lucide-react"
import { useEffect, useRef, useState } from "react"
import { useMatch, useNavigate } from "react-router-dom"

import { useCollapsed } from "@/lib/collapse"
import { useChapterTitles, useSession } from "@/lib/queries"
import { cn } from "@/lib/utils"
import { useViewStateStore } from "@/lib/view-state-store"

const MIN_PANEL_WIDTH = 216
const DEFAULT_PANEL_WIDTH = 248
const STORAGE_KEY = "juben-size-info-panel-v2"

function readStoredWidth(): number {
  if (typeof window === "undefined") return DEFAULT_PANEL_WIDTH
  try {
    const value = Number(window.localStorage.getItem(STORAGE_KEY))
    return Number.isFinite(value) && value >= MIN_PANEL_WIDTH
      ? value
      : DEFAULT_PANEL_WIDTH
  } catch {
    return DEFAULT_PANEL_WIDTH
  }
}

function maxPanelWidth(): number {
  const viewport = typeof window === "undefined" ? 1440 : window.innerWidth
  return Math.max(MIN_PANEL_WIDTH + 80, Math.round(viewport * 0.36))
}

/**
 * 对局速览主体内容（供桌面右侧栏与窄屏抽屉共用）。
 *
 * 精简为两块高频信息：
 * 1. 章节跳转（主体置顶）：点击跳到该章第一条对话，悬停右侧小图标可直达该章已知线索；
 * 2. 在场角色（底部紧凑可折叠胶囊区）：不拉长页面高度。
 */
export function InfoPanelBody({
  sid,
  onActionDone,
}: {
  sid?: string
  onActionDone?: () => void
}) {
  const session = useSession(sid)
  const state = session.data
  const started = Boolean(state?.started)
  const act = state?.current_act ?? -1

  const navigate = useNavigate()
  const hostMatch = useMatch("/sessions/:sid/host")
  const discussMatch = useMatch("/sessions/:sid/discuss")
  const requestChapterJump = useViewStateStore((s) => s.requestChapterJump)
  const { open: playersOpen, toggle: togglePlayers } = useCollapsed(
    "info-panel-players",
    true,
  )

  const handleJumpToChapterDialogue = (chapter: number) => {
    if (!sid) return
    requestChapterJump(sid, chapter)
    if (!hostMatch && !discussMatch) {
      const targetTab =
        useViewStateStore.getState().lastChatTabBySession[sid] ?? "host"
      navigate(`/sessions/${sid}/${targetTab}`)
    }
    onActionDone?.()
  }

  const handleOpenChapterClue = (chapter: number) => {
    if (!sid) return
    navigate(`/sessions/${sid}/clues/${chapter}`)
    onActionDone?.()
  }

  // 已解锁章节，新的排在最前，方便快速跳转
  const unlocked = started
    ? Array.from({ length: act + 1 }, (_, index) => act - index)
    : []
  const titles = useChapterTitles(sid, unlocked)

  const players = state
    ? Object.entries(state.player_names)
        .map(([pid, name]) => ({
          pid: Number(pid),
          name,
          isHuman: Number(pid) === state.human_player_id,
        }))
        .sort((a, b) => a.pid - b.pid)
    : []

  return (
    <div className="flex min-h-0 flex-1 flex-col">
      {/* 章节跳转（主体置顶） */}
      <section className="flex min-h-0 flex-1 flex-col px-2.5 pt-3 pb-2">
        <div className="mb-1.5 flex items-center gap-1.5 px-1.5 text-[11px] font-medium text-muted-foreground">
          <ScrollText className="size-3.5 shrink-0" />
          <span>章节跳转</span>
          {started ? (
            <span className="ml-auto font-normal text-muted-foreground/80">
              {unlocked.length} 章
            </span>
          ) : null}
        </div>

        <div className="min-h-0 flex-1 overflow-y-auto">
          {!started ? (
            <p className="px-1.5 py-2 text-caption text-muted-foreground">
              开局后显示已解锁章节
            </p>
          ) : (
            <ul className="space-y-0.5">
              {unlocked.map((chapter, index) => {
                const title = titles[index]?.data?.title
                const isCurrent = chapter === act
                return (
                  <li
                    key={chapter}
                    className="group relative flex items-center"
                  >
                    <button
                      type="button"
                      title={`跳转到第 ${chapter} 章第一条对话`}
                      onClick={() => handleJumpToChapterDialogue(chapter)}
                      className={cn(
                        "flex w-full cursor-pointer items-center gap-2 rounded-control py-1.5 pr-7 pl-2 text-left text-[12px] transition-colors duration-[120ms]",
                        isCurrent
                          ? "bg-primary/12 font-medium text-foreground"
                          : "text-muted-foreground hover:bg-surface-soft hover:text-foreground",
                      )}
                    >
                      <span
                        className={cn(
                          "size-1.5 shrink-0 rounded-full",
                          isCurrent ? "bg-primary" : "bg-border",
                        )}
                      />
                      <span className="shrink-0 font-mono text-[11px] text-muted-foreground">
                        {String(chapter).padStart(2, "0")}
                      </span>
                      <span className="min-w-0 flex-1 truncate">
                        {title || `第 ${chapter} 章`}
                      </span>
                    </button>

                    <button
                      type="button"
                      title={`查看第 ${chapter} 章已知线索`}
                      aria-label={`查看第 ${chapter} 章已知线索`}
                      onClick={(event) => {
                        event.stopPropagation()
                        handleOpenChapterClue(chapter)
                      }}
                      className="absolute right-1 grid size-6 cursor-pointer place-items-center rounded-control text-muted-foreground opacity-0 transition-opacity hover:bg-card hover:text-foreground group-hover:opacity-100 focus-visible:opacity-100"
                    >
                      <BookOpen className="size-3" />
                    </button>
                  </li>
                )
              })}
            </ul>
          )}
        </div>
      </section>

      {/* 在场角色（底部紧凑可折叠胶囊区） */}
      <section className="shrink-0 border-t border-border/80 px-2.5 py-2.5">
        <button
          type="button"
          onClick={togglePlayers}
          className="flex w-full cursor-pointer items-center gap-1.5 rounded-control px-1.5 py-1 text-[11px] font-medium text-muted-foreground transition-colors hover:text-foreground"
        >
          <Users className="size-3.5 shrink-0" />
          <span>在场角色</span>
          <span className="text-muted-foreground/75">· {players.length}</span>
          <ChevronDown
            className={cn(
              "ml-auto size-3.5 transition-transform duration-150",
              !playersOpen && "-rotate-90",
            )}
          />
        </button>

        {playersOpen ? (
          players.length === 0 ? (
            <p className="mt-1 px-1.5 text-[11px] text-muted-foreground">
              开局后显示
            </p>
          ) : (
            <div className="mt-1.5 flex flex-wrap gap-1.5 px-1">
              {players.map((player) => (
                <span
                  key={player.pid}
                  title={player.isHuman ? `${player.name}（你）` : `${player.name}（AI）`}
                  className={cn(
                    "inline-flex max-w-full items-center gap-1.5 rounded-full border px-2 py-0.5 text-[11px]",
                    player.isHuman
                      ? "border-primary/40 bg-primary/10 font-medium text-foreground"
                      : "border-border bg-surface-soft/75 text-muted-foreground",
                  )}
                >
                  <span
                    className={cn(
                      "size-1.5 shrink-0 rounded-full",
                      player.isHuman ? "bg-primary" : "bg-muted-foreground/50",
                    )}
                  />
                  <span className="truncate">{player.name}</span>
                  {player.isHuman ? (
                    <span className="shrink-0 text-[10px] text-primary">你</span>
                  ) : null}
                </span>
              ))}
            </div>
          )
        ) : null}
      </section>
    </div>
  )
}

/**
 * 聊天页右侧精简速览面板（桌面端 `xl+`，默认 248px，左边缘可拖动改宽）。
 * 展开/收起统一由顶栏开关控制，状态持久化在浏览器本地。
 */
export function InfoPanel({ sid }: { sid?: string }) {
  const [width, setWidth] = useState(readStoredWidth)
  const widthRef = useRef(width)
  useEffect(() => {
    widthRef.current = width
  }, [width])

  const startResize = (event: React.PointerEvent<HTMLElement>) => {
    if (event.button !== 0) return
    event.preventDefault()
    const startX = event.clientX
    const startWidth = widthRef.current

    const onMove = (move: PointerEvent) => {
      const next = startWidth + (startX - move.clientX)
      setWidth(Math.min(Math.max(next, MIN_PANEL_WIDTH), maxPanelWidth()))
    }
    const onUp = () => {
      window.removeEventListener("pointermove", onMove)
      window.removeEventListener("pointerup", onUp)
      try {
        window.localStorage.setItem(
          STORAGE_KEY,
          String(Math.round(widthRef.current)),
        )
      } catch {
        /* 忽略写入失败 */
      }
    }
    window.addEventListener("pointermove", onMove)
    window.addEventListener("pointerup", onUp)
  }

  return (
    <aside
      aria-label="对局速览"
      style={{ width }}
      className="group/panel relative hidden shrink-0 flex-col border-l border-border bg-card/35 xl:flex"
    >
      {/* 左边缘拖拽条 */}
      <div
        role="separator"
        aria-label="拖动调整面板宽度"
        aria-orientation="vertical"
        onPointerDown={startResize}
        className="absolute inset-y-0 -left-1 z-10 flex w-2.5 cursor-ew-resize items-center justify-center"
      >
        <span className="h-8 w-[2px] rounded-full bg-border opacity-0 transition-opacity duration-[150ms] group-hover/panel:opacity-100" />
      </div>

      <InfoPanelBody sid={sid} />
    </aside>
  )
}
