import { Eraser, Highlighter } from "lucide-react"
import { useEffect, useMemo, useRef, useState } from "react"
import { renderToStaticMarkup } from "react-dom/server"

import { Markdown } from "@/components/common/markdown"
import { Button } from "@/components/ui/button"
import { imageStem } from "@/lib/clue-markdown"

interface Highlight {
  /** 相对「渲染后纯文本」的字符区间 */
  start: number
  end: number
}

const STORAGE_PREFIX = "juben-highlights-"

function readStored(key: string): Highlight[] {
  if (typeof window === "undefined") return []
  try {
    const parsed = JSON.parse(window.localStorage.getItem(STORAGE_PREFIX + key) ?? "[]")
    if (!Array.isArray(parsed)) return []
    return parsed.filter(
      (item): item is Highlight =>
        typeof item?.start === "number" &&
        typeof item?.end === "number" &&
        item.end > item.start,
    )
  } catch {
    return []
  }
}

function writeStored(key: string, ranges: Highlight[]): void {
  try {
    window.localStorage.setItem(STORAGE_PREFIX + key, JSON.stringify(ranges))
  } catch {
    /* 忽略写入失败 */
  }
}

/** 合并重叠与相邻区间，保证不会嵌套。 */
function normalize(ranges: Highlight[]): Highlight[] {
  const sorted = [...ranges].sort((a, b) => a.start - b.start)
  const out: Highlight[] = []
  for (const range of sorted) {
    const last = out[out.length - 1]
    if (last && range.start <= last.end) {
      last.end = Math.max(last.end, range.end)
    } else {
      out.push({ ...range })
    }
  }
  return out
}

function clearMarks(root: HTMLElement): void {
  root.querySelectorAll("mark[data-juben-hl]").forEach((mark) => {
    const parent = mark.parentNode
    if (!parent) return
    while (mark.firstChild) parent.insertBefore(mark.firstChild, mark)
    parent.removeChild(mark)
    parent.normalize()
  })
}

function imageNameFromElement(
  image: HTMLImageElement,
  names: readonly string[],
): string | null {
  const sourceName = decodeURIComponent(
    new URL(image.currentSrc || image.src, window.location.href).pathname
      .split("/")
      .pop() ?? "",
  )
  for (const name of names) {
    const basename = name.replace(/\\/g, "/").split("/").pop() ?? name
    if (
      imageStem(basename) === imageStem(sourceName) ||
      imageStem(basename) === imageStem(image.alt)
    ) {
      return name
    }
  }
  return null
}

/** 把区间包成 <mark>；从后往前处理，避免前面的分割影响后面的偏移。 */
function applyMarks(root: HTMLElement, ranges: Highlight[]): void {
  if (ranges.length === 0) return

  const walker = document.createTreeWalker(root, NodeFilter.SHOW_TEXT)
  const nodes: Text[] = []
  let current = walker.nextNode()
  while (current) {
    nodes.push(current as Text)
    current = walker.nextNode()
  }

  let offset = 0
  const spans = nodes.map((text) => {
    const start = offset
    offset += text.data.length
    return { text, start, end: offset }
  })

  for (const range of [...ranges].sort((a, b) => b.start - a.start)) {
    for (const span of spans) {
      if (span.end <= range.start || span.start >= range.end) continue
      const localStart = Math.max(range.start, span.start) - span.start
      const localEnd = Math.min(range.end, span.end) - span.start
      if (localEnd <= localStart) continue
      const target = span.text
      if (!target.parentNode) continue

      target.splitText(localEnd)
      const middle = target.splitText(localStart)
      const mark = document.createElement("mark")
      mark.dataset.jubenHl = "1"
      mark.dataset.hlStart = String(range.start)
      mark.className = "juben-highlight"
      mark.title = "点击取消这处高亮"
      middle.parentNode?.replaceChild(mark, middle)
      mark.appendChild(middle)
    }
  }
}

/** 把 DOM 里的某个位置换算成「相对容器开头」的字符偏移。 */
function globalOffset(root: HTMLElement, node: Node, offset: number): number {
  const range = document.createRange()
  range.setStart(root, 0)
  range.setEnd(node, offset)
  return range.toString().length
}

/**
 * 可划词高亮的 Markdown 正文。
 *
 * 内容先用 `renderToStaticMarkup` 渲染成静态 HTML，再往里注入 `<mark>`；
 * 这样高亮层对 React 是不透明的，不会被 reconciliation 抹掉。
 * 高亮按 `scopeKey`（如 `sessionId:act`）存在浏览器本地。
 *
 */
