import { AlertTriangle, Loader2, type LucideIcon } from "lucide-react"
import type { ReactNode } from "react"

import { Button } from "@/components/ui/button"
import { Skeleton } from "@/components/ui/skeleton"
import { describeError } from "@/lib/queries"
import { cn } from "@/lib/utils"

export function LoadingState({
  label = "载入中",
  className,
}: {
  label?: string
  className?: string
}) {
  return (
    <div
      className={cn(
        "flex flex-col items-center justify-center gap-3 py-16 text-muted-foreground",
        className,
      )}
    >
      <Loader2 className="size-5 animate-spin" />
      <p className="text-caption">{label}</p>
    </div>
  )
}

export function LoadingRows({
  rows = 3,
  className,
}: {
  rows?: number
  className?: string
}) {
  return (
    <div className={cn("space-y-3", className)}>
      {Array.from({ length: rows }).map((_, index) => (
        <Skeleton key={index} className="h-20 w-full rounded-card" />
      ))}
    </div>
  )
}

export function EmptyState({
  icon: Icon,
  title,
  description,
  action,
  className,
}: {
  icon?: LucideIcon
  title: string
  description?: string
  action?: ReactNode
  className?: string
}) {
  return (
    <div
      className={cn(
        "flex flex-col items-center justify-center rounded-card border border-dashed border-border px-6 py-14 text-center",
        className,
      )}
    >
      {Icon ? (
        <span className="mb-4 flex size-11 items-center justify-center rounded-full border border-border bg-surface-soft text-muted-foreground">
          <Icon className="size-5" />
        </span>
      ) : null}
      <h3 className="text-h2 text-foreground">{title}</h3>
      {description ? (
        <p className="mt-1.5 max-w-md text-caption text-muted-foreground">
          {description}
        </p>
      ) : null}
      {action ? <div className="mt-5">{action}</div> : null}
    </div>
  )
}

export function ErrorState({
  error,
  onRetry,
  className,
}: {
  error: unknown
  onRetry?: () => void
  className?: string
}) {
  const copy = describeError(error)
  return (
    <div
      className={cn(
        "flex flex-col items-center justify-center rounded-card border border-danger/30 bg-danger/5 px-6 py-12 text-center",
        className,
      )}
    >
      <span className="mb-4 flex size-11 items-center justify-center rounded-full border border-danger/30 bg-danger/10 text-danger">
        <AlertTriangle className="size-5" />
      </span>
      <h3 className="text-h2 text-foreground">{copy.title}</h3>
      <p className="mt-1.5 max-w-md text-caption text-muted-foreground">
        {copy.description}
      </p>
      {onRetry ? (
        <Button className="mt-5" variant="secondary" size="sm" onClick={onRetry}>
          重试
        </Button>
      ) : null}
    </div>
  )
}

export function InlineNotice({
  tone = "info",
  title,
  children,
  className,
}: {
  tone?: "info" | "warning" | "danger" | "success"
  title?: string
  children?: ReactNode
  className?: string
}) {
  const tones = {
    info: "border-info/30 bg-info/8 text-info",
    warning: "border-warning/30 bg-warning/8 text-warning",
    danger: "border-danger/30 bg-danger/8 text-danger",
    success: "border-success/30 bg-success/8 text-success",
  } as const
  return (
    <div
      className={cn(
        "rounded-card border px-4 py-3 text-caption",
        tones[tone],
        className,
      )}
    >
      {title ? <p className="font-medium">{title}</p> : null}
      {children ? <div className="mt-1 text-muted-foreground">{children}</div> : null}
    </div>
  )
}
