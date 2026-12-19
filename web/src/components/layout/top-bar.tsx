import {
  ChevronDown,
  LogOut,
  Menu,
  PanelRightClose,
  PanelRightOpen,
  Play,
  Radio,
  UserRound,
  UsersRound,
  WifiOff,
} from "lucide-react"
import { Link } from "react-router-dom"

import { StatusDot } from "@/components/common/status-dot"
import { Button } from "@/components/ui/button"
import { Progress } from "@/components/ui/progress"
import { Tooltip, TooltipContent, TooltipTrigger } from "@/components/ui/tooltip"
import { useAuth } from "@/lib/auth"
import { useCollapsed } from "@/lib/collapse"
import { useBootstrap, useHealth, useScriptName, useSession } from "@/lib/queries"
import { useRoomStore } from "@/lib/room-store"
import { cn } from "@/lib/utils"

function SessionUser() {
  const { user, isAdmin, logout } = useAuth()
  if (!user) return null

  return (
    <>
      <span className="hidden max-w-40 items-center gap-1.5 truncate rounded-full border border-border bg-surface-soft px-2.5 py-1 text-caption text-muted-foreground lg:inline-flex">
        <UserRound className="size-3.5 shrink-0" />
        <span className="truncate">{user.local_mode ? "本地模式" : user.username}</span>
        {isAdmin && !user.local_mode ? <span className="shrink-0 text-accent">· 管理员</span> : null}
      </span>
      {!user.local_mode ? (
        <Tooltip>
          <TooltipTrigger asChild>
            <Button
              variant="ghost"
              size="icon-sm"
              aria-label="退出登录"
              onClick={() => void logout()}
            >
              <LogOut className="size-3.5" />
            </Button>
          </TooltipTrigger>
          <TooltipContent>退出登录</TooltipContent>
        </Tooltip>
      ) : null}
    </>
  )
}

function HealthChip() {
  const health = useHealth()
  const online = health.isSuccess
  const configured = health.data?.api_configured
  const apiStatus = health.data?.api_status

  if (health.isPending) {
    return (
      <span className="inline-flex h-6 w-24 animate-pulse-soft rounded-full border border-border bg-surface-soft" />
    )
  }

  const isApiBroken =
    online &&
    configured &&
    (apiStatus === "auth_error" || apiStatus === "quota_error" || apiStatus === "error")

  const dotTone = !online
    ? "offline"
    : !configured
      ? "warning"
      : isApiBroken
        ? "offline"
        : "online"

  const label = !online
    ? "未连接"
    : !configured
      ? "未配置 API"
      : apiStatus === "auth_error"
        ? "Key 失效"
        : apiStatus === "quota_error"
          ? "额度不足"
          : apiStatus === "error"
            ? "API 异常"
            : apiStatus === "ok"
              ? "已连接"
              : "已配置"

  const tip = !online
    ? "无法连接本地后端，请确认它已启动"
    : !configured
      ? "后端已启动，但还没配置 API Key / 模型 / Base URL"
      : isApiBroken
        ? health.data?.api_error_message || "上游模型接口异常，请到设置检查 Key 或额度"
        : apiStatus === "ok"
          ? `后端与模型接口均已验证可用，当前 ${health.data?.sessions ?? 0} 个会话`
          : `后端已配置模型（尚未验证 Key 与额度），当前 ${health.data?.sessions ?? 0} 个会话`

  return (
    <>
      <Tooltip>
        <TooltipTrigger asChild>
          <span
            className={cn(
              "inline-flex h-6 items-center gap-2 rounded-full border px-2.5 text-caption",
              isApiBroken
                ? "border-danger/45 bg-danger/10 text-danger"
                : "border-border bg-surface-soft text-muted-foreground",
            )}
          >
            <StatusDot tone={dotTone} pulse={health.isFetching} />
            {label}
          </span>
        </TooltipTrigger>
        <TooltipContent>{tip}</TooltipContent>
      </Tooltip>
      {!online ? <WifiOff className="size-4 shrink-0 text-danger" /> : null}
    </>
  )
}

/**
 * 顶栏：左边是当前对局与章节进度，右边是服务状态、开局入口与账号。
 * 可以向上折叠成一条细栏（状态记在本地），给聊天区让出阅读空间。
 */