export function HighlightableMarkdown({
  content,
  scopeKey,
  className,
  imageNames,
  onImageClick,
}: {
  content: string
  scopeKey: string
  className?: string
  imageNames?: readonly string[]
  onImageClick?: (name: string) => void
}) {
  const containerRef = useRef<HTMLDivElement>(null)
  const [ranges, setRanges] = useState<Highlight[]>(() => readStored(scopeKey))
  const [toolbar, setToolbar] = useState<{
    x: number
    y: number
    range: Highlight
    inside: boolean
  } | null>(null)

  const html = useMemo(
    () => renderToStaticMarkup(<Markdown content={content} className={className} />),
    [content, className],
  )

  // 换章（scopeKey 变化）时载入该章自己的高亮
  useEffect(() => {
    setRanges(readStored(scopeKey))
    setToolbar(null)
  }, [scopeKey])

  // 内容或本地高亮变化时重画标记。
  useEffect(() => {
    const container = containerRef.current
    if (!container) return
    clearMarks(container)
    applyMarks(container, ranges)
  }, [html, ranges])

  // 划词后浮现小工具条
  useEffect(() => {
    const evaluate = () => {
      const container = containerRef.current
      if (!container) return
      const selection = window.getSelection()
      if (!selection || selection.isCollapsed || selection.rangeCount === 0) {
        setToolbar(null)
        return
      }
      const domRange = selection.getRangeAt(0)
      if (!container.contains(domRange.commonAncestorContainer)) {
        setToolbar(null)
        return
      }
      const a = globalOffset(container, domRange.startContainer, domRange.startOffset)
      const b = globalOffset(container, domRange.endContainer, domRange.endOffset)
      const start = Math.min(a, b)
      const end = Math.max(a, b)
      if (end - start < 1) {
        setToolbar(null)
        return
      }
      const rect = domRange.getBoundingClientRect()
      setToolbar({
        x: rect.left + rect.width / 2,
        y: rect.top,
        range: { start, end },
        inside: ranges.some((item) => item.start <= start && end <= item.end),
      })
    }

    const onPointerUp = () => window.setTimeout(evaluate, 0)
    const onKeyUp = (event: KeyboardEvent) => {
      if (event.key === "Escape") setToolbar(null)
      else evaluate()
    }
    const onViewportChange = () => setToolbar(null)

    document.addEventListener("pointerup", onPointerUp)
    document.addEventListener("keyup", onKeyUp)
    window.addEventListener("scroll", onViewportChange, true)
    window.addEventListener("resize", onViewportChange)
    return () => {
      document.removeEventListener("pointerup", onPointerUp)
      document.removeEventListener("keyup", onKeyUp)
      window.removeEventListener("scroll", onViewportChange, true)
      window.removeEventListener("resize", onViewportChange)
    }
  }, [ranges])

  const commit = (next: Highlight[]) => {
    const normalized = normalize(next)
    setRanges(normalized)
    writeStored(scopeKey, normalized)
    window.getSelection()?.removeAllRanges()
    setToolbar(null)
  }

  const addHighlight = () => {
    if (!toolbar) return
    commit([...ranges, toolbar.range])
  }

  const removeHighlight = () => {
    if (!toolbar) return
    commit(
      ranges.filter(
        (item) => !(item.start <= toolbar.range.start && toolbar.range.end <= item.end),
      ),
    )
  }

  /** 点已高亮的文字 = 取消这处高亮 */
  const handleClick = (event: React.MouseEvent<HTMLDivElement>) => {
    const target = event.target as HTMLElement
    const image = target.closest("img")
    if (image instanceof HTMLImageElement && onImageClick && imageNames?.length) {
      const name = imageNameFromElement(image, imageNames)
      if (name) {
        event.preventDefault()
        onImageClick(name)
        return
      }
    }

    const mark = target.closest("mark[data-juben-hl]")
    if (!mark) return
    const start = Number((mark as HTMLElement).dataset.hlStart)
    if (!Number.isFinite(start)) return
    commit(ranges.filter((item) => item.start !== start))
  }

  const preventBlur = (event: React.MouseEvent) => event.preventDefault()

  return (
    <div onClick={handleClick}>
      {ranges.length > 0 ? (
        <div className="mb-3 flex items-center justify-end gap-3 text-caption text-muted-foreground">
          <span className="inline-flex items-center gap-1.5">
            <Highlighter className="size-3" />
            已高亮 {ranges.length} 处 · 点高亮文字可取消
          </span>
          <button
            type="button"
            onClick={() => commit([])}
            className="inline-flex items-center gap-1 text-accent underline"
          >
            <Eraser className="size-3" />
            全部清除
          </button>
        </div>
      ) : null}

      <div
        ref={containerRef}
        className={onImageClick ? "[&_img]:cursor-zoom-in" : undefined}
        dangerouslySetInnerHTML={{ __html: html }}
      />

      {toolbar ? (
        <div
          style={{
            position: "fixed",
            left: toolbar.x,
            top: toolbar.y - 10,
            transform: "translate(-50%, -100%)",
          }}
          className="z-50 flex items-center gap-1 rounded-full border border-border bg-popover p-1 shadow-overlay"
        >
          {toolbar.inside ? (
            <Button
              variant="ghost"
              size="sm"
              onMouseDown={preventBlur}
              onClick={removeHighlight}
            >
              <Eraser className="size-3.5" />
              取消高亮
            </Button>
          ) : (
            <Button
              variant="primary"
              size="sm"
              onMouseDown={preventBlur}
              onClick={addHighlight}
            >
              <Highlighter className="size-3.5" />
              高亮
            </Button>
          )}
        </div>
      ) : null}
    </div>
  )
}
