import { Archive, Save, Trash2, Upload } from "lucide-react"
import { useState } from "react"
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
import type { RoomState, SaveSummary } from "@/lib/api-types"
import { formatDateTime, formatRelative } from "@/lib/format"
import {
  describeError,
  useCreateRoomSave,
  useDeleteRoomSave,
  useLoadRoomSave,
  useRoomSaves,
} from "@/lib/queries"

export function RoomSaves({ room }: { room: RoomState }) {
  const saves = useRoomSaves(room.room_id)
  const createSave = useCreateRoomSave(room.room_id)
  const loadSave = useLoadRoomSave(room.room_id)
  const deleteSave = useDeleteRoomSave(room.room_id)

  const [createOpen, setCreateOpen] = useState(false)
  const [name, setName] = useState("")
  const [pendingLoad, setPendingLoad] = useState<SaveSummary | null>(null)
  const [pendingDelete, setPendingDelete] = useState<SaveSummary | null>(null)

  const items = saves.data?.saves ?? []
  const canSave = room.started

  const report = (error: unknown) => {
    const copy = describeError(error)
    toast.error(copy.title, { description: copy.description })
  }

  return (
    <div className="mx-auto w-full max-w-[900px] px-4 py-6 lg:px-8">
      <header className="flex flex-wrap items-end justify-between gap-3 border-b border-border pb-4">
        <div>
          <h2 className="text-h1 text-foreground">房间存档</h2>
          <p className="mt-1 text-caption text-muted-foreground">
            所有成员都可以查看和使用，读档会把整个房间拉回到存档时的进度。
          </p>
        </div>
        <Button
          variant="primary"
          size="sm"
          disabled={!canSave}
          onClick={() => {
            createSave.reset()
            setCreateOpen(true)
          }}
        >
          <Save className="size-3.5" />
          保存当前进度
        </Button>
      </header>

      {!canSave ? (
        <p className="mt-4 text-caption text-muted-foreground">开局之后才能存档。</p>
      ) : null}

      <div className="mt-5 space-y-3">
        {saves.isPending ? (
          <LoadingRows rows={3} />
        ) : saves.isError ? (
          <ErrorState error={saves.error} onRetry={() => void saves.refetch()} />
        ) : items.length === 0 ? (
          <EmptyState
            icon={Archive}
            title="还没有存档"
            description="点右上角「保存当前进度」，把房间停在这一章。"
          />
        ) : (
          items.map((save) => (
            <Card key={save.save_id} className="flex flex-wrap items-center gap-4 p-4">
              <span className="flex size-10 shrink-0 items-center justify-center rounded-full border border-border bg-surface-soft text-muted-foreground">
                <Archive className="size-4" />
              </span>
              <div className="min-w-0 flex-1">
                <div className="flex flex-wrap items-center gap-2">
                  <h3 className="truncate text-h2 text-foreground">{save.name}</h3>
                  <Badge variant="neutral">第 {save.current_act + 1} 章</Badge>
                </div>
                <p className="mt-1 text-caption text-muted-foreground">
                  {formatDateTime(save.saved_at)} · {formatRelative(save.saved_at)}
                  <span className="ml-2 font-mono text-[11px]">{save.save_id}</span>
                </p>
              </div>
              <div className="flex shrink-0 gap-2">
                <Button
                  variant="secondary"
                  size="sm"
                  onClick={() => {
                    loadSave.reset()
                    setPendingLoad(save)
                  }}
                >
                  <Upload className="size-3.5" />
                  载入
                </Button>
                <Button
                  variant="danger"
                  size="sm"
                  onClick={() => {
                    deleteSave.reset()
                    setPendingDelete(save)
                  }}
                >
                  <Trash2 className="size-3.5" />
                  删除
                </Button>
              </div>
            </Card>
          ))
        )}
      </div>

      <Dialog open={createOpen} onOpenChange={setCreateOpen}>
        <DialogContent>
          <DialogHeader>
            <DialogTitle>保存当前进度</DialogTitle>
            <DialogDescription>
              存档名留空会自动按时间命名。保存的是整个房间的状态。
            </DialogDescription>
          </DialogHeader>
          <Input
            value={name}
            autoFocus
            placeholder="例如：第二章 · 指认前"
            onChange={(event) => setName(event.target.value)}
          />
          {createSave.isError ? (
            <p className="text-caption text-danger">
              {describeError(createSave.error).description}
            </p>
          ) : null}
          <DialogFooter>
            <Button variant="ghost" size="sm" onClick={() => setCreateOpen(false)}>
              取消
            </Button>
            <Button
              variant="primary"
              size="sm"
              loading={createSave.isPending}
              onClick={() =>
                createSave.mutate(
                  { name: name.trim() || null },
                  {
                    onSuccess: () => {
                      setCreateOpen(false)
                      setName("")
                      toast.success("已保存当前进度")
                    },
                    onError: report,
                  },
                )
              }
            >
              保存
            </Button>
          </DialogFooter>
        </DialogContent>
      </Dialog>

      <Dialog
        open={pendingLoad !== null}
        onOpenChange={(open) => !open && setPendingLoad(null)}
      >
        <DialogContent>
          <DialogHeader>
            <DialogTitle>载入这个存档？</DialogTitle>
            <DialogDescription>
              房间会回到「{pendingLoad?.name}」的进度，所有成员的界面都会同步刷新。
            </DialogDescription>
          </DialogHeader>
          {loadSave.isError ? (
            <p className="text-caption text-danger">
              {describeError(loadSave.error).description}
            </p>
          ) : null}
          <DialogFooter>
            <Button variant="ghost" size="sm" onClick={() => setPendingLoad(null)}>
              取消
            </Button>
            <Button
              variant="primary"
              size="sm"
              loading={loadSave.isPending}
              onClick={() => {
                const target = pendingLoad
                if (!target) return
                loadSave.mutate(target.save_id, {
                  onSuccess: () => {
                    setPendingLoad(null)
                    toast.success(`已载入「${target.name}」`)
                  },
                  onError: report,
                })
              }}
            >
              <Upload className="size-3.5" />
              确认载入
            </Button>
          </DialogFooter>
        </DialogContent>
      </Dialog>

      <Dialog
        open={pendingDelete !== null}
        onOpenChange={(open) => !open && setPendingDelete(null)}
      >
        <DialogContent>
          <DialogHeader>
            <DialogTitle>删除这个存档？</DialogTitle>
            <DialogDescription>「{pendingDelete?.name}」会被永久删除。</DialogDescription>
          </DialogHeader>
          <DialogFooter>
            <Button variant="ghost" size="sm" onClick={() => setPendingDelete(null)}>
              取消
            </Button>
            <Button
              variant="danger"
              size="sm"
              loading={deleteSave.isPending}
              onClick={() => {
                const target = pendingDelete
                if (!target) return
                deleteSave.mutate(target.save_id, {
                  onSuccess: () => {
                    setPendingDelete(null)
                    toast.success("存档已删除")
                  },
                  onError: report,
                })
              }}
            >
              <Trash2 className="size-3.5" />
              确认删除
            </Button>
          </DialogFooter>
        </DialogContent>
      </Dialog>
    </div>
  )
}
