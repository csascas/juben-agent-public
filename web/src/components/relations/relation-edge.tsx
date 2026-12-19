import {
  BaseEdge,
  EdgeLabelRenderer,
  useInternalNode,
  type Edge,
  type EdgeProps,
  type InternalNode,
} from "@xyflow/react"

import type { RelationEdge, RelationEdgeCategory } from "@/lib/api-types"
import { cn } from "@/lib/utils"

export const CATEGORY_LABELS: Record<RelationEdgeCategory, string> = {
  family: "亲属",
  romance: "情感",
  friend: "朋友",
  work: "合作",
  hostile: "敌对",
  debt: "债务",
  suspect: "怀疑",
  other: "其他",
}

export const CATEGORY_COLORS: Record<RelationEdgeCategory, string> = {
  family: "#d97706",
  romance: "#db6f93",
  friend: "#2f9d6c",
  work: "#3b7fd4",
  hostile: "#d84c4c",
  debt: "#8b6bc7",
  suspect: "#b7791f",
  other: "#7b8496",
}

export interface RelationFlowEdgeData extends Record<string, unknown> {
  relation: RelationEdge
  /** 同一对节点间的平行边序号（0-based） */
  parallelIndex?: number
  /** 同一对节点间的平行边总数 */
  parallelCount?: number
  /** 选中其它人物时淡化非直接关联边 */
  dimmed?: boolean
}

export type RelationFlowEdge = Edge<RelationFlowEdgeData, "relation">

const FALLBACK_W = 192
const FALLBACK_H = 82

function nodeBox(node: InternalNode): {
  cx: number
  cy: number
  hw: number
  hh: number
} {
  const w = node.measured.width ?? FALLBACK_W
  const h = node.measured.height ?? FALLBACK_H
  const pos = node.internals.positionAbsolute
  return {
    cx: pos.x + w / 2,
    cy: pos.y + h / 2,
    hw: w / 2,
    hh: h / 2,
  }
}

/**
 * 求从矩形中心出发、朝向目标点的射线与矩形边框的交点，
 * 让连线永远从最近边缘平滑发出，彻底避免绕过节点背面。
 */
function intersectRectBorder(
  box: { cx: number; cy: number; hw: number; hh: number },
  targetX: number,
  targetY: number,
  padding = 4,
): { x: number; y: number } {
  const dx = targetX - box.cx
  const dy = targetY - box.cy
  if (Math.abs(dx) < 0.01 && Math.abs(dy) < 0.01) {
    return { x: box.cx, y: box.cy }
  }
  const hw = box.hw + padding
  const hh = box.hh + padding
  const tx = Math.abs(dx) > 0.01 ? hw / Math.abs(dx) : Infinity
  const ty = Math.abs(dy) > 0.01 ? hh / Math.abs(dy) : Infinity
  const t = Math.min(tx, ty)
  return {
    x: box.cx + dx * t,
    y: box.cy + dy * t,
  }
}

export function RelationEdgeComponent({
  id,
  source,
  target,
  sourceX,
  sourceY,
  targetX,
  targetY,
  data,
  selected,
  markerStart,
  markerEnd,
}: EdgeProps<RelationFlowEdge>) {
  const sourceNode = useInternalNode(source)
  const targetNode = useInternalNode(target)

  const relation = data?.relation
  const color = relation
    ? CATEGORY_COLORS[relation.category] ?? CATEGORY_COLORS.other
    : CATEGORY_COLORS.other
  const label = relation?.label.trim() || (relation ? CATEGORY_LABELS[relation.category] : "")
  const dimmed = Boolean(data?.dimmed) && !selected

  const parallelIndex = data?.parallelIndex ?? 0
  const parallelCount = data?.parallelCount ?? 1

  let sx = sourceX
  let sy = sourceY
  let tx = targetX
  let ty = targetY

  // 计算平行边的对称法向曲率偏移（保证相同两节点间多条边不重叠、且方向对称稳定）
  let curveOffset = 0
  if (parallelCount > 1) {
    const centered = parallelIndex - (parallelCount - 1) / 2
    curveOffset = centered * 58
  }

  let controlX = (sx + tx) / 2
  let controlY = (sy + ty) / 2

  if (sourceNode && targetNode) {
    const sBox = nodeBox(sourceNode)
    const tBox = nodeBox(targetNode)

    // 法向量方向基于规范化节点顺序（小 ID -> 大 ID），保证 A->B 和 B->A 往相反两侧弯曲
    const canonicalForward = source < target
    const cdx = canonicalForward ? tBox.cx - sBox.cx : sBox.cx - tBox.cx
    const cdy = canonicalForward ? tBox.cy - sBox.cy : sBox.cy - tBox.cy
    const dist = Math.hypot(cdx, cdy) || 1
    const perpX = -cdy / dist
    const perpY = cdx / dist

    controlX = (sBox.cx + tBox.cx) / 2 + perpX * curveOffset
    controlY = (sBox.cy + tBox.cy) / 2 + perpY * curveOffset

    // 起止点朝控制点方向求边框交点，弯曲自然、箭头方向精准
    const sPt = intersectRectBorder(sBox, controlX, controlY, 3)
    const tPt = intersectRectBorder(tBox, controlX, controlY, 5)
    sx = sPt.x
    sy = sPt.y
    tx = tPt.x
    ty = tPt.y
  }

  const edgePath =
    Math.abs(curveOffset) > 0.5
      ? `M ${sx} ${sy} Q ${controlX} ${controlY} ${tx} ${ty}`
      : `M ${sx} ${sy} L ${tx} ${ty}`

  // 二次贝塞尔曲线 t=0.5 处的精确中点坐标
  const labelX = 0.25 * sx + 0.5 * controlX + 0.25 * tx
  const labelY = 0.25 * sy + 0.5 * controlY + 0.25 * ty

  const strokeDasharray =
    relation?.certainty === "rumor"
      ? "3 4"
      : relation?.certainty === "guess"
        ? "6 4"
        : undefined

  return (
    <>
      <BaseEdge
        id={id}
        path={edgePath}
        markerStart={markerStart}
        markerEnd={markerEnd}
        interactionWidth={18}
        style={{
          stroke: color,
          strokeWidth: selected ? 2.6 : 1.75,
          strokeDasharray,
          opacity: dimmed ? 0.14 : selected ? 1 : 0.85,
          transition: "opacity 160ms ease, stroke-width 160ms ease",
        }}
      />
      {label && !dimmed ? (
        <EdgeLabelRenderer>
          <div
            style={{
              position: "absolute",
              transform: `translate(-50%, -50%) translate(${labelX}px, ${labelY}px)`,
              pointerEvents: "all",
            }}
            className="nodrag nopan"
          >
            <span
              className={cn(
                "inline-flex max-w-[140px] items-center gap-1 rounded-full border px-2 py-0.5 text-[11px] leading-4 font-medium shadow-xs transition-all duration-150",
                selected
                  ? "scale-105 border-primary bg-card text-foreground ring-2 ring-primary/25"
                  : "border-border/80 bg-card/95 text-foreground/90 hover:border-foreground/30",
              )}
            >
              <span
                className="size-1.5 shrink-0 rounded-full"
                style={{ backgroundColor: color }}
              />
              <span className="truncate">{label}</span>
            </span>
          </div>
        </EdgeLabelRenderer>
      ) : null}
    </>
  )
}
