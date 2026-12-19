import * as LabelPrimitive from "@radix-ui/react-label"
import type { ComponentProps } from "react"

import { cn } from "@/lib/utils"

export function Label({
  className,
  ...props
}: ComponentProps<typeof LabelPrimitive.Root>) {
  return (
    <LabelPrimitive.Root
      className={cn(
        "flex items-center gap-2 text-caption font-medium text-muted-foreground select-none",
        className,
      )}
      {...props}
    />
  )
}
