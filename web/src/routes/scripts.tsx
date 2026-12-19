import { LibraryBig, Play, RefreshCw } from "lucide-react"
import { useState } from "react"
import { useNavigate } from "react-router-dom"
import { toast } from "sonner"

import { EmptyState, ErrorState, LoadingRows } from "@/components/common/states"
import { ScriptCover } from "@/components/common/script-cover"
import { Button } from "@/components/ui/button"
import { Card } from "@/components/ui/card"
import type { ScriptSummary } from "@/lib/api-types"
import { describeError, useCreateSession, useScripts } from "@/lib/queries"

export function ScriptsRoute() {
  const navigate = useNavigate()
  const scripts = useScripts()
  const createSession = useCreateSession()
  const [pendingRoot, setPendingRoot] = useState<string | null>(null)

  const start = (script: ScriptSummary) => {
    if (pendingRoot) return
    setPendingRoot(script.script_root)
    createSession.mutate(
      { script_root: script.script_root },
      {
        onSuccess: (session) => {
          toast.success(`已载入《${script.name}》`, {
            description: "接下来选择你要扮演的角色。",
          })
          navigate(`/sessions/${session.session_id}/start`)
        },
        onError: (error) => {
          setPendingRoot(null)
          const copy = describeError(error)
          toast.error(copy.title, { description: copy.description })
        },
      },
    )
  }

  const items = scripts.data ?? []

  return (
    <div className="mx-auto w-full max-w-[1440px] px-4 py-7 lg:px-8">
      <header className="flex flex-wrap items-end justify-between gap-4">
        <div>
          <p className="text-caption text-accent">Dashboard</p>
          <h1 className="text-display text-foreground">选择剧本</h1>
          <p className="mt-1 text-caption text-muted-foreground">
            从已有剧本中选择一本，新建对局后选择你要扮演的角色。
          </p>
        </div>
        <Button
          variant="secondary"
          size="sm"
          onClick={() => void scripts.refetch()}
          disabled={scripts.isFetching}
        >
          <RefreshCw className={scripts.isFetching ? "size-3.5 animate-spin" : "size-3.5"} />
          刷新
        </Button>
      </header>

      <div className="mt-6">
        {scripts.isPending ? (
          <LoadingRows
            rows={4}
            className="md:grid md:grid-cols-2 md:gap-5 md:space-y-0 xl:grid-cols-3"
          />
        ) : scripts.isError ? (
          <ErrorState error={scripts.error} onRetry={() => void scripts.refetch()} />
        ) : items.length === 0 ? (
          <EmptyState
            icon={LibraryBig}
            title="还没有可用的剧本"
            description="当前还没有可选剧本，添加剧本后刷新即可查看。"
          />
        ) : (
          <div className="grid gap-5 sm:grid-cols-2 xl:grid-cols-3 2xl:grid-cols-4">
            {items.map((script) => (
              <Card
                key={script.script_root}
                className="group flex flex-col overflow-hidden transition-colors duration-[180ms] hover:border-accent/45"
              >
                <ScriptCover name={script.name} coverUrl={script.cover_url} />
                <div className="flex flex-1 flex-col gap-3 p-4">
                  <div className="min-w-0">
                    <h2 className="truncate text-h2 text-card-foreground">
                      《{script.name}》
                    </h2>
                    <p className="mt-0.5 text-caption text-muted-foreground">
                      {script.chapter_count} 章 · {script.player_count} 个角色
                    </p>
                  </div>
                  <div className="mt-auto flex items-center justify-between gap-2 border-t border-border pt-3">
                    <span className="text-caption text-muted-foreground">独立保存游戏进度</span>
                    <Button
                      variant="primary"
                      size="sm"
                      loading={pendingRoot === script.script_root}
                      disabled={pendingRoot !== null}
                      onClick={() => start(script)}
                    >
                      <Play className="size-3.5" />
                      新建对局
                    </Button>
                  </div>
                </div>
              </Card>
            ))}
          </div>
        )}
      </div>
    </div>
  )
}
