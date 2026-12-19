import { cn } from "@/lib/utils"

type Tone = "online" | "offline" | "pending" | "warning"

export function StatusDot({
  tone,
  pulse = false,
  className,
}: {
  tone: Tone
  pulse?: boolean
  className?: string
}) {
  const tones: Record<Tone, string> = {
    online: "bg-success",
    offline: "bg-danger",
    pending: "bg-muted-foreground",
    warning: "bg-warning",
  }
  return (
    <span
      className={cn(
        "inline-block size-1.5 shrink-0 rounded-full",
        tones[tone],
        pulse && "animate-pulse-soft",
        className,
      )}
    />
  )
}
