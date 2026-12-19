import { Handle, Position, type Node, type NodeProps } from "@xyflow/react"
import { UserRound } from "lucide-react"
import { memo } from "react"

import type { RelationNode } from "@/lib/api-types"
import { cn } from "@/lib/utils"

export interface PersonNodeData extends Record<string, unknown> {
  relation: RelationNode
  tone: number
  /** 聚焦查看其它人物关系时轻淡化非关联节点 */
  dimmed?: boolean
}

export type PersonFlowNode = Node<PersonNodeData, "person">

const TONES = [
  "border-rose-300/70 bg-rose-100 text-rose-700 dark:border-rose-800/70 dark:bg-rose-950/50 dark:text-rose-200",
  "border-orange-300/70 bg-orange-100 text-orange-700 dark:border-orange-800/70 dark:bg-orange-950/50 dark:text-orange-200",
  "border-amber-300/70 bg-amber-100 text-amber-700 dark:border-amber-800/70 dark:bg-amber-950/50 dark:text-amber-200",
  "border-emerald-300/70 bg-emerald-100 text-emerald-700 dark:border-emerald-800/70 dark:bg-emerald-950/50 dark:text-emerald-200",
  "border-sky-300/70 bg-sky-100 text-sky-700 dark:border-sky-800/70 dark:bg-sky-950/50 dark:text-sky-200",
  "border-violet-300/70 bg-violet-100 text-violet-700 dark:border-violet-800/70 dark:bg-violet-950/50 dark:text-violet-200",
] as const

const HANDLE_CLASS =
  "!size-2.5 !border-2 !border-card !bg-accent opacity-0 transition-opacity duration-150 group-hover:opacity-100"

function PersonNodeComponent({
  data,
  selected,
}: NodeProps<PersonFlowNode>) {
  const relation = data.relation
  const label = relation.label.trim() || "未命名人物"
  const initial = Array.from(label)[0] ?? "?"
  const aliases = relation.aliases
    .map((alias) => alias.trim())
    .filter(Boolean)
  const dimmed = Boolean(data.dimmed) && !selected

  return (
    <div
      className={cn(
        "group relative w-48 rounded-card border bg-card px-3 py-2.5 text-card-foreground shadow-[0_8px_22px_-18px_rgb(0_0_0/0.55)] transition-[border-color,box-shadow,opacity] duration-150",
        selected
          ? "border-primary shadow-[0_0_0_2px_color-mix(in_oklab,var(--primary)_38%,transparent)]"
          : "border-border hover:border-foreground/25",
        dimmed && "opacity-35",
      )}
    >
      {/* 四向自由锚点（配合 ConnectionMode.Loose，任意方向皆可拖拽连线） */}
      <Handle
        id="top"
        type="source"
        position={Position.Top}
        className={cn(HANDLE_CLASS, selected && "opacity-100")}
      />
      <Handle
        id="right"
        type="source"
        position={Position.Right}
        className={cn(HANDLE_CLASS, selected && "opacity-100")}
      />
      <Handle
        id="bottom"
        type="source"
        position={Position.Bottom}
        className={cn(HANDLE_CLASS, selected && "opacity-100")}
      />
      <Handle
        id="left"
        type="source"
        position={Position.Left}
        className={cn(HANDLE_CLASS, selected && "opacity-100")}
      />

      <div className="flex min-w-0 items-center gap-2.5">
        <span
          className={cn(
            "grid size-8 shrink-0 place-items-center rounded-full border text-caption font-semibold",
            TONES[data.tone % TONES.length],
          )}
        >
          {initial}
        </span>
        <span className="min-w-0 flex-1">
          <span className="block truncate text-[13px] font-semibold text-foreground">
            {label}
          </span>
          <span className="mt-0.5 flex min-w-0 items-center gap-1 text-[11px] text-muted-foreground">
            <UserRound className="size-3 shrink-0" />
            <span className="truncate">
              {relation.player_id == null
                ? "关联人物"
                : `角色 ${relation.player_id}`}
            </span>
          </span>
        </span>
      </div>
      {aliases.length > 0 ? (
        <p className="mt-1.5 truncate border-t border-border/70 pt-1.5 text-[11px] text-muted-foreground">
          又名：{aliases.join("、")}
        </p>
      ) : null}
    </div>
  )
}

export const PersonNode = memo(
  PersonNodeComponent,
  (previous, next) =>
    previous.selected === next.selected &&
    previous.dragging === next.dragging &&
    previous.isConnectable === next.isConnectable &&
    previous.data.relation === next.data.relation &&
    previous.data.tone === next.data.tone &&
    previous.data.dimmed === next.data.dimmed,
)
