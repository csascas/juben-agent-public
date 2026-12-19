import { ChevronLeft, ChevronRight } from "lucide-react"
import { type ReactNode, useEffect, useMemo, useRef, useState } from "react"

import { HighlightableMarkdown } from "@/components/common/highlightable-markdown"
import { Badge } from "@/components/ui/badge"
import { Button } from "@/components/ui/button"
import { splitCluePages } from "@/lib/clue-markdown"
import { useViewStateStore } from "@/lib/view-state-store"

export function PaginatedClueMarkdown({
  content,
  scopeKey,
  viewKey,
  className,
  imageNames,
  onImageClick,
  onPageTurn,
  lastPage,
}: {
  content: string
  scopeKey: string
  /** 可选：用于跨切页/切章持久化分页页码的键（默认回退 scopeKey） */
  viewKey?: string
  className?: string
  imageNames?: readonly string[]
  onImageClick?: (name: string) => void
  /** 用户主动点击上一页/下一页后触发，用于把外层滚动容器定位回新页顶部 */
  onPageTurn?: (nextPageIndex: number) => void
  lastPage?: ReactNode
}) {
  const pages = useMemo(() => splitCluePages(content), [content])
  const persistKey = viewKey ?? scopeKey
  const storedPage = useViewStateStore(
    (state) => state.clueViews[persistKey]?.pageIndex,
  )
  const setCluePage = useViewStateStore((state) => state.setCluePage)
  const [pageIndex, setPageIndex] = useState(() => storedPage ?? 0)
  const contentRef = useRef<HTMLDivElement>(null)

  // 切章（persistKey 变化）时恢复该章上次停留的页码，而非强行重置回第 1 页
  useEffect(() => {
    const saved = useViewStateStore.getState().clueViews[persistKey]?.pageIndex ?? 0
    setPageIndex(Math.min(Math.max(0, saved), Math.max(0, pages.length - 1)))
  }, [persistKey, pages.length])

  const activePageIndex = Math.min(Math.max(0, pageIndex), Math.max(0, pages.length - 1))
  const pageScopeKey =
    pages.length > 1 ? `${scopeKey}:page:${activePageIndex + 1}` : scopeKey
  const isLastPage = activePageIndex === pages.length - 1

  const goToPage = (next: number) => {
    const clamped = Math.min(Math.max(0, next), Math.max(0, pages.length - 1))
    setPageIndex(clamped)
    setCluePage(persistKey, clamped)
    if (onPageTurn) {
      onPageTurn(clamped)
    } else {
      window.requestAnimationFrame(() => {
        contentRef.current?.scrollIntoView({ block: "start" })
      })
    }
  }

  return (
    <div ref={contentRef}>
      <HighlightableMarkdown
        content={pages[activePageIndex] ?? ""}
        scopeKey={pageScopeKey}
        className={className}
        imageNames={imageNames}
        onImageClick={onImageClick}
      />

      {pages.length > 1 ? (
        <nav
          aria-label="线索正文分页"
          className="mt-6 flex items-center justify-between gap-3 border-t border-border pt-4"
        >
          <Button
            variant="secondary"
            size="sm"
            disabled={activePageIndex <= 0}
            onClick={() => goToPage(activePageIndex - 1)}
          >
            <ChevronLeft className="size-4" />
            上一页
          </Button>
          <Badge variant="neutral" className="font-mono">
            第 {activePageIndex + 1} / {pages.length} 页
          </Badge>
          <Button
            variant="secondary"
            size="sm"
            disabled={activePageIndex >= pages.length - 1}
            onClick={() => goToPage(activePageIndex + 1)}
          >
            下一页
            <ChevronRight className="size-4" />
          </Button>
        </nav>
      ) : null}

      {isLastPage ? lastPage : null}
    </div>
  )
}
