import { AlertTriangle, Info, ShieldAlert, X, type LucideIcon } from "lucide-react"
import type { ReactNode } from "react"

import { cn } from "@/lib/utils"

type Tone = "info" | "warning" | "danger"

const TONES: Record<Tone, { wrap: string; icon: LucideIcon }> = {
  info: { wrap: "border-info/35 bg-info/10 text-info", icon: Info },
  warning: { wrap: "border-warning/35 bg-warning/10 text-warning", icon: AlertTriangle },
  danger: { wrap: "border-danger/35 bg-danger/10 text-danger", icon: ShieldAlert },
}

/** 顶栏上方的全局横幅（断线、会话上限、未配置模型）。 */
export function Banner({
  tone = "info",
  children,
  action,
  onDismiss,
  className,
}: {
  tone?: Tone
  children: ReactNode
  action?: ReactNode
  onDismiss?: () => void
  className?: string
}) {
  const { wrap, icon: Icon } = TONES[tone]
  return (
    <div
      role="status"
      className={cn(
        "flex items-center gap-2.5 border-b px-4 py-2 text-caption lg:px-6",
        wrap,
        className,
      )}
    >
      <Icon className="size-3.5 shrink-0" />
      <div className="min-w-0 flex-1">{children}</div>
      {action}
      {onDismiss ? (
        <button
          type="button"
          onClick={onDismiss}
          aria-label="关闭提示"
          className="shrink-0 rounded-control p-1 transition-colors hover:bg-black/10"
        >
          <X className="size-3.5" />
        </button>
      ) : null}
    </div>
  )
}
