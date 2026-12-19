import { RotateCcw } from "lucide-react"
import { useEffect, useRef, useState } from "react"

import { Button } from "@/components/ui/button"
import { cn } from "@/lib/utils"

const MIN_SCALE = 1
const MAX_SCALE = 6
const ZOOM_SENSITIVITY = 0.0015

interface Offset {
  x: number
  y: number
}

interface DragState {
  pointerId: number
  startX: number
  startY: number
  offsetX: number
  offsetY: number
}

function clamp(value: number, minimum: number, maximum: number): number {
  return Math.min(maximum, Math.max(minimum, value))
}

export function ZoomableImage({
  src,
  alt,
  className,
}: {
  src: string
  alt: string
  className?: string
}) {
  const viewportRef = useRef<HTMLDivElement>(null)
  const imageRef = useRef<HTMLImageElement>(null)
  const dragRef = useRef<DragState | null>(null)
  const [scale, setScale] = useState(MIN_SCALE)
  const [offset, setOffset] = useState<Offset>({ x: 0, y: 0 })
  const [dragging, setDragging] = useState(false)

  const clampOffset = (next: Offset, nextScale: number): Offset => {
    const image = imageRef.current
    const viewport = viewportRef.current
    if (!image || !viewport || nextScale <= MIN_SCALE) return { x: 0, y: 0 }

    const maxX = Math.max(0, (image.offsetWidth * nextScale - viewport.clientWidth) / 2)
    const maxY = Math.max(
      0,
      (image.offsetHeight * nextScale - viewport.clientHeight) / 2,
    )
    return {
      x: clamp(next.x, -maxX, maxX),
      y: clamp(next.y, -maxY, maxY),
    }
  }

  useEffect(() => {
    dragRef.current = null
    setDragging(false)
    setScale(MIN_SCALE)
    setOffset({ x: 0, y: 0 })
  }, [src])

  useEffect(() => {
    const viewport = viewportRef.current
    if (!viewport) return

    const onWheel = (event: WheelEvent) => {
      event.preventDefault()
      if ((event.target as HTMLElement).closest("button")) return

      const rect = viewport.getBoundingClientRect()
      const pointerX = event.clientX - (rect.left + rect.width / 2)
      const pointerY = event.clientY - (rect.top + rect.height / 2)
      const nextScale = clamp(
        scale * Math.exp(-event.deltaY * ZOOM_SENSITIVITY),
        MIN_SCALE,
        MAX_SCALE,
      )
      const ratio = nextScale / scale
      const nextOffset = clampOffset(
        {
          x: pointerX - (pointerX - offset.x) * ratio,
          y: pointerY - (pointerY - offset.y) * ratio,
        },
        nextScale,
      )
      setScale(nextScale)
      setOffset(nextOffset)
    }

    viewport.addEventListener("wheel", onWheel, { passive: false })
    return () => viewport.removeEventListener("wheel", onWheel)
  }, [offset, scale])

  const reset = () => {
    dragRef.current = null
    setDragging(false)
    setScale(MIN_SCALE)
    setOffset({ x: 0, y: 0 })
  }

  const zoomTo = (nextScale: number, clientX: number, clientY: number) => {
    const viewport = viewportRef.current
    if (!viewport) return
    const rect = viewport.getBoundingClientRect()
    const pointerX = clientX - (rect.left + rect.width / 2)
    const pointerY = clientY - (rect.top + rect.height / 2)
    const ratio = nextScale / scale
    setOffset(
      clampOffset(
        {
          x: pointerX - (pointerX - offset.x) * ratio,
          y: pointerY - (pointerY - offset.y) * ratio,
        },
        nextScale,
      ),
    )
    setScale(nextScale)
  }

  const handleDoubleClick = (event: React.MouseEvent<HTMLDivElement>) => {
    if (scale > MIN_SCALE) {
      reset()
      return
    }
    zoomTo(Math.min(2, MAX_SCALE), event.clientX, event.clientY)
  }

  const handlePointerDown = (event: React.PointerEvent<HTMLImageElement>) => {
    if (scale <= MIN_SCALE || event.button !== 0) return
    event.preventDefault()
    event.currentTarget.setPointerCapture(event.pointerId)
    dragRef.current = {
      pointerId: event.pointerId,
      startX: event.clientX,
      startY: event.clientY,
      offsetX: offset.x,
      offsetY: offset.y,
    }
    setDragging(true)
  }

  const handlePointerMove = (event: React.PointerEvent<HTMLImageElement>) => {
    const drag = dragRef.current
    if (!drag || drag.pointerId !== event.pointerId) return
    setOffset(
      clampOffset(
        {
          x: drag.offsetX + event.clientX - drag.startX,
          y: drag.offsetY + event.clientY - drag.startY,
        },
        scale,
      ),
    )
  }

  const finishDrag = (event: React.PointerEvent<HTMLImageElement>) => {
    const drag = dragRef.current
    if (!drag || drag.pointerId !== event.pointerId) return
    if (event.currentTarget.hasPointerCapture(event.pointerId)) {
      event.currentTarget.releasePointerCapture(event.pointerId)
    }
    dragRef.current = null
    setDragging(false)
  }

  return (
    <div
      ref={viewportRef}
      onDoubleClick={handleDoubleClick}
      className={cn(
        "relative flex h-[70vh] w-full touch-none select-none items-center justify-center overflow-hidden rounded-card bg-surface-soft",
        className,
      )}
    >
      <img
        ref={imageRef}
        src={src}
        alt={alt}
        draggable={false}
        onPointerDown={handlePointerDown}
        onPointerMove={handlePointerMove}
        onPointerUp={finishDrag}
        onPointerCancel={finishDrag}
        style={{
          transform: `translate3d(${offset.x}px, ${offset.y}px, 0) scale(${scale})`,
          transformOrigin: "center center",
        }}
        className={cn(
          "max-h-full max-w-full object-contain will-change-transform",
          scale > MIN_SCALE
            ? dragging
              ? "cursor-grabbing"
              : "cursor-grab"
            : "cursor-zoom-in",
          dragging ? "transition-none" : "transition-transform duration-75 ease-out",
        )}
      />

      {scale > MIN_SCALE ? (
        <Button
          type="button"
          variant="secondary"
          size="icon"
          aria-label="重置图片缩放"
          title="重置图片缩放"
          onPointerDown={(event) => event.stopPropagation()}
          onClick={reset}
          className="absolute right-3 top-3 z-10"
        >
          <RotateCcw className="size-4" />
        </Button>
      ) : null}
    </div>
  )
}
