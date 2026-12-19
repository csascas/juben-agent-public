import {
  ChevronLeft,
  ChevronRight,
  ImageIcon,
  Lock,
  PlayCircle,
  ScrollText,
} from "lucide-react"
import { useEffect, useLayoutEffect, useMemo, useRef, useState } from "react"
import { Link, useNavigate, useParams } from "react-router-dom"

import { PaginatedClueMarkdown } from "@/components/common/paginated-clue-markdown"
import { EmptyState, ErrorState, LoadingState } from "@/components/common/states"
import { ZoomableImage } from "@/components/common/zoomable-image"
import { Button } from "@/components/ui/button"
import { Dialog, DialogContent, DialogTitle } from "@/components/ui/dialog"
import { Skeleton } from "@/components/ui/skeleton"
import { ApiError, api } from "@/lib/api"
import type { ClueImage } from "@/lib/api-types"
import {
  extractClueImageRefs,
  imageStem,
  rewriteClueImageRefs,
} from "@/lib/clue-markdown"
import { useBootstrap, useClueChapter, useSession } from "@/lib/queries"
import { cn } from "@/lib/utils"
import { sessionClueViewKey, useViewStateStore } from "@/lib/view-state-store"

function ImageLightbox({
  images,
  index,
  onIndexChange,
  onClose,
  sid,
  act,
}: {
  images: ClueImage[]
  index: number | null
  onIndexChange: (next: number) => void
  onClose: () => void
  sid: string
  act: number
}) {
  useEffect(() => {
    if (index == null) return
    const onKey = (event: KeyboardEvent) => {
      if (event.key === "ArrowLeft") {
        event.preventDefault()
        onIndexChange((index - 1 + images.length) % images.length)
      } else if (event.key === "ArrowRight") {
        event.preventDefault()
        onIndexChange((index + 1) % images.length)
      }
    }
    window.addEventListener("keydown", onKey)
    return () => window.removeEventListener("keydown", onKey)
  }, [index, images.length, onIndexChange])

  const current = index == null ? null : images[index]

  return (
    <Dialog open={index != null} onOpenChange={(open) => (open ? undefined : onClose())}>
      <DialogContent className="w-[min(calc(100vw-2rem),64rem)] max-w-none border-0 bg-popover p-4">
        <DialogTitle className="sr-only">线索图片查看</DialogTitle>
        {current ? (
          <div className="space-y-3">
            <div className="flex items-center justify-between gap-3 pr-8">
              <p className="truncate text-body font-medium text-foreground">
                [大地图高清细节还原放大镜] · {current.name}
              </p>
              <p className="shrink-0 font-mono text-caption text-muted-foreground">
                {(index ?? 0) + 1} / {images.length}
              </p>
            </div>
            <div className="relative">
              <ZoomableImage
                src={api.clueImageUrl(sid, act, current.name)}
                alt={current.name}
              />
              {images.length > 1 ? (
                <>
                  <Button
                    variant="secondary"
                    size="icon"
                    aria-label="上一张"
                    className="absolute left-3"
                    onClick={() =>
                      onIndexChange(((index ?? 0) - 1 + images.length) % images.length)
                    }
                  >
                    <ChevronLeft className="size-4" />
                  </Button>
                  <Button
                    variant="secondary"
                    size="icon"
                    aria-label="下一张"
                    className="absolute right-3"
                    onClick={() =>
                      onIndexChange(((index ?? 0) + 1) % images.length)
                    }
                  >
                    <ChevronRight className="size-4" />
                  </Button>
                </>
              ) : null}
            </div>
            <div className="flex items-center justify-between gap-3">
              <p className="text-caption text-muted-foreground">
                使用 ← → 切换图片，Esc 关闭
              </p>
              <Button variant="secondary" size="sm" onClick={onClose}>
                返回线索本
              </Button>
            </div>
          </div>
        ) : null}
      </DialogContent>
    </Dialog>
  )
}

