import { useState } from "react"

import { cn } from "@/lib/utils"

/** 保持原版封面的完整比例，也供对局卡片复用。 */
export function ScriptCover({
  name,
  coverUrl,
  className,
}: {
  name: string
  coverUrl?: string | null
  className?: string
}) {
  const [failedUrl, setFailedUrl] = useState<string | null>(null)
  const src = coverUrl && coverUrl !== failedUrl ? coverUrl : null

  return (
    <div
      className={cn(
        "relative aspect-[3/4] w-full overflow-hidden border-b border-border bg-surface-soft",
        className,
      )}
    >
      {src ? (
        <img
          src={src}
          alt={`《${name}》封面`}
          loading="lazy"
          decoding="async"
          onError={() => setFailedUrl(src)}
          className="size-full object-contain"
        />
      ) : (
        <div
          aria-hidden
          className="grid size-full place-items-center bg-gradient-to-br from-primary/25 via-popover to-accent/20"
        >
          <span className="text-[2.5rem] leading-none font-semibold text-foreground/60">
            {name.slice(0, 1)}
          </span>
        </div>
      )}
    </div>
  )
}
