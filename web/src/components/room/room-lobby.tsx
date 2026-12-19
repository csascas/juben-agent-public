import { Check, Clock, Copy, KeyRound, Loader2, Play, ShieldCheck, UserMinus } from "lucide-react"
import { useState } from "react"
import { toast } from "sonner"

import { Avatar } from "@/components/ui/avatar"
import { Badge } from "@/components/ui/badge"
import { Button } from "@/components/ui/button"
import { Card } from "@/components/ui/card"
import type { RoomState } from "@/lib/api-types"
import { formatRelative } from "@/lib/format"
import {
  describeError,
  useCreateRoomInvitation,
  usePersonas,
  useStartRoom,
  useUpdateRoomMember,
} from "@/lib/queries"
import { cn } from "@/lib/utils"

function InvitePanel({ room }: { room: RoomState }) {
  const invite = useCreateRoomInvitation(room.room_id)
  const [code, setCode] = useState<string | null>(null)
  const [expires, setExpires] = useState<number | null>(null)

  const generate = () => {
    invite.mutate(undefined, {
      onSuccess: (data) => {
        setCode(data.code)
        setExpires(data.expires_at)
      },
      onError: (error) => {
        const copy = describeError(error)
        toast.error(copy.title, { description: copy.description })
      },
    })
  }

  const copy = async () => {
    if (!code) return
    try {
      await navigator.clipboard.writeText(code)
      toast.success("邀请码已复制")
    } catch {
      toast.info("复制失败，请手动选中复制")
    }
  }

  return (
    <Card className="p-4">
      <h3 className="flex items-center gap-2 text-h2 text-card-foreground">
        <KeyRound className="size-4 text-muted-foreground" />
        邀请队友
      </h3>
      <p className="mt-1 text-caption text-muted-foreground">
        邀请码一次性有效，默认 24 小时过期。对方登录后「用邀请码加入」即可。
      </p>

      {code ? (
        <div className="mt-3 space-y-2">
          <div className="flex items-center gap-2 rounded-control border border-primary/40 bg-primary/10 px-3 py-2.5">
            <code className="min-w-0 flex-1 truncate font-mono text-body text-foreground">
              {code}
            </code>
            <Button variant="ghost" size="icon-sm" aria-label="复制邀请码" onClick={() => void copy()}>
              <Copy className="size-3.5" />
            </Button>
          </div>
          {expires ? (
            <p className="flex items-center gap-1.5 text-caption text-muted-foreground">
              <Clock className="size-3" />
              {formatRelative(expires)}过期
            </p>
          ) : null}
          <Button variant="secondary" size="sm" className="w-full" loading={invite.isPending} onClick={generate}>
            再生成一个
          </Button>
        </div>
      ) : (
        <Button
          variant="primary"
          size="sm"
          className="mt-3 w-full"
          loading={invite.isPending}
          onClick={generate}
        >
          <KeyRound className="size-3.5" />
          生成邀请码
        </Button>
      )}
    </Card>
  )
}

