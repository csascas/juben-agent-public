import { Archive, Loader2, Save, Trash2, Upload } from "lucide-react"
import { useState } from "react"
import { Link, useParams } from "react-router-dom"

import { PageHeader } from "@/components/common/page-header"
import { EmptyState, ErrorState, InlineNotice, LoadingRows } from "@/components/common/states"
import { Badge } from "@/components/ui/badge"
import { Button } from "@/components/ui/button"
import { Card, CardContent } from "@/components/ui/card"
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
import type { SaveSummary } from "@/lib/api-types"
import { formatDateTime, formatRelative } from "@/lib/format"
import {
  describeError,
  useCreateSave,
  useDeleteSave,
  useLoadSave,
  useSaves,
  useSession,
} from "@/lib/queries"

export function SessionSavesRoute() {
  const { sid = "" } = useParams()
  const session = useSession(sid)
  const saves = useSaves(sid)
  const createSave = useCreateSave(sid)
  const loadSave = useLoadSave(sid)
  const deleteSave = useDeleteSave(sid)

  const [createOpen, setCreateOpen] = useState(false)
  const [saveName, setSaveName] = useState("")
  const [pendingLoad, setPendingLoad] = useState<SaveSummary | null>(null)
  const [pendingDelete, setPendingDelete] = useState<SaveSummary | null>(null)
  const [flash, setFlash] = useState<string | null>(null)

  const state = session.data
  const canSave = Boolean(state?.started) && (state?.current_act ?? -1) >= 0
  const items = saves.data?.saves ?? []

  const handleCreate = () => {
    createSave.mutate(
      { name: saveName.trim() || null },
      {
        onSuccess: () => {
          setCreateOpen(false)
          setSaveName("")
          setFlash("已保存当前进度")
        },
      },
    )
  }

  const handleLoad = () => {
    if (!pendingLoad) return
    const target = pendingLoad
    loadSave.mutate(target.save_id, {
      onSuccess: () => {
        setPendingLoad(null)
        setFlash(`已载入「${target.name}」`)
      },
    })
  }

  const handleDelete = () => {
    if (!pendingDelete) return
    deleteSave.mutate(pendingDelete.save_id, {
      onSuccess: () => {
        setPendingDelete(null)
        setFlash("存档已删除")
      },
    })
  }

  return (
    <div className="mx-auto w-full max-w-[900px] px-4 py-6 lg:px-8">
      <PageHeader
        breadcrumb={
          <Link to="/sessions" className="hover:text-foreground">
            对局
          </Link>
        }
        title="存档管理"
        description="保存 / 载入 / 删除对局存档。剧本杀一局 4~7 小时，随时存档是刚需。"
        actions={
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
            保存对局
          </Button>
        }
      />

      {flash ? (
        <InlineNotice tone="success" className="mt-4">
          {flash}
        </InlineNotice>
      ) : null}

      {state && !state.started ? (
        <InlineNotice tone="warning" className="mt-4" title="对局还没开始">
          开局后才能存档，请先
          <Link to={`/sessions/${sid}/start`} className="mx-1 text-accent underline">
            选择角色
          </Link>
          。
        </InlineNotice>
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
            description="点右上角「保存对局」记下当前进度。每个存档写的是独立文件，可以随时回滚。"
          />
        ) : (
          items.map((save) => (
            <Card key={save.save_id}>
              <CardContent className="flex flex-wrap items-center gap-4 p-4">
                <span className="flex size-10 shrink-0 items-center justify-center rounded-full border border-border bg-surface-soft text-muted-foreground">
                  <Archive className="size-4" />
                </span>
                <div className="min-w-0 flex-1">
                  <div className="flex flex-wrap items-center gap-2">
                    <h2 className="truncate text-h2 text-foreground">{save.name}</h2>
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
              </CardContent>
            </Card>
          ))
        )}
      </div>

      {/* 新建存档 */}
      <Dialog open={createOpen} onOpenChange={setCreateOpen}>
        <DialogContent>
          <DialogHeader>
            <DialogTitle>保存当前进度</DialogTitle>
            <DialogDescription>
              存档名留空会自动按时间命名。存档保存的是整个对局状态，包括章节、讨论记录和笔记。
            </DialogDescription>
          </DialogHeader>
          <div className="space-y-2">
            <Label htmlFor="save-name">存档名</Label>
            <Input
              id="save-name"
              value={saveName}
              autoFocus
              placeholder="例如：第二章 · 指认前"
              onChange={(event) => setSaveName(event.target.value)}
              onKeyDown={(event) => {
                if (event.key === "Enter" && !createSave.isPending) handleCreate()
              }}
            />
            {createSave.isError ? (
              <p className="text-caption text-danger">
                {describeError(createSave.error).description}
              </p>
            ) : null}
          </div>
          <DialogFooter>
            <Button variant="ghost" size="sm" onClick={() => setCreateOpen(false)}>
              取消
            </Button>
            <Button
              variant="primary"
              size="sm"
              loading={createSave.isPending}
              onClick={handleCreate}
            >
              保存
            </Button>
          </DialogFooter>
        </DialogContent>
      </Dialog>

      {/* 载入确认 */}
      <Dialog open={pendingLoad !== null} onOpenChange={(open) => !open && setPendingLoad(null)}>
        <DialogContent>
          <DialogHeader>
            <DialogTitle>载入这个存档？</DialogTitle>
            <DialogDescription>
              当前未保存的进度会被「{pendingLoad?.name}」覆盖，章节、讨论记录和线索都会回到存档时的状态。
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
              onClick={handleLoad}
            >
              <Upload className="size-3.5" />
              确认载入
            </Button>
          </DialogFooter>
        </DialogContent>
      </Dialog>

      {/* 删除确认 */}
      <Dialog
        open={pendingDelete !== null}
        onOpenChange={(open) => !open && setPendingDelete(null)}
      >
        <DialogContent>
          <DialogHeader>
            <DialogTitle>删除这个存档？</DialogTitle>
            <DialogDescription>
              「{pendingDelete?.name}」会被永久删除，无法恢复。
            </DialogDescription>
          </DialogHeader>
          {deleteSave.isError ? (
            <p className="text-caption text-danger">
              {describeError(deleteSave.error).description}
            </p>
          ) : null}
          <DialogFooter>
            <Button variant="ghost" size="sm" onClick={() => setPendingDelete(null)}>
              取消
            </Button>
            <Button
              variant="danger"
              size="sm"
              loading={deleteSave.isPending}
              onClick={handleDelete}
            >
              <Trash2 className="size-3.5" />
              确认删除
            </Button>
          </DialogFooter>
        </DialogContent>
      </Dialog>

      {saves.isFetching && !saves.isPending ? (
        <p className="mt-4 flex items-center gap-2 text-caption text-muted-foreground">
          <Loader2 className="size-3 animate-spin" />
          正在刷新存档列表
        </p>
      ) : null}
    </div>
  )
}