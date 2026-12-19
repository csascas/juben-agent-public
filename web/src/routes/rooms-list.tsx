import { ChevronRight, KeyRound, Plus, RefreshCw, Trash2, UsersRound } from "lucide-react"
import { useState } from "react"
import { useNavigate } from "react-router-dom"
import { toast } from "sonner"

import { EmptyState, ErrorState, LoadingRows } from "@/components/common/states"
import { Badge } from "@/components/ui/badge"
import { Button } from "@/components/ui/button"
import { Card } from "@/components/ui/card"
import {
  Dialog,
  DialogContent,
  DialogDescription,
  DialogFooter,
  DialogHeader,
  DialogTitle,
} from "@/components/ui/dialog"
import { Input } from "@/components/ui/input"
import { Label } from "@/components/ui/label"
import { Progress } from "@/components/ui/progress"
import type { RoomSummary } from "@/lib/api-types"
import { useAuth } from "@/lib/auth"
import { formatRelative } from "@/lib/format"
import {
  describeError,
  useCreateRoom,
  useDeleteRoom,
  useJoinRoom,
  useRooms,
  useScripts,
} from "@/lib/queries"
import { cn } from "@/lib/utils"

export const ROOM_STATUS_META: Record<
  string,
  { label: string; variant: "neutral" | "success" | "warning" | "outline" }
> = {
  waiting: { label: "等待中", variant: "warning" },
  active: { label: "进行中", variant: "success" },
  closed: { label: "已关闭", variant: "outline" },
}

function RoomCard({
  room,
  scriptName,
  username,
  onEnter,
  onDelete,
}: {
  room: RoomSummary
  scriptName: string
  username: string
  onEnter: (room: RoomSummary) => void
  onDelete: (room: RoomSummary) => void
}) {
  const meta = ROOM_STATUS_META[room.status] ?? {
    label: room.status,
    variant: "neutral" as const,
  }
  const isOwner = room.owner_id === username
  const myPid = Object.entries(room.role_owners).find(
    ([, owner]) => owner === username,
  )?.[0]
  const myRole =
    myPid !== undefined ? room.player_names[myPid] ?? `角色 ${myPid}` : null

  const total = room.max_act >= 0 ? room.max_act + 1 : undefined
  const done = room.started ? room.current_act + 1 : 0

  return (
    <Card
      className={cn(
        "flex cursor-pointer flex-col gap-4 p-5 transition-colors duration-[180ms] hover:border-accent/45",
        room.status === "closed" && "opacity-70",
      )}
      onClick={() => onEnter(room)}
    >
      <div className="flex items-start justify-between gap-3">
        <div className="min-w-0">
          <h2 className="truncate text-h2 text-card-foreground">
            《{scriptName}》
          </h2>
          <p className="mt-0.5 font-mono text-caption text-muted-foreground">
            {room.room_id.slice(0, 8)}
          </p>
        </div>
        <div className="flex shrink-0 items-center gap-1.5">
          {isOwner ? <Badge variant="primary">房主</Badge> : null}
          <Badge variant={meta.variant}>{meta.label}</Badge>
          {isOwner ? (
            <Button
              variant="ghost"
              size="icon-sm"
              aria-label="删除房间"
              title="删除房间"
              onClick={(event) => {
                event.stopPropagation()
                onDelete(room)
              }}
            >
              <Trash2 className="size-3.5 text-danger" />
            </Button>
          ) : null}
        </div>
      </div>

      <div className="grid grid-cols-2 gap-2 text-caption">
        <div className="rounded-control border border-border bg-surface-soft px-2.5 py-2">
          <p className="text-muted-foreground">成员</p>
          <p className="mt-0.5 flex items-center gap-1.5 text-foreground">
            <UsersRound className="size-3.5" />
            {room.member_count} 人
          </p>
        </div>
        <div className="rounded-control border border-border bg-surface-soft px-2.5 py-2">
          <p className="text-muted-foreground">我的角色</p>
          <p className="mt-0.5 truncate text-foreground">{myRole ?? "未选择"}</p>
        </div>
      </div>

      <div>
        <div className="flex items-center justify-between text-caption text-muted-foreground">
          <span>
            进度 {room.started ? `${done}/${total ?? "?"}` : "未开局"}
            {total ? " 章" : ""}
          </span>
          <span>{formatRelative(room.updated_at)}</span>
        </div>
        <Progress
          className="mt-2"
          value={done}
          max={Math.max(total ?? 1, 1)}
          tone={room.status === "closed" ? "warning" : "primary"}
        />
      </div>

      <div className="mt-auto flex items-center justify-between border-t border-border pt-3">
        <span className="text-caption text-muted-foreground">
          {room.status === "waiting" ? "等待房主开局" : "点击进入房间"}
        </span>
        <span className="inline-flex items-center gap-1 text-caption text-accent">
          进入
          <ChevronRight className="size-3.5" />
        </span>
      </div>
    </Card>
  )
}

