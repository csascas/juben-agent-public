import { ChevronDown } from "lucide-react"
import { useState, type ReactNode } from "react"

import { cn } from "@/lib/utils"

/** 可折叠分组（设置抽屉里的「推理模型参数」等）。 */
export function Collapsible({
  title,
  hint,
  defaultOpen = false,
  children,
  className,
}: {
  title: string
  hint?: ReactNode
  defaultOpen?: boolean
  children: ReactNode
  className?: string
}) {
  const [open, setOpen] = useState(defaultOpen)

  return (
    <section className={cn("border-t border-border pt-4", className)}>
      <button
        type="button"
        onClick={() => setOpen((value) => !value)}
        aria-expanded={open}
        className="flex w-full items-center gap-2 text-left outline-none"
      >
        <ChevronDown
          className={cn(
            "size-3.5 shrink-0 text-muted-foreground transition-transform duration-[180ms] ease-out-soft",
            open && "rotate-180",
          )}
        />
        <span className="text-h2 text-foreground">{title}</span>
        {hint ? (
          <span className="ml-auto max-w-32 truncate text-caption text-muted-foreground">
            {hint}
          </span>
        ) : null}
      </button>
      {open ? <div className="mt-2">{children}</div> : null}
    </section>
  )
}
