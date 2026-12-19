import { cn } from "@/lib/utils"

export type AvatarKind = "host" | "human" | "player" | "system"

const TONES: Record<AvatarKind, string> = {
  host: "border-primary/50 bg-primary/15 text-accent",
  human: "border-info/45 bg-info/12 text-info",
  player: "border-border bg-surface-soft text-muted-foreground",
  system: "border-border bg-muted text-muted-foreground",
}

const SIZES = {
  sm: "size-7 text-[11px]",
  md: "size-8 text-caption",
  lg: "size-10 text-body",
} as const

/** 角色 / 玩家头像（无头像图时用名字首字）。 */
export function Avatar({
  name,
  kind = "player",
  size = "md",
  className,
}: {
  name: string
  kind?: AvatarKind
  size?: keyof typeof SIZES
  className?: string
}) {
  const initial = (name || "?").trim().slice(0, 1) || "?"
  return (
    <span
      aria-hidden
      className={cn(
        "flex shrink-0 items-center justify-center rounded-full border font-medium select-none",
        SIZES[size],
        TONES[kind],
        className,
      )}
    >
      {initial}
    </span>
  )
}
