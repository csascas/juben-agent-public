import { cn } from "@/lib/utils"

/**
 * 极简折线图（内联 SVG，无图表依赖）。
 *
 * 统计页用；数据点密度不高，画网格 + 折线 + 面积填充即可。
 */
export function LineChart({
  values,
  labels,
  height = 180,
  className,
}: {
  values: number[]
  labels?: string[]
  height?: number
  className?: string
}) {
  if (values.length < 2) return null

  const max = Math.max(...values)
  const min = Math.min(...values)
  const span = max - min || 1
  const stepX = 100 / (values.length - 1)
  // 上下各留 10% 余量，避免线贴边
  const points = values.map((value, index) => ({
    x: index * stepX,
    y: 10 + (1 - (value - min) / span) * 80,
  }))
  const line = points
    .map((point, index) => `${index === 0 ? "M" : "L"}${point.x.toFixed(2)},${point.y.toFixed(2)}`)
    .join(" ")
  const area = `${line} L100,100 L0,100 Z`

  return (
    <div className={cn("w-full", className)} style={{ height }}>
      <svg
        viewBox="0 0 100 100"
        preserveAspectRatio="none"
        className="h-full w-full"
        role="img"
        aria-label="趋势图"
      >
        {[0, 1, 2, 3, 4].map((index) => (
          <line
            key={index}
            x1={0}
            x2={100}
            y1={10 + index * 20}
            y2={10 + index * 20}
            stroke="var(--border)"
            strokeWidth={1}
            strokeDasharray="3 5"
            vectorEffect="non-scaling-stroke"
          />
        ))}
        <path
          d={area}
          fill="color-mix(in oklab, var(--primary) 14%, transparent)"
        />
        <path
          d={line}
          fill="none"
          stroke="var(--primary)"
          strokeWidth={2}
          strokeLinecap="round"
          strokeLinejoin="round"
          vectorEffect="non-scaling-stroke"
        />
      </svg>
      {labels && labels.length === values.length ? (
        <div className="mt-2 flex justify-between font-mono text-[11px] text-muted-foreground">
          {labels.map((label, index) => (
            <span key={`${label}-${index}`}>{label}</span>
          ))}
        </div>
      ) : null}
    </div>
  )
}