export function RoomsListRoute() {
  const navigate = useNavigate()
  const { user } = useAuth()
  const rooms = useRooms()
  const createRoom = useCreateRoom()
  const joinRoom = useJoinRoom()
  const deleteRoom = useDeleteRoom()
  const scriptsQuery = useScripts()
  const scripts = rooms.data ?? []

  const scriptName = (root: string) =>
    scriptsQuery.data?.find((item) => item.script_root === root)?.name ?? root

  const [createOpen, setCreateOpen] = useState(false)
  const [selectedScriptRoot, setSelectedScriptRoot] = useState("")
  const [joinOpen, setJoinOpen] = useState(false)
  const [code, setCode] = useState("")
  const [pendingDelete, setPendingDelete] = useState<RoomSummary | null>(null)

  const availableScripts = scriptsQuery.data ?? []
  const effectiveScriptRoot =
    selectedScriptRoot || availableScripts[0]?.script_root || ""

  const handleCreate = () => {
    createRoom.mutate(
      effectiveScriptRoot ? { script_root: effectiveScriptRoot } : {},
      {
        onSuccess: (room) => {
          setCreateOpen(false)
          toast.success("房间已创建", { description: "把邀请码发给你的朋友。" })
          navigate(`/rooms/${room.room_id}`)
        },
        onError: (error) => {
          const copy = describeError(error)
          toast.error(copy.title, { description: copy.description })
        },
      },
    )
  }

  const handleJoin = () => {
    const trimmed = code.trim()
    if (!trimmed) return
    joinRoom.mutate(trimmed, {
      onSuccess: (room) => {
        setJoinOpen(false)
        setCode("")
        toast.success("已加入房间")
        navigate(`/rooms/${room.room_id}`)
      },
      onError: (error) => {
        const copy = describeError(error)
        toast.error(copy.title, { description: copy.description })
      },
    })
  }

  const handleDelete = () => {
    const target = pendingDelete
    if (!target) return
    deleteRoom.mutate(target.room_id, {
      onSuccess: () => {
        setPendingDelete(null)
        toast.success("房间已删除")
      },
      onError: (error) => {
        const copy = describeError(error)
        toast.error(copy.title, { description: copy.description })
      },
    })
  }

  return (
    <div className="mx-auto w-full max-w-[1440px] px-4 py-7 lg:px-8">
      <header className="flex flex-wrap items-end justify-between gap-4">
        <div>
          <h1 className="text-display text-foreground">联机房间</h1>
          <p className="mt-1 text-caption text-muted-foreground">
            和朋友开一局：每人扮演一个角色，各自只看自己的剧本，发言实时同步。
          </p>
        </div>
        <div className="flex items-center gap-2">
          <Button
            variant="secondary"
            size="sm"
            onClick={() => void rooms.refetch()}
            disabled={rooms.isFetching}
          >
            <RefreshCw className={rooms.isFetching ? "size-3.5 animate-spin" : "size-3.5"} />
            刷新
          </Button>
          <Button variant="secondary" size="sm" onClick={() => setJoinOpen(true)}>
            <KeyRound className="size-4" />
            用邀请码加入
          </Button>
          <Button variant="primary" size="sm" onClick={() => setCreateOpen(true)}>
            <Plus className="size-4" />
            创建房间
          </Button>
        </div>
      </header>

      <div className="mt-6">
        {rooms.isPending ? (
          <LoadingRows
            rows={3}
            className="md:grid md:grid-cols-2 md:gap-4 md:space-y-0 xl:grid-cols-3"
          />
        ) : rooms.isError ? (
          <ErrorState error={rooms.error} onRetry={() => void rooms.refetch()} />
        ) : scripts.length === 0 ? (
          <EmptyState
            icon={UsersRound}
            title="还没有加入任何房间"
            description="创建一个房间并把邀请码发给朋友，或者用别人给你的邀请码加入。"
            action={
              <div className="flex gap-2">
                <Button variant="secondary" size="sm" onClick={() => setJoinOpen(true)}>
                  <KeyRound className="size-4" />
                  用邀请码加入
                </Button>
                <Button variant="primary" size="sm" onClick={() => setCreateOpen(true)}>
                  <Plus className="size-4" />
                  创建房间
                </Button>
              </div>
            }
          />
        ) : (
          <div className="grid gap-4 md:grid-cols-2 xl:grid-cols-3">
            {scripts.map((room) => (
              <RoomCard
                key={room.room_id}
                room={room}
                scriptName={scriptName(room.script_root)}
                username={user?.username ?? ""}
                onEnter={(target) => navigate(`/rooms/${target.room_id}`)}
                onDelete={setPendingDelete}
              />
            ))}
          </div>
        )}
      </div>

      <Dialog open={createOpen} onOpenChange={setCreateOpen}>
        <DialogContent>
          <DialogHeader>
            <DialogTitle>创建联机房间</DialogTitle>
            <DialogDescription>
              你会成为房主：负责邀请成员、开局、关闭和存档。请选择要开的剧本。
            </DialogDescription>
          </DialogHeader>
          {availableScripts.length > 0 ? (
            <div className="space-y-2">
              <Label htmlFor="room-script-select">选择剧本</Label>
              <select
                id="room-script-select"
                value={effectiveScriptRoot}
                onChange={(event) => setSelectedScriptRoot(event.target.value)}
                className="flex h-9 w-full rounded-md border border-border bg-surface-soft px-3 py-1 text-sm text-foreground outline-none focus:border-primary"
              >
                {availableScripts.map((item) => (
                  <option key={item.script_root} value={item.script_root}>
                    {item.name}（{item.player_count} 人 · {item.chapter_count} 章）
                  </option>
                ))}
              </select>
            </div>
          ) : null}
          <DialogFooter>
            <Button variant="ghost" size="sm" onClick={() => setCreateOpen(false)}>
              取消
            </Button>
            <Button
              variant="primary"
              size="sm"
              loading={createRoom.isPending}
              onClick={handleCreate}
            >
              创建并进入
            </Button>
          </DialogFooter>
        </DialogContent>
      </Dialog>

      <Dialog open={joinOpen} onOpenChange={setJoinOpen}>
        <DialogContent>
          <DialogHeader>
            <DialogTitle>加入房间</DialogTitle>
            <DialogDescription>粘贴房主给你的邀请码。</DialogDescription>
          </DialogHeader>
          <div className="space-y-2">
            <Label htmlFor="room-code">邀请码</Label>
            <Input
              id="room-code"
              value={code}
              autoFocus
              onChange={(event) => setCode(event.target.value)}
              onKeyDown={(event) => {
                if (event.key === "Enter") handleJoin()
              }}
              placeholder="例如 xK3f9QpLm2A"
              className="font-mono"
            />
          </div>
          <DialogFooter>
            <Button variant="ghost" size="sm" onClick={() => setJoinOpen(false)}>
              取消
            </Button>
            <Button
              variant="primary"
              size="sm"
              disabled={!code.trim()}
              loading={joinRoom.isPending}
              onClick={handleJoin}
            >
              加入
            </Button>
          </DialogFooter>
        </DialogContent>
      </Dialog>

      <Dialog
        open={pendingDelete !== null}
        onOpenChange={(open) => {
          if (!open && !deleteRoom.isPending) setPendingDelete(null)
        }}
      >
        <DialogContent>
          <DialogHeader>
            <DialogTitle>永久删除房间？</DialogTitle>
            <DialogDescription>
              {pendingDelete?.status === "active"
                ? "所有在线成员会立即退出，聊天记录、笔记和存档都会永久删除。"
                : "房间记录、私人笔记和存档都会永久删除，且无法恢复。"}
            </DialogDescription>
          </DialogHeader>
          <DialogFooter>
            <Button
              variant="ghost"
              size="sm"
              disabled={deleteRoom.isPending}
              onClick={() => setPendingDelete(null)}
            >
              取消
            </Button>
            <Button
              variant="danger"
              size="sm"
              loading={deleteRoom.isPending}
              onClick={handleDelete}
            >
              <Trash2 className="size-3.5" />
              永久删除
            </Button>
          </DialogFooter>
        </DialogContent>
      </Dialog>
    </div>
  )
}
