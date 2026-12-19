import type { ComponentProps } from "react"

import { cn } from "@/lib/utils"

/** 朴素表格（统计明细、接口清单）。 */
export function Table({ className, ...props }: ComponentProps<"table">) {
  return (
    <div className="w-full overflow-x-auto">
      <table
        className={cn("w-full border-collapse text-caption", className)}
        {...props}
      />
    </div>
  )
}

export function TableHead({ className, ...props }: ComponentProps<"thead">) {
  return (
    <thead
      className={cn(
        "border-y border-border bg-surface-soft text-left text-muted-foreground",
        className,
      )}
      {...props}
    />
  )
}

export function TableBody({ className, ...props }: ComponentProps<"tbody">) {
  return <tbody className={className} {...props} />
}

export function TableRow({ className, ...props }: ComponentProps<"tr">) {
  return (
    <tr
      className={cn(
        "border-b border-border/70 transition-colors duration-[120ms] last:border-0 hover:bg-surface-soft/60",
        className,
      )}
      {...props}
    />
  )
}

export function TableHeaderCell({ className, ...props }: ComponentProps<"th">) {
  return (
    <th
      className={cn("px-3 py-2.5 font-medium whitespace-nowrap", className)}
      {...props}
    />
  )
}

export function TableCell({ className, ...props }: ComponentProps<"td">) {
  return <td className={cn("px-3 py-2.5", className)} {...props} />
}
