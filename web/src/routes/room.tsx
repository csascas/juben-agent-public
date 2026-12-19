import {
  DoorOpen,
  FastForward,
  MoreHorizontal,
  RefreshCw,
  UsersRound,
  Wifi,
  WifiOff,
} from "lucide-react"
import { useEffect, useMemo, useState } from "react"
import { Link, Navigate, Outlet, useNavigate, useParams } from "react-router-dom"
import { toast } from "sonner"

import { RoomChat } from "@/components/room/room-chat"
import { RoomClues } from "@/components/room/room-clues"
import { RoomLobby } from "@/components/room/room-lobby"
import { RoomNotes } from "@/components/room/room-notes"
import { RoomSaves } from "@/components/room/room-saves"
import { EmptyState, ErrorState, LoadingState } from "@/components/common/states"
import { Badge } from "@/components/ui/badge"
import { Button } from "@/components/ui/button"
import { Progress } from "@/components/ui/progress"
import { useAuth } from "@/lib/auth"
import {
  describeError,
  useCloseRoom,
  useLeaveRoom,
  useManualAdvanceRoom,
  useScriptName,
} from "@/lib/queries"
import { useRoomStore } from "@/lib/room-store"

export function RoomRoute() {
  const { roomId = "" } = useParams()
  const navigate = useNavigate()
  const { user } = useAuth()

  const open = useRoomStore((s) => s.open)
  const close = useRoomStore((s) => s.close)
  const refresh = useRoomStore((s) => s.refresh)
  const room = useRoomStore((s) => s.state)
  const status = useRoomStore((s) => s.status)
  const error = useRoomStore((s) => s.error)
  const connection = useRoomStore((s) => s.connection)

  const closeRoom = useCloseRoom(roomId)
  const leaveRoom = useLeaveRoom(roomId)
  const manualAdvanceRoom = useManualAdvanceRoom(roomId)
  const [ownerMenuOpen, setOwnerMenuOpen] = useState(false)
  const [confirmAdvance, setConfirmAdvance] = useState(false)
  const scriptName = useScriptName(room?.script_root)

  useEffect(() => {
    open(roomId)
    return () => close()
  }, [open, close, roomId])

  const me = user?.username ?? ""
  const isOwner = room?.owner_id === me
  const roles = useMemo(
    () =>
      Object.entries(room?.player_names ?? {})
        .map(([pid, name]) => ({ pid: Number(pid), name }))
        .sort((a, b) => a.pid - b.pid),
    [room?.player_names],
  )
  const myPid = roles.find((role) => room?.role_owners[String(role.pid)] === me)?.pid ?? null
  const myRole = roles.find((role) => role.pid === myPid)?.name ?? null

  const total = room && room.max_act >= 0 ? room.max_act + 1 : undefined

  const report = (err: unknown) => {
    const copy = describeError(err)
    toast.error(copy.title, { description: copy.description })
  }

  if (status === "loading" || (status === "idle" && !room)) {
    return <LoadingState label="进入房间…" className="py-24" />
  }

  if (status === "deleted") {
    return (
      <div className="mx-auto w-full max-w-[720px] px-4 py-16 lg:px-8">
        <EmptyState
          icon={DoorOpen}
          title="房间已被删除"
          description={error ?? "房主永久删除了这个房间，相关记录和存档已清理。"}
          action={
            <Button asChild variant="primary" size="sm">
              <Link to="/rooms">返回房间列表</Link>
            </Button>
          }
        />
      </div>
    )
  }

  if (status === "error" && !room) {
    return (
      <div className="mx-auto w-full max-w-[720px] px-4 py-16 lg:px-8">
        <ErrorState error={new Error(error ?? "加载失败")} onRetry={() => void refresh()} />
      </div>
    )
  }

  if (!room) {
    return (
      <div className="mx-auto w-full max-w-[720px] px-4 py-16 lg:px-8">
        <EmptyState
          icon={DoorOpen}
          title="进不去这个房间"
          description={error ?? "房间可能已关闭，或者你还没有加入。"}
          action={
            <Button asChild variant="primary" size="sm">
              <Link to="/rooms">返回房间列表</Link>
            </Button>
          }
        />
      </div>
    )
  }

  if (room.status === "waiting") {
    return (
      <div className="flex h-full min-h-0 w-full flex-col overflow-hidden">
        <RoomLobby room={room} me={me} />
      </div>
    )
  }

  if (room.status === "closed") {
    return (
      <div className="mx-auto w-full max-w-[720px] px-4 py-16 lg:px-8">
        <EmptyState
          icon={DoorOpen}
          title="这局已经结束了"
          description="房主关闭了这个房间，你可以在房间列表里回到它，或者开一局新的。"
          action={
            <Button asChild variant="primary" size="sm">
              <Link to="/rooms">返回房间列表</Link>
            </Button>
          }
        />
      </div>
    )
  }

  return (
    <div className="flex h-full min-h-0 w-full flex-col">
      <header className="shrink-0 border-b border-border px-6 py-4 lg:px-8">
        <div className="flex flex-wrap items-start justify-between gap-3">
          <div className="min-w-0">
            <h1 className="flex flex-wrap items-center gap-2 text-h1 text-foreground">
              《{scriptName || room.script_root}》
              <Badge
                variant={
                  room.status === "active"
                    ? "success"
                    : room.status === "waiting"
                      ? "warning"
                      : "outline"
                }
              >
                {room.status === "active"
                  ? "进行中"
                  : room.status === "waiting"
                    ? "等待开局"
                    : "已关闭"}
              </Badge>
              {isOwner ? <Badge variant="primary">房主</Badge> : null}
            </h1>
            <p className="mt-1 flex flex-wrap items-center gap-x-3 gap-y-1 text-caption text-muted-foreground">
              <span className="inline-flex items-center gap-1.5">
                <UsersRound className="size-3.5" />
                {room.member_count} 名成员
              </span>
              {myRole ? <span>你是 {myRole}</span> : <span>未选择角色</span>}
              <span className="font-mono">{room.room_id.slice(0, 8)}</span>
              <span className="inline-flex items-center gap-1.5">
                {connection === "live" ? (
                  <>
                    <Wifi className="size-3.5 text-success" />
                    实时同步中
                  </>
                ) : (
                  <>
                    <WifiOff className="size-3.5 text-warning" />
                    正在重连…
                  </>
                )}
              </span>
            </p>
          </div>

          <div className="flex shrink-0 items-center gap-2">
            {room.started && total ? (
              <span className="hidden items-center gap-2 text-caption text-muted-foreground sm:inline-flex">
                第 {room.current_act + 1} / {total} 章
                <Progress
                  className="w-24"
                  value={room.current_act + 1}
                  max={Math.max(total, 1)}
                />
              </span>
            ) : null}
            <Button variant="ghost" size="icon-sm" aria-label="刷新房间状态" onClick={() => void refresh()}>
              <RefreshCw className="size-3.5" />
            </Button>
            {isOwner && room.started && room.current_act < room.max_act ? (
              <div className="relative">
                <Button
                  variant="ghost"
                  size="icon-sm"
                  aria-label="房主应急菜单"
                  title="更多操作"
                  onClick={() => {
                    setOwnerMenuOpen((open) => !open)
                    setConfirmAdvance(false)
                  }}
                >
                  <MoreHorizontal className="size-3.5 text-muted-foreground" />
                </Button>
                {ownerMenuOpen ? (
                  <div className="absolute right-0 top-full z-20 mt-1 w-56 rounded-card border border-border bg-surface p-2 shadow-lg">
                    <p className="px-2 py-1 text-[11px] text-muted-foreground">
                      房主应急工具（仅在卡关时使用）
                    </p>
                    <Button
                      variant={confirmAdvance ? "danger" : "ghost"}
                      size="sm"
                      className="mt-1 w-full justify-start"
                      loading={manualAdvanceRoom.isPending}
                      onClick={() => {
                        if (!confirmAdvance) {
                          setConfirmAdvance(true)
                          return
                        }
                        manualAdvanceRoom.mutate("房主确认卡关应急推进", {
                          onSuccess: (res) => {
                            setConfirmAdvance(false)
                            setOwnerMenuOpen(false)
                            toast.success(`已手动推进至第 ${res.current_act} 章`)
                          },
                          onError: (err) => {
                            setConfirmAdvance(false)
                            report(err)
                          },
                        })
                      }}
                    >
                      <FastForward className="size-3.5" />
                      {confirmAdvance
                        ? `确认跳过至第 ${room.current_act + 1} 章`
                        : "应急手动推进下一章"}
                    </Button>
                  </div>
                ) : null}
              </div>
            ) : null}
            {isOwner ? (
              <Button
                variant="secondary"
                size="sm"
                loading={closeRoom.isPending}
                onClick={() =>
                  closeRoom.mutate(undefined, {
                    onSuccess: () => toast.success("房间已关闭"),
                    onError: report,
                  })
                }
              >
                关闭房间
              </Button>
            ) : (
              <Button
                variant="secondary"
                size="sm"
                loading={leaveRoom.isPending}
                onClick={() =>
                  leaveRoom.mutate(undefined, {
                    onSuccess: () => {
                      toast.success("已离开房间")
                      navigate("/rooms")
                    },
                    onError: report,
                  })
                }
              >
                离开房间
              </Button>
            )}
          </div>
        </div>
      </header>

      <div className="flex min-h-0 flex-1 flex-col overflow-hidden">
        <Outlet />
      </div>
    </div>
  )
}

