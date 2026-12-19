import { cn } from "@/lib/utils"

/** 受控滑杆：已填充部分用主色，滑块白色。 */
export function Slider({
  className,
  value,
  min = 0,
  max = 100,
  step = 1,
  onValueChange,
  disabled,
  "aria-label": ariaLabel,
}: {
  className?: string
  value: number
  min?: number
  max?: number
  step?: number
  onValueChange: (value: number) => void
  disabled?: boolean
  "aria-label"?: string
}) {
  const percent = max > min ? ((value - min) / (max - min)) * 100 : 0
  return (
    <input
      type="range"
      min={min}
      max={max}
      step={step}
      value={value}
      disabled={disabled}
      aria-label={ariaLabel}
      onChange={(event) => onValueChange(Number(event.target.value))}
      style={{
        background: `linear-gradient(to right, var(--primary) ${percent}%, var(--muted) ${percent}%)`,
      }}
      className={cn(
        "h-1.5 w-full cursor-pointer appearance-none rounded-full outline-none",
        "[&::-webkit-slider-thumb]:size-4 [&::-webkit-slider-thumb]:appearance-none [&::-webkit-slider-thumb]:rounded-full [&::-webkit-slider-thumb]:border-2 [&::-webkit-slider-thumb]:border-primary [&::-webkit-slider-thumb]:bg-white [&::-webkit-slider-thumb]:shadow-[0_1px_3px_rgb(0_0_0/0.35)] [&::-webkit-slider-thumb]:transition-transform",
        "[&::-moz-range-thumb]:size-4 [&::-moz-range-thumb]:rounded-full [&::-moz-range-thumb]:border-2 [&::-moz-range-thumb]:border-primary [&::-moz-range-thumb]:bg-white",
        "focus-visible:[&::-webkit-slider-thumb]:ring-4 focus-visible:[&::-webkit-slider-thumb]:ring-ring/25",
        "disabled:cursor-not-allowed disabled:opacity-45",
        className,
      )}
    />
  )
}
