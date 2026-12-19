import { cn } from "@/lib/utils"

type Tone = "primary" | "success" | "warning" | "danger"

const TONES: Record<Tone, string> = {
  primary: "bg-primary",
  success: "bg-success",
  warning: "bg-warning",
  danger: "bg-danger",
}

/** 细进度条（章节进度、初始化进度、缓存命中率）。 */
export function Progress({
  value,
  max = 100,
  tone = "primary",
  className,
}: {
  value: number
  max?: number
  tone?: Tone
  className?: string
}) {
  const percent =
    max > 0 ? Math.min(100, Math.max(0, (value / max) * 100)) : 0
  return (
    <div
      role="progressbar"
      aria-valuenow={Math.round(value)}
      aria-valuemin={0}
      aria-valuemax={max}
      className={cn("h-1.5 w-full overflow-hidden rounded-full bg-muted", className)}
    >
      <div
        className={cn(
          "h-full rounded-full transition-[width] duration-[240ms] ease-out-soft",
          TONES[tone],
        )}
        style={{ width: `${percent}%` }}
      />
    </div>
  )
}