export function RoomIndexRoute() {
  const room = useRoomStore((s) => s.state)

  if (room?.status !== "active") return null
  return <Navigate to="host" replace />
}

export function RoomHostRoute() {
  const room = useRoomStore((s) => s.state)
  const streaming = useRoomStore((s) => s.streaming)
  const turnActive = useRoomStore((s) => s.turnActive)
  const { user } = useAuth()
  const me = user?.username ?? ""

  if (room?.status !== "active") return null
  return <RoomChat room={room} me={me} streaming={streaming} turnActive={turnActive} />
}

export function RoomCluesRoute() {
  const room = useRoomStore((s) => s.state)
  const { user } = useAuth()
  const me = user?.username ?? ""

  const roles = useMemo(
    () =>
      Object.entries(room?.player_names ?? {})
        .map(([pid, name]) => ({ pid: Number(pid), name }))
        .sort((a, b) => a.pid - b.pid),
    [room?.player_names],
  )
  const myPid = roles.find((role) => room?.role_owners[String(role.pid)] === me)?.pid ?? null

  if (room?.status !== "active") return null
  return (
    <div className="flex min-h-0 flex-1 flex-col overflow-hidden">
      <RoomClues room={room} myPid={myPid} />
    </div>
  )
}

export function RoomNotesRoute() {
  const room = useRoomStore((s) => s.state)

  if (room?.status !== "active") return null
  return (
    <div className="flex min-h-0 flex-1 flex-col overflow-hidden">
      <RoomNotes room={room} />
    </div>
  )
}

export function RoomSavesRoute() {
  const room = useRoomStore((s) => s.state)

  if (room?.status !== "active") return null
  return (
    <div className="min-h-0 flex-1 overflow-y-auto">
      <RoomSaves room={room} />
    </div>
  )
}