export function SessionCluesRoute() {
  const { sid = "", act: actParam } = useParams()
  const navigate = useNavigate()
  const bootstrap = useBootstrap(sid)
  const session = useSession(sid)

  const maxAct = bootstrap.data?.max_act ?? 0
  const currentAct = session.data?.current_act ?? 0
  const requestedAct = actParam != null ? Number(actParam) : undefined
  const act = Number.isFinite(requestedAct) ? (requestedAct as number) : currentAct

  const clueViewKey = sessionClueViewKey(sid, act)
  const clueScrollRef = useRef<HTMLElement>(null)
  const restoringScrollRef = useRef(false)
  const setLastClueAct = useViewStateStore((state) => state.setLastClueAct)
  const setClueScroll = useViewStateStore((state) => state.setClueScroll)

  useEffect(() => {
    if (actParam == null && session.data) {
      const remembered = useViewStateStore.getState().lastClueActBySession[sid]
      const targetAct =
        remembered !== undefined &&
        remembered >= 0 &&
        remembered <= session.data.current_act
          ? remembered
          : session.data.current_act
      navigate(`/sessions/${sid}/clues/${targetAct}`, { replace: true })
    }
  }, [actParam, session.data, navigate, sid])

  const unlocked = act <= currentAct
  const clue = useClueChapter(sid, act, { enabled: unlocked && Boolean(sid) })

  useEffect(() => {
    if (sid && unlocked && actParam != null && Number.isFinite(requestedAct)) {
      setLastClueAct(sid, act)
    }
  }, [sid, unlocked, actParam, requestedAct, act, setLastClueAct])

  // 切章或从其他页面切回时，恢复当前章当前页的滚动位置
  const clueReady = Boolean(unlocked && clue.data && clue.data.act === act)
  useLayoutEffect(() => {
    const el = clueScrollRef.current
    if (!el || !clueReady) return
    const saved = useViewStateStore.getState().clueViews[clueViewKey]
    const activePage = saved?.pageIndex ?? 0
    const savedTop = saved?.scrollByPage[activePage] ?? 0
    restoringScrollRef.current = true
    el.scrollTop = savedTop
    const rafId = window.requestAnimationFrame(() => {
      if (clueScrollRef.current) clueScrollRef.current.scrollTop = savedTop
      restoringScrollRef.current = false
    })
    return () => {
      window.cancelAnimationFrame(rafId)
      restoringScrollRef.current = false
    }
  }, [clueViewKey, clueReady])

  const handleClueScroll = () => {
    const el = clueScrollRef.current
    if (!el || restoringScrollRef.current || !clueReady) return
    const activePage =
      useViewStateStore.getState().clueViews[clueViewKey]?.pageIndex ?? 0
    setClueScroll(clueViewKey, activePage, el.scrollTop)
  }

  const handlePageTurn = (nextPage: number) => {
    setClueScroll(clueViewKey, nextPage, 0)
    window.requestAnimationFrame(() => {
      if (clueScrollRef.current) clueScrollRef.current.scrollTop = 0
    })
  }

  const [imageIndex, setImageIndex] = useState<number | null>(null)
  useEffect(() => {
    setImageIndex(null)
  }, [act])

  const chapters = useMemo(
    () => Array.from({ length: maxAct + 1 }, (_, index) => index),
    [maxAct],
  )

  const notStarted =
    clue.error instanceof ApiError && clue.error.code === "session_not_started"
  const images = useMemo(() => clue.data?.images ?? [], [clue.data?.images])
  const unlockedCount = Math.min(currentAct + 1, maxAct + 1)

  // 剧本用 `<1.jpg>` 这种自定义写法，先改写成真正的 Markdown 图片
  const renderedContent = useMemo(
    () =>
      rewriteClueImageRefs(clue.data?.content ?? "", {
        images,
        variant: "preview",
      }),
    [clue.data?.content, images],
  )

  useEffect(() => {
    if (!unlocked || images.length === 0) return
    const preloads = images.map((image) => {
      const preload = new Image()
      preload.decoding = "async"
      preload.src = api.clueImageUrl(sid, act, image.name, "preview")
      return preload
    })
    return () => {
      preloads.forEach((preload) => {
        preload.src = ""
      })
    }
  }, [act, images, sid, unlocked])

  // 正文里已经引用过的图片就不再在下面重复列一遍
  const extraImages = useMemo(() => {
    const referenced = new Set(
      extractClueImageRefs(clue.data?.content ?? "").map(imageStem),
    )
    return images.filter((image) => !referenced.has(imageStem(image.name)))
  }, [clue.data?.content, images])

  const openImage = (name: string) => {
    const index = images.findIndex(
      (image) => imageStem(image.name) === imageStem(name),
    )
    if (index >= 0) setImageIndex(index)
  }

  return (
    <div className="mx-auto flex h-full w-full max-w-[1400px] flex-col px-4 py-6 lg:px-8">
      <div className="grid min-h-0 flex-1 gap-5 lg:grid-cols-[264px_minmax(0,1fr)]">
        <nav
          aria-label="章节大纲列表"
          className="flex min-h-0 flex-col rounded-card border border-border bg-card"
        >
          <header className="shrink-0 border-b border-border px-4 py-3.5">
            <h1 className="text-h2 text-foreground">
              章节大纲列表（{maxAct + 1} 章）
            </h1>
            <p className="mt-0.5 text-caption text-muted-foreground">
              目前进度：{unlockedCount}/{maxAct + 1} 章 已解锁
            </p>
          </header>
          <div className="min-h-0 flex-1 overflow-y-auto p-2">
            {chapters.map((chapter) => {
              const isActive = chapter === act
              const isLocked = chapter > currentAct
              const isCurrentLive = chapter === currentAct
              return (
                <button
                  key={chapter}
                  type="button"
                  disabled={isLocked}
                  onClick={() => navigate(`/sessions/${sid}/clues/${chapter}`)}
                  className={cn(
                    "mb-1 w-full rounded-control px-2.5 py-2 text-left transition-colors duration-[120ms]",
                    isLocked
                      ? "cursor-not-allowed text-muted-foreground/45"
                      : isActive
                        ? "bg-primary/12 text-foreground"
                        : "text-muted-foreground hover:bg-surface-soft hover:text-foreground",
                  )}
                >
                  <span className="flex items-center gap-2">
                    <span className="truncate text-body">
                      第 {chapter} 章
                      {isActive && clue.data?.title && chapter === act
                        ? ` ${clue.data.title}`
                        : ""}
                    </span>
                    {isCurrentLive ? (
                      <span className="ml-auto shrink-0 rounded-full border border-primary/40 px-2 py-0.5 text-[10px] text-accent">
                        当前活跃
                      </span>
                    ) : null}
                    {isLocked ? (
                      <span className="ml-auto inline-flex shrink-0 items-center gap-1 text-[10px]">
                        <Lock className="size-3" />
                        未解锁
                      </span>
                    ) : null}
                  </span>
                </button>
              )
            })}
          </div>
        </nav>

        <section
          ref={clueScrollRef}
          onScroll={handleClueScroll}
          className="min-h-0 overflow-y-auto rounded-card border border-border bg-card"
        >
          {!unlocked ? (
            <div className="flex h-full flex-col items-center justify-center px-6 py-16 text-center">
              <span className="mb-4 flex size-12 items-center justify-center rounded-full border border-border bg-surface-soft text-muted-foreground">
                <Lock className="size-5" />
              </span>
              <h2 className="text-h2 text-foreground">第 {act} 章尚未解锁</h2>
              <p className="mt-1.5 max-w-sm text-caption text-muted-foreground">
                你目前推进到第 {currentAct} 章。为了不剧透，未解锁章节不会显示标题和正文。
              </p>
            </div>
          ) : notStarted ? (
            <div className="p-6">
              <EmptyState
                icon={PlayCircle}
                title="对局还没开始"
                description="先选择你要扮演的角色，之后就能看到属于自己的剧本章节。"
                action={
                  <Button asChild variant="primary" size="sm">
                    <Link to={`/sessions/${sid}/start`}>去选择角色</Link>
                  </Button>
                }
              />
            </div>
          ) : clue.isPending ? (
            <div className="space-y-4 p-6">
              <Skeleton className="h-6 w-48" />
              <Skeleton className="h-4 w-full" />
              <Skeleton className="h-4 w-11/12" />
              <Skeleton className="h-4 w-9/12" />
              <Skeleton className="h-40 w-full" />
            </div>
          ) : clue.isError ? (
            <div className="p-6">
              <ErrorState error={clue.error} onRetry={() => void clue.refetch()} />
            </div>
          ) : clue.data ? (
            <article className="p-6 lg:p-8">
              <header className="mb-5 border-b border-border pb-4">
                <h2 className="text-h1 text-foreground">
                  第 {clue.data.act} 章搜证已知线索（线索本）
                </h2>
                {clue.data.title ? (
                  <p className="mt-1 text-caption text-muted-foreground">
                    {clue.data.title}
                  </p>
                ) : null}
              </header>

              <PaginatedClueMarkdown
                content={renderedContent}
                scopeKey={`${sid}:${act}`}
                viewKey={clueViewKey}
                imageNames={images.map((image) => image.name)}
                onImageClick={openImage}
                onPageTurn={handlePageTurn}
                lastPage={
                  extraImages.length > 0 ? (
                    <div className="mt-8 border-t border-border pt-6">
                      <h3 className="mb-3 flex items-center gap-2 text-h2 text-foreground">
                        <ImageIcon className="size-4 text-muted-foreground" />
                        其余图片 · {extraImages.length}
                      </h3>
                      <div className="grid grid-cols-2 gap-3 sm:grid-cols-3 xl:grid-cols-4">
                        {extraImages.map((image) => (
                          <button
                            key={image.name}
                            type="button"
                            onClick={() => openImage(image.name)}
                            className="group overflow-hidden rounded-card border border-border bg-surface-soft transition-colors duration-[180ms] hover:border-accent/50"
                          >
                            <img
                              src={api.clueImageUrl(sid, act, image.name, "preview")}
                              alt={image.name}
                              loading="eager"
                              decoding="async"
                              className="aspect-[4/3] w-full object-cover transition-transform duration-[240ms] ease-out-soft group-hover:scale-[1.02]"
                            />
                            <span className="block truncate px-2.5 py-2 text-caption text-muted-foreground">
                              {image.name}
                            </span>
                          </button>
                        ))}
                      </div>
                      <p className="mt-3 text-caption text-muted-foreground">
                        点击放大查看现场高清拟真（Lightbox 已激活）
                      </p>
                    </div>
                  ) : null
                }
              />

              {!clue.data.content?.trim() ? (
                <EmptyState
                  className="mt-6"
                  icon={ScrollText}
                  title="这一章还没有正文"
                  description="剧本文件里该角色的这一章是空的。"
                />
              ) : null}
            </article>
          ) : (
            <div className="p-6">
              <LoadingState />
            </div>
          )}
        </section>
      </div>

      <ImageLightbox
        sid={sid}
        act={act}
        images={images}
        index={imageIndex}
        onIndexChange={setImageIndex}
        onClose={() => setImageIndex(null)}
      />
    </div>
  )
}
