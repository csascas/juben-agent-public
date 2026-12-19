import {
  BarChart3,
  BookOpen,
  LayoutGrid,
  LibraryBig,
  MessagesSquare,
  MessageSquareQuote,
  Network,
  ScrollText,
  Settings,
  StickyNote,
  UsersRound,
} from "lucide-react"
import type { LucideIcon } from "lucide-react"
import { Link, useLocation } from "react-router-dom"

import { ThemeToggle } from "@/components/common/theme-toggle"
import { Tooltip, TooltipContent, TooltipTrigger } from "@/components/ui/tooltip"
import { useAuth } from "@/lib/auth"
import { useRelationSuggestions, useRoomRelationSuggestions } from "@/lib/queries"
import { useRoomStore } from "@/lib/room-store"
import { cn } from "@/lib/utils"

function RailItem({
  to,
  icon: Icon,
  label,
  end = false,
  badgeCount = 0,
}: {
  to: string
  icon: LucideIcon
  label: string
  end?: boolean
  badgeCount?: number
}) {
  const location = useLocation()
  const active = end
    ? location.pathname === to
    : location.pathname === to || location.pathname.startsWith(`${to}/`)

  return (
    <Tooltip>
      <TooltipTrigger asChild>
        <Link
          to={to}
          aria-label={label}
          aria-current={active ? "page" : undefined}
          className={cn(
            "relative grid size-10 place-items-center rounded-control transition-colors duration-[120ms] outline-none",
            active
              ? "bg-card text-foreground shadow-[inset_0_0_0_1px_var(--border)]"
              : "text-muted-foreground hover:bg-card/70 hover:text-foreground",
          )}
        >
          <Icon className="size-[18px]" />
          {badgeCount > 0 ? (
            <span className="absolute -top-0.5 -right-0.5 grid min-w-4 place-items-center rounded-full bg-primary px-1 text-[10px] leading-4 font-semibold text-primary-foreground shadow-sm">
              {badgeCount > 9 ? "9+" : badgeCount}
            </span>
          ) : null}
          {active ? (
            <span className="absolute top-1/2 -left-4 h-5 w-[3px] -translate-y-1/2 rounded-r-full bg-primary" />
          ) : null}
        </Link>
      </TooltipTrigger>
      <TooltipContent side="right">{label}</TooltipContent>
    </Tooltip>
  )
}

function RailButton({
  icon: Icon,
  label,
  onClick,
}: {
  icon: LucideIcon
  label: string
  onClick: () => void
}) {
  return (
    <Tooltip>
      <TooltipTrigger asChild>
        <button
          type="button"
          onClick={onClick}
          aria-label={label}
          className="grid size-10 place-items-center rounded-control text-muted-foreground transition-colors duration-[120ms] outline-none hover:bg-card/70 hover:text-foreground"
        >
          <Icon className="size-[18px]" />
        </button>
      </TooltipTrigger>
      <TooltipContent side="right">{label}</TooltipContent>
    </Tooltip>
  )
}

/**
 * 左侧 72px 图标栏 —— 全站唯一导航，任何页面都在，不随路由增减。
 * 顺序：对局列表 /（对局内）主持人 · 讨论区 · 线索 · 笔记 · 存档 / 设置 · 服务与统计。
 *
 * 「设置」是抽屉入口（按钮，不改路由），`/settings` 仍保留为深链回退。
 */
export function IconRail({
  sid,
  roomId,
  onOpenSettings,
}: {
  sid?: string
  roomId?: string
  onOpenSettings: () => void
}) {
  const { isAdmin } = useAuth()
  const roomStatus = useRoomStore((state) => state.state?.status)
  const sessionSuggestions = useRelationSuggestions(!roomId ? sid : undefined)
  const roomSuggestions = useRoomRelationSuggestions(
    roomId,
    Boolean(roomId && roomStatus === "active"),
  )
  const pendingSuggestionsCount = (
    roomId ? roomSuggestions.data : sessionSuggestions.data
  )?.filter((item) => item.status === "pending").length ?? 0

  return (
    <nav
      aria-label="主导航"
      className="flex w-[72px] shrink-0 flex-col items-center gap-1 border-r border-border bg-sidebar py-3"
    >
      <Link
        to="/dashboard"
        aria-label="Dashboard · 剧本库"
        className="mb-3 grid size-10 place-items-center rounded-[12px] bg-primary text-primary-foreground transition-opacity hover:opacity-90"
      >
        <svg
          viewBox="0 0 24 24"
          className="size-[22px]"
          fill="none"
          strokeWidth="1.6"
          stroke="currentColor"
          strokeLinecap="round"
          strokeLinejoin="round"
        >
          <path d="M4 5.5A2.5 2.5 0 0 1 6.5 3H19v15H6.5A2.5 2.5 0 0 0 4 20.5z" />
          <path d="M19 18v3H6.5A2.5 2.5 0 0 1 4 18.5" />
          <path d="M9 8h6M9 11.5h4" />
        </svg>
      </Link>

      <RailItem to="/dashboard" icon={LibraryBig} label="Dashboard · 剧本库" />
      <RailItem to="/rooms" icon={UsersRound} label="联机房间" end />
      <RailItem to="/sessions" icon={LayoutGrid} label="全部对局" />

      {roomId ? (
        <div className="mt-2 flex flex-col items-center gap-1 border-t border-border pt-2">
          <RailItem
            to={`/rooms/${roomId}/host`}
            icon={MessageSquareQuote}
            label="玩家与主持人"
          />
          <RailItem
            to={`/rooms/${roomId}/clues`}
            icon={ScrollText}
            label="已知线索"
          />
          <RailItem
            to={`/rooms/${roomId}/relations`}
            icon={Network}
            label={
              pendingSuggestionsCount > 0
                ? `人物关系板（${pendingSuggestionsCount} 份待审核草案）`
                : "人物关系板"
            }
            badgeCount={pendingSuggestionsCount}
          />
          <RailItem
            to={`/rooms/${roomId}/notes`}
            icon={StickyNote}
            label="玩家笔记"
          />
          <RailItem
            to={`/rooms/${roomId}/saves`}
            icon={BookOpen}
            label="存档管理"
          />
        </div>
      ) : sid ? (
        <div className="mt-2 flex flex-col items-center gap-1 border-t border-border pt-2">
          <RailItem to={`/sessions/${sid}/host`} icon={MessageSquareQuote} label="玩家与主持人" />
          <RailItem to={`/sessions/${sid}/discuss`} icon={MessagesSquare} label="玩家讨论区" />
          <RailItem to={`/sessions/${sid}/clues`} icon={ScrollText} label="已知线索" />
          <RailItem
            to={`/sessions/${sid}/relations`}
            icon={Network}
            label={
              pendingSuggestionsCount > 0
                ? `人物关系板（${pendingSuggestionsCount} 份待审核草案）`
                : "人物关系板"
            }
            badgeCount={pendingSuggestionsCount}
          />
          <RailItem to={`/sessions/${sid}/notes`} icon={StickyNote} label="玩家笔记" />
          <RailItem to={`/sessions/${sid}/saves`} icon={BookOpen} label="存档管理" />
        </div>
      ) : null}

      <div className="mt-auto flex flex-col items-center gap-1">
        {isAdmin ? (
          <RailButton icon={Settings} label="设置" onClick={onOpenSettings} />
        ) : null}
        <RailItem to="/stats" icon={BarChart3} label="服务与统计" />
        <ThemeToggle />
      </div>
    </nav>
  )
}
