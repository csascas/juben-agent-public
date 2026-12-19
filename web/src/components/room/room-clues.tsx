import { ChevronLeft, ChevronRight, ImageIcon, Lock, ScrollText } from "lucide-react"
import { useEffect, useLayoutEffect, useMemo, useRef, useState } from "react"

import { PaginatedClueMarkdown } from "@/components/common/paginated-clue-markdown"
import { EmptyState, ErrorState, LoadingState } from "@/components/common/states"
import { ZoomableImage } from "@/components/common/zoomable-image"
import { Button } from "@/components/ui/button"
import { Dialog, DialogContent, DialogTitle } from "@/components/ui/dialog"
import { Skeleton } from "@/components/ui/skeleton"
import { api } from "@/lib/api"
import type { ClueImage, RoomState } from "@/lib/api-types"
import { extractClueImageRefs, imageStem, rewriteClueImageRefs } from "@/lib/clue-markdown"
import { useRoomClue } from "@/lib/queries"
import { cn } from "@/lib/utils"
import { roomClueViewKey, useViewStateStore } from "@/lib/view-state-store"

export function RoomClues({ room, myPid }: { room: RoomState; myPid: number | null }) {
  const currentAct = room.current_act
  const maxAct = Math.max(room.max_act, 0)
  const [act, setAct] = useState(() => Math.max(currentAct, 0))
  const [lightbox, setLightbox] = useState<number | null>(null)

  // 章节推进后自动跟到最新章节
  useEffect(() => {
    setAct((prev) => (currentAct > prev ? currentAct : prev))
  }, [currentAct])

  const unlocked = act <= currentAct
  const clue = useRoomClue(room.room_id, act, myPid !== null && unlocked)
  const clueViewKey = roomClueViewKey(room.room_id, act)
  const clueScrollRef = useRef<HTMLElement>(null)
  const restoringScrollRef = useRef(false)
  const setClueScroll = useViewStateStore((state) => state.setClueScroll)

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

  const chapters = useMemo(
    () => Array.from({ length: maxAct + 1 }, (_, index) => index),
    [maxAct],
  )

  const images = useMemo(() => clue.data?.images ?? [], [clue.data?.images])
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
      preload.src = api.roomClueImageUrl(
        room.room_id,
        act,
        image.name,
        "preview",
      )
      return preload
    })
    return () => {
      preloads.forEach((preload) => {
        preload.src = ""
      })
    }
  }, [act, images, room.room_id, unlocked])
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
    if (index >= 0) setLightbox(index)
  }

  if (myPid === null) {
    return (
      <div className="p-6">
        <EmptyState
          icon={Lock}
          title="你在本局没有角色"
          description="只有选择了角色的成员才能查看剧本章节。"
        />
      </div>
    )
  }

  return (
    <div className="grid min-h-0 flex-1 gap-5 px-4 py-5 lg:grid-cols-[240px_minmax(0,1fr)] lg:px-8">
      <nav
        aria-label="章节列表"
        className="flex min-h-0 flex-col rounded-card border border-border bg-card"
      >
        <header className="shrink-0 border-b border-border px-4 py-3">
          <h2 className="text-h2 text-foreground">我的章节</h2>
          <p className="mt-0.5 text-caption text-muted-foreground">
            已解锁 {Math.min(currentAct + 1, maxAct + 1)} / {maxAct + 1} 章
          </p>
        </header>
        <div className="min-h-0 flex-1 overflow-y-auto p-2">
          {chapters.map((chapter) => {
            const isLocked = chapter > currentAct
            const isActive = chapter === act
            return (
              <button
                key={chapter}
                type="button"
                disabled={isLocked}
                onClick={() => setAct(chapter)}
                className={cn(
                  "mb-1 w-full rounded-control px-2.5 py-2 text-left text-body transition-colors duration-[120ms]",
                  isLocked
                    ? "cursor-not-allowed text-muted-foreground/45"
                    : isActive
                      ? "bg-primary/12 text-foreground"
                      : "text-muted-foreground hover:bg-surface-soft hover:text-foreground",
                )}
              >
                <span className="flex items-center gap-2">
                  <span className="font-mono text-caption">
                    {String(chapter).padStart(2, "0")}
                  </span>
                  <span className="truncate">第 {chapter} 章</span>
                  {isLocked ? <Lock className="ml-auto size-3 shrink-0" /> : null}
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
            <h3 className="text-h2 text-foreground">第 {act} 章尚未解锁</h3>
            <p className="mt-1.5 max-w-sm text-caption text-muted-foreground">
              你目前推进到第 {currentAct} 章。为了不剧透，未解锁章节不会显示正文。
            </p>
          </div>
        ) : clue.isPending ? (
          <div className="space-y-4 p-6">
            <Skeleton className="h-6 w-48" />
            <Skeleton className="h-4 w-full" />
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
                第 {clue.data.act} 章 · {clue.data.title}
              </h2>
              <p className="mt-1 text-caption text-muted-foreground">
                只显示你扮演角色的章节，翻页不影响其他玩家。
              </p>
            </header>

            <PaginatedClueMarkdown
              content={renderedContent}
              scopeKey={`room:${room.room_id}:${act}`}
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
                          className="group overflow-hidden rounded-card border border-border bg-surface-soft transition-colors hover:border-accent/50"
                        >
                          <img
                            src={api.roomClueImageUrl(
                              room.room_id,
                              act,
                              image.name,
                              "preview",
                            )}
                            alt={image.name}
                            loading="eager"
                            decoding="async"
                            className="aspect-[4/3] w-full object-cover transition-transform duration-[240ms] group-hover:scale-[1.02]"
                          />
                          <span className="block truncate px-2.5 py-2 text-caption text-muted-foreground">
                            {image.name}
                          </span>
                        </button>
                      ))}
                    </div>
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

      <RoomImageLightbox
        roomId={room.room_id}
        act={act}
        images={images}
        index={lightbox}
        onIndexChange={setLightbox}
        onClose={() => setLightbox(null)}
      />
    </div>
  )
}

