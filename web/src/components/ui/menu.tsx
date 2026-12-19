import { useEffect, useRef, useState, type ReactNode } from "react"

import { cn } from "@/lib/utils"

/**
 * 轻量下拉菜单（无额外依赖）。
 *
 * 用法：`<Menu trigger={<Button …>更多</Button>}>…items…</Menu>`
 * 点触发器展开，点空白 / Esc 关闭。
 */
export function Menu({
  trigger,
  children,
  align = "end",
  className,
}: {
  trigger: ReactNode
  children: ReactNode
  align?: "start" | "end"
  className?: string
}) {
  const [open, setOpen] = useState(false)
  const rootRef = useRef<HTMLDivElement>(null)

  useEffect(() => {
    if (!open) return
    const onPointerDown = (event: MouseEvent) => {
      if (rootRef.current && !rootRef.current.contains(event.target as Node)) {
        setOpen(false)
      }
    }
    const onKeyDown = (event: KeyboardEvent) => {
      if (event.key === "Escape") setOpen(false)
    }
    document.addEventListener("mousedown", onPointerDown)
    document.addEventListener("keydown", onKeyDown)
    return () => {
      document.removeEventListener("mousedown", onPointerDown)
      document.removeEventListener("keydown", onKeyDown)
    }
  }, [open])

  return (
    <div ref={rootRef} className="relative">
      <div
        className="contents"
        onClick={() => setOpen((value) => !value)}
        aria-haspopup="menu"
        aria-expanded={open}
      >
        {trigger}
      </div>
      {open ? (
        <div
          role="menu"
          onClick={() => setOpen(false)}
          className={cn(
            "absolute z-40 mt-1 min-w-44 overflow-hidden rounded-card border border-border bg-popover p-1 shadow-overlay data-[state=open]:animate-rise",
            align === "end" ? "right-0" : "left-0",
            className,
          )}
        >
          {children}
        </div>
      ) : null}
    </div>
  )
}

export function MenuItem({
  className,
  destructive = false,
  icon: Icon,
  children,
  ...props
}: React.ComponentProps<"button"> & {
  destructive?: boolean
  icon?: React.ComponentType<{ className?: string }>
}) {
  return (
    <button
      type="button"
      role="menuitem"
      className={cn(
        "flex w-full items-center gap-2.5 rounded-control px-2.5 py-2 text-left text-body transition-colors duration-[120ms] outline-none",
        destructive
          ? "text-danger hover:bg-danger/12"
          : "text-muted-foreground hover:bg-muted hover:text-foreground",
        "disabled:pointer-events-none disabled:opacity-45",
        className,
      )}
      {...props}
    >
      {Icon ? <Icon className="size-3.5 shrink-0" /> : null}
      <span className="truncate">{children}</span>
    </button>
  )
}

export function MenuSeparator() {
  return <div role="separator" className="my-1 h-px bg-border" />
}

export function MenuLabel({ children }: { children: ReactNode }) {
  return (
    <p className="px-2.5 pt-1.5 pb-1 text-[11px] tracking-[0.06em] text-muted-foreground/80 uppercase">
      {children}
    </p>
  )
}
