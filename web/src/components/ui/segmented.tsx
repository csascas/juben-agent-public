import type { ReactNode } from "react"

import { cn } from "@/lib/utils"

export interface SegmentedOption<T extends string | number> {
  value: T
  label: ReactNode
}

/** 分段控件（筛选、编辑/预览切换、视图切换）。 */
export function Segmented<T extends string | number>({
  value,
  onChange,
  options,
  className,
}: {
  value: T
  onChange: (value: T) => void
  options: Array<SegmentedOption<T>>
  className?: string
}) {
  return (
    <div
      role="tablist"
      className={cn(
        "inline-flex items-center gap-1 rounded-control border border-border bg-surface-soft p-1",
        className,
      )}
    >
      {options.map((option) => {
        const active = option.value === value
        return (
          <button
            key={String(option.value)}
            type="button"
            role="tab"
            aria-selected={active}
            onClick={() => onChange(option.value)}
            className={cn(
              "inline-flex h-8 items-center gap-1.5 rounded-[6px] px-3 text-caption font-medium transition-colors duration-[120ms] outline-none",
              active
                ? "bg-card text-foreground shadow-[0_1px_0_0_var(--border)]"
                : "text-muted-foreground hover:text-foreground",
            )}
          >
            {option.label}
          </button>
        )
      })}
    </div>
  )
}