function RoomImageLightbox({
  roomId,
  act,
  images,
  index,
  onIndexChange,
  onClose,
}: {
  roomId: string
  act: number
  images: ClueImage[]
  index: number | null
  onIndexChange: (next: number) => void
  onClose: () => void
}) {
  const current = index == null ? null : images[index]
  return (
    <Dialog open={index != null} onOpenChange={(open) => (open ? undefined : onClose())}>
      <DialogContent className="w-[min(calc(100vw-2rem),64rem)] max-w-none border-0 bg-popover p-4">
        <DialogTitle className="sr-only">线索图片查看</DialogTitle>
        {current ? (
          <div className="space-y-3">
            <div className="flex items-center justify-between gap-3 pr-8">
              <p className="truncate text-body font-medium text-foreground">{current.name}</p>
              <p className="shrink-0 font-mono text-caption text-muted-foreground">
                {(index ?? 0) + 1} / {images.length}
              </p>
            </div>
            <div className="relative">
              <ZoomableImage
                src={api.roomClueImageUrl(roomId, act, current.name)}
                alt={current.name}
              />
            </div>
            <div className="flex items-center justify-between gap-3">
              <p className="text-caption text-muted-foreground">Esc 关闭</p>
              <div className="flex items-center gap-2">
                {images.length > 1 ? (
                  <>
                    <Button
                      variant="secondary"
                      size="sm"
                      onClick={() =>
                        onIndexChange(((index ?? 0) - 1 + images.length) % images.length)
                      }
                    >
                      <ChevronLeft className="size-3.5" />
                      上一张
                    </Button>
                    <Button
                      variant="secondary"
                      size="sm"
                      onClick={() => onIndexChange(((index ?? 0) + 1) % images.length)}
                    >
                      下一张
                      <ChevronRight className="size-3.5" />
                    </Button>
                  </>
                ) : null}
                <Button variant="secondary" size="sm" onClick={onClose}>
                  返回线索本
                </Button>
              </div>
            </div>
          </div>
        ) : null}
      </DialogContent>
    </Dialog>
  )
}