export function RoomLobby({ room, me }: { room: RoomState; me: string }) {
  const updateMe = useUpdateRoomMember(room.room_id)
  const startRoom = useStartRoom(room.room_id)
  const personas = usePersonas()
  const personaList = personas.data ?? []
  const [personaMap, setPersonaMap] = useState<Record<number, string>>({})

  const isOwner = room.owner_id === me
  const roles = Object.entries(room.player_names)
    .map(([pid, name]) => ({ pid: Number(pid), name }))
    .sort((a, b) => a.pid - b.pid)
  const ownerOf = (pid: number) => room.role_owners[String(pid)]
  const myPid = roles.find((role) => ownerOf(role.pid) === me)?.pid ?? null
  const takenCount = Object.keys(room.role_owners).length
  const membersWithoutRole = room.members.filter(
    (member) => member.role === null,
  )

  const pick = (pid: number) => {
    updateMe.mutate(
      { role: pid },
      {
        onError: (error) => {
          const copy = describeError(error)
          toast.error(copy.title, { description: copy.description })
        },
      },
    )
  }

  const release = () => {
    updateMe.mutate({ role: null })
  }

  const toggleReady = () => {
    const mine = room.members.find((member) => member.username === me)
    updateMe.mutate({ ready: !mine?.ready })
  }

  const start = () => {
    const aiPersonasPayload: Record<string, string> = {}
    for (const role of roles) {
      if (ownerOf(role.pid)) continue
      const chosen = personaMap[role.pid]
      if (chosen && chosen !== "auto") {
        aiPersonasPayload[String(role.pid)] = chosen
      }
    }
    startRoom.mutate(
      Object.keys(aiPersonasPayload).length > 0 ? aiPersonasPayload : null,
      {
        onSuccess: () => toast.success("对局开始！"),
        onError: (error) => {
          const copy = describeError(error)
          toast.error(copy.title, { description: copy.description })
        },
      },
    )
  }

  const mine = room.members.find((member) => member.username === me)

  return (
    <div className="mx-auto grid w-full max-w-[1400px] min-h-0 flex-1 gap-5 px-4 py-6 lg:grid-cols-[minmax(0,1fr)_340px] lg:px-8">
      <section className="min-h-0">
        <header className="flex flex-wrap items-end justify-between gap-3">
          <div>
            <h2 className="text-h1 text-foreground">选择你的角色</h2>
            <p className="mt-1 text-caption text-muted-foreground">
              每个角色先到先得，一个账号只能占一个角色。没被选中的角色会由 AI 接管。
            </p>
          </div>
          <div className="flex items-center gap-2">
            <Badge variant={mine?.role ? "success" : "neutral"}>
              已选 {takenCount} / {roles.length}
            </Badge>
            {myPid !== null ? (
              <Button variant="ghost" size="sm" onClick={release} loading={updateMe.isPending}>
                <UserMinus className="size-3.5" />
                放弃角色
              </Button>
            ) : null}
          </div>
        </header>

        <div className="mt-5 grid gap-3 sm:grid-cols-2 xl:grid-cols-3">
          {roles.map((role) => {
            const owner = ownerOf(role.pid)
            const isMine = owner === me
            const isTaken = Boolean(owner) && !isMine
            return (
              <div
                key={role.pid}
                className={cn(
                  "flex flex-col gap-3 rounded-card border bg-card p-4 text-left transition-[border-color,background-color] duration-[180ms]",
                  isMine
                    ? "border-primary bg-primary/10"
                    : isTaken
                      ? "border-border opacity-60"
                      : "border-border hover:border-accent/45 hover:bg-surface-soft",
                )}
              >
                <button
                  type="button"
                  disabled={isTaken || isMine || updateMe.isPending}
                  onClick={() => pick(role.pid)}
                  className={cn(
                    "flex items-center gap-3 text-left",
                    isTaken ? "cursor-not-allowed" : "",
                  )}
                >
                  <Avatar
                    name={role.name}
                    kind={isMine ? "human" : "player"}
                    size="lg"
                  />
                  <span className="min-w-0 flex-1">
                    <span className="block truncate text-body font-medium text-foreground">
                      {role.name}
                    </span>
                    <span className="mt-0.5 block truncate text-caption text-muted-foreground">
                      {isMine
                        ? "由你扮演"
                        : owner
                          ? `${owner} 已选择`
                          : updateMe.isPending && updateMe.variables?.role === role.pid
                            ? "选择中…"
                            : "可选（未选则由 AI 接管）"}
                    </span>
                  </span>
                  {isMine ? (
                    <span className="flex size-7 shrink-0 items-center justify-center rounded-full bg-primary text-primary-foreground">
                      <Check className="size-4" />
                    </span>
                  ) : null}
                </button>
                {isOwner && !owner && personaList.length > 0 ? (
                  <label className="flex items-center justify-between gap-2 border-t border-border pt-2.5 text-caption text-muted-foreground">
                    <span className="shrink-0">AI 风格</span>
                    <select
                      aria-label={`${role.name} AI 玩家风格`}
                      value={personaMap[role.pid] ?? "auto"}
                      onChange={(event) =>
                        setPersonaMap((prev) => ({
                          ...prev,
                          [role.pid]: event.target.value,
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
            )
          })}
        </div>
      </section>

      <aside className="min-h-0 space-y-4 overflow-y-auto">
        <Card className="p-4">
          <h3 className="flex items-center gap-2 text-h2 text-card-foreground">
            <ShieldCheck className="size-4 text-muted-foreground" />
            成员 · {room.member_count}
          </h3>
          <ul className="mt-3 space-y-2">
            {room.members.map((member) => {
              const roleName =
                member.role !== null
                  ? room.player_names[String(member.role)] ?? `角色 ${member.role}`
                  : null
              return (
                <li
                  key={member.username}
                  className="flex items-center gap-2.5 rounded-control border border-border bg-surface-soft px-2.5 py-2"
                >
                  <Avatar
                    name={member.username}
                    kind={member.username === me ? "human" : "player"}
                    size="sm"
                  />
                  <span className="min-w-0 flex-1">
                    <span className="block truncate text-body text-foreground">
                      {member.username}
                      {member.username === me ? "（你）" : ""}
                    </span>
                    <span className="block truncate text-caption text-muted-foreground">
                      {roleName ?? "未选择角色"}
                    </span>
                  </span>
                  {member.is_owner ? <Badge variant="primary">房主</Badge> : null}
                  {member.ready ? <Badge variant="success">已准备</Badge> : null}
                </li>
              )
            })}
          </ul>

          <Button
            variant={mine?.ready ? "secondary" : "outline"}
            size="sm"
            className="mt-3 w-full"
            disabled={myPid === null}
            loading={updateMe.isPending}
            onClick={toggleReady}
          >
            {mine?.ready ? "取消准备" : "我准备好了"}
          </Button>
          {myPid === null ? (
            <p className="mt-2 text-caption text-muted-foreground">
              选好角色后才能标记准备。
            </p>
          ) : null}
        </Card>

        {isOwner ? <InvitePanel room={room} /> : null}

        {isOwner ? (
          <Card className="p-4">
            <h3 className="flex items-center gap-2 text-h2 text-card-foreground">
              <Play className="size-4 text-muted-foreground" />
              开始对局
            </h3>
            <p className="mt-1 text-caption text-muted-foreground">
              开局后角色和成员关系会冻结，未选角色的玩家由 AI 接管。
            </p>
            {membersWithoutRole.length > 0 ? (
              <p className="mt-2 text-caption text-warning">
                还有 {membersWithoutRole.length} 位成员没有选角色，他们将以观众身份旁观。
              </p>
            ) : null}
            <Button
              variant="primary"
              size="md"
              className="mt-3 w-full"
              disabled={takenCount === 0}
              loading={startRoom.isPending}
              onClick={start}
            >
              {startRoom.isPending ? (
                <>
                  <Loader2 className="size-4 animate-spin" />
                  正在初始化…
                </>
              ) : (
                <>
                  <Play className="size-4" />
                  开始对局
                </>
              )}
            </Button>
            {takenCount === 0 ? (
              <p className="mt-2 text-caption text-muted-foreground">
                至少要有一个人先选角色。
              </p>
            ) : null}
          </Card>
        ) : (
          <Card className="p-4 text-caption text-muted-foreground">
            等房主点「开始对局」。选好角色后可以先点「我准备好了」。
          </Card>
        )}
      </aside>
    </div>
  )
}
