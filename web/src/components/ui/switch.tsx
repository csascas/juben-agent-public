import type { ComponentProps } from "react"

import { cn } from "@/lib/utils"

/** 无障碍开关（role="switch"），设计稿里的粉色滑块。 */
export function Switch({
  className,
  checked,
  onCheckedChange,
  disabled,
  ...props
}: Omit<ComponentProps<"button">, "onChange" | "children"> & {
  checked: boolean
  onCheckedChange: (checked: boolean) => void
}) {
  return (
    <button
      type="button"
      role="switch"
      aria-checked={checked}
      disabled={disabled}
      onClick={() => onCheckedChange(!checked)}
      className={cn(
        "relative inline-flex h-5 w-9 shrink-0 cursor-pointer items-center rounded-full border transition-colors duration-[180ms] ease-out-soft outline-none focus-visible:ring-2 focus-visible:ring-ring/40 disabled:cursor-not-allowed disabled:opacity-45",
        checked ? "border-primary bg-primary" : "border-border bg-input",
        className,
      )}
      {...props}
    >
      <span
        className={cn(
          "pointer-events-none block size-3.5 rounded-full bg-white shadow-[0_1px_3px_rgb(0_0_0/0.3)] transition-transform duration-[180ms] ease-out-soft",
          checked ? "translate-x-[17px]" : "translate-x-[2px]",
        )}
      />
    </button>
  )
}