export function TopBar({
  sid,
  roomId,
  onOpenMenu,
  showInfoToggle = false,
  infoOpen = false,
  onToggleInfo,
}: {
  sid?: string
  roomId?: string
  onOpenMenu: () => void
  showInfoToggle?: boolean
  infoOpen?: boolean
  onToggleInfo?: () => void
}) {
  const activeSid = roomId ? undefined : sid
  const session = useSession(activeSid)
  const bootstrap = useBootstrap(activeSid)
  const room = useRoomStore((state) => state.state)
  const { open, toggle } = useCollapsed("topbar")
  const state = session.data
  const scriptRoot = roomId ? room?.script_root : state?.script_root
  const scriptName = useScriptName(scriptRoot)

  const maxAct = roomId ? room?.max_act ?? 0 : bootstrap.data?.max_act ?? 0
  const currentAct = roomId ? room?.current_act ?? -1 : state?.current_act ?? -1
  const started = roomId ? Boolean(room?.started) : Boolean(state?.started)
  const playerCount = roomId
    ? room?.member_count ?? 0
    : started
      ? (state?.ai_player_ids.length ?? 0) + 1
      : 0
  const chapterLabel = started
    ? `第 ${currentAct + 1} / ${maxAct + 1} 章`
    : "尚未开局"
  const hasGameContext = Boolean(sid || roomId)
  const primaryTo = roomId
    ? "/rooms"
    : sid
      ? started
        ? `/sessions/${sid}/host`
        : `/sessions/${sid}/start`
      : "/dashboard"
  const primaryLabel = roomId
    ? "房间列表"
    : sid
      ? started
        ? "继续对局"
        : "开局 / 选择角色"
      : "开始对局"

  return (
    <header
      className={cn(
        "flex shrink-0 items-center gap-3 border-b border-border bg-background/85 px-4 backdrop-blur transition-[height] duration-[180ms] ease-out-soft lg:px-6",
        open ? "h-14" : "h-9",
      )}
    >
      <Button
        variant="ghost"
        size="icon-sm"
        className="lg:hidden"
        onClick={onOpenMenu}
        aria-label="打开导航"
      >
        <Menu className="size-4" />
      </Button>

      <div className="flex min-w-0 flex-1 items-center gap-3">
        {hasGameContext ? (
          open ? (
            <>
              <div className="min-w-0">
                <p className="truncate text-body font-medium text-foreground">
                  《{scriptName || "载入中…"}》
                </p>
                <p className="text-[11px] text-muted-foreground">{chapterLabel}</p>
              </div>
              <div className="hidden w-40 max-w-40 shrink-0 sm:block">
                <Progress
                  value={started ? currentAct + 1 : 0}
                  max={Math.max(maxAct + 1, 1)}
                />
              </div>
            </>
          ) : (
            <p className="min-w-0 truncate text-caption text-muted-foreground">
              《{scriptName || "…"}》 · {chapterLabel}
            </p>
          )
        ) : (
          <p className="truncate text-body font-semibold text-foreground">
            剧本杀主持人助手
          </p>
        )}
      </div>

      <div className="flex shrink-0 items-center gap-1.5">
        {open && started ? (
          <span className="hidden items-center gap-1.5 rounded-full border border-border bg-surface-soft px-2.5 py-1 text-caption text-muted-foreground md:inline-flex">
            <Radio className="size-3.5" />
            {roomId ? `${playerCount} 名成员` : `${playerCount} 玩家在场`}
          </span>
        ) : null}
        <HealthChip />
        <Button asChild variant="primary" size="sm">
          <Link to={primaryTo}>
            {roomId ? <UsersRound className="size-4" /> : <Play className="size-4" />}
            <span className="hidden sm:inline">{primaryLabel}</span>
          </Link>
        </Button>
        <SessionUser />

        {showInfoToggle && onToggleInfo ? (
          <Tooltip>
            <TooltipTrigger asChild>
              <Button
                variant={infoOpen ? "secondary" : "ghost"}
                size="icon-sm"
                onClick={onToggleInfo}
                aria-expanded={infoOpen}
                aria-label={infoOpen ? "收起对局速览" : "展开对局速览"}
              >
                {infoOpen ? (
                  <PanelRightClose className="size-3.5" />
                ) : (
                  <PanelRightOpen className="size-3.5" />
                )}
              </Button>
            </TooltipTrigger>
            <TooltipContent>
              {infoOpen ? "收起对局速览" : "展开对局速览"}
            </TooltipContent>
          </Tooltip>
        ) : null}

        <Tooltip>
          <TooltipTrigger asChild>
            <Button
              variant="ghost"
              size="icon-sm"
              onClick={toggle}
              aria-expanded={open}
              aria-label={open ? "折叠顶栏" : "展开顶栏"}
            >
              <ChevronDown
                className={cn(
                  "size-3.5 transition-transform duration-[180ms]",
                  !open && "-rotate-90",
                )}
              />
            </Button>
          </TooltipTrigger>
          <TooltipContent>{open ? "向上折叠顶栏" : "展开顶栏"}</TooltipContent>
        </Tooltip>
      </div>
    </header>
  )
}
