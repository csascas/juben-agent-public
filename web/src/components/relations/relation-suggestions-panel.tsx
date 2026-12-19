import { Check, ChevronDown, Sparkles, X } from "lucide-react"
import { useMemo, useState } from "react"

import { CATEGORY_COLORS } from "@/components/relations/relation-edge"
import { Badge } from "@/components/ui/badge"
import { Button } from "@/components/ui/button"
import type {
  RelationBoardSuggestion,
  RelationBoardSuggestionAcceptRequest,
  RelationEdgeCategory,
} from "@/lib/api-types"
import { formatRelative } from "@/lib/format"
import { cn } from "@/lib/utils"

const CERTAINTY_LABELS: Record<string, string> = {
  confirmed: "已确认",
  guess: "推测",
  rumor: "传闻",
}

function SuggestionCard({
  item,
  busy,
  disabled,
  onAccept,
  onDismiss,
}: {
  item: RelationBoardSuggestion
  busy: boolean
  disabled: boolean
  onAccept: (id: string, payload?: RelationBoardSuggestionAcceptRequest) => void
  onDismiss: (id: string) => void
}) {
  const nodes = item.nodes ?? []
  const edges = item.edges ?? []

  // 默认全选；玩家可勾选/取消具体人物或关系边，避免冗余条目弄乱画布
  const [selectedNodes, setSelectedNodes] = useState<Set<number>>(
    () => new Set(nodes.map((_, idx) => idx)),
  )
  const [selectedEdges, setSelectedEdges] = useState<Set<number>>(
    () => new Set(edges.map((_, idx) => idx)),
  )

  const hasConfirmedEdges = useMemo(
    () => edges.some((e) => e.certainty === "confirmed"),
    [edges],
  )

  const toggleNode = (idx: number) => {
    setSelectedNodes((prev) => {
      const next = new Set(prev)
      if (next.has(idx)) next.delete(idx)
      else next.add(idx)
      return next
    })
  }

  const toggleEdge = (idx: number) => {
    setSelectedEdges((prev) => {
      const next = new Set(prev)
      if (next.has(idx)) next.delete(idx)
      else next.add(idx)
      return next
    })
  }

  const selectAll = () => {
    setSelectedNodes(new Set(nodes.map((_, i) => i)))
    setSelectedEdges(new Set(edges.map((_, i) => i)))
  }

  const selectConfirmedOnly = () => {
    setSelectedEdges(
      new Set(
        edges
          .map((e, i) => (e.certainty === "confirmed" ? i : -1))
          .filter((i) => i >= 0),
      ),
    )
  }

  const totalSelected = selectedNodes.size + selectedEdges.size
  const isAllSelected =
    selectedNodes.size === nodes.length && selectedEdges.size === edges.length

  const handleAccept = () => {
    if (totalSelected === 0) return
    if (isAllSelected) {
      onAccept(item.id)
      return
    }
    onAccept(item.id, {
      node_indices: [...selectedNodes].sort((a, b) => a - b),
      edge_indices: [...selectedEdges].sort((a, b) => a - b),
    })
  }

  return (
    <article className="rounded-card border border-primary/25 bg-surface-soft/70 p-3.5">
      <div className="flex items-start justify-between gap-2">
        <div className="min-w-0">
          <span
            className={cn(
              "mb-1 inline-flex items-center rounded-full border px-1.5 py-0.2 text-[10px] font-medium",
              item.source === "ai_summary"
                ? "border-accent/40 bg-accent/10 text-accent"
                : "border-primary/35 bg-primary/10 text-primary",
            )}
          >
            {item.source === "ai_summary" ? "AI 个人整理" : "主持人建议"}
          </span>
          <h3 className="text-body font-medium text-foreground">
            {item.summary || "人物关系增补草案"}
          </h3>
        </div>
        {item.created_at ? (
          <span className="shrink-0 text-[11px] text-muted-foreground">
            {formatRelative(item.created_at)}
          </span>
        ) : null}
      </div>

      {nodes.length > 0 || edges.length > 0 ? (
        <div className="mt-2 flex items-center gap-2 text-[11px] text-muted-foreground">
          <span>点击可勾选/取消要合并的条目</span>
          <span className="ml-auto flex items-center gap-2">
            {!isAllSelected ? (
              <button
                type="button"
                onClick={selectAll}
                className="cursor-pointer text-primary hover:underline"
              >
                全选
              </button>
            ) : null}
            {hasConfirmedEdges && edges.length > 1 ? (
              <button
                type="button"
                onClick={selectConfirmedOnly}
                className="cursor-pointer text-muted-foreground hover:text-foreground hover:underline"
              >
                仅已确认关系
              </button>
            ) : null}
          </span>
        </div>
      ) : null}

      {nodes.length > 0 ? (
        <div className="mt-2.5">
          <p className="mb-1 text-[11px] font-medium text-muted-foreground">
            涉及人物（{selectedNodes.size}/{nodes.length}）
          </p>
          <div className="flex flex-wrap gap-1.5">
            {nodes.map((node, idx) => {
              const checked = selectedNodes.has(idx)
              return (
                <button
                  key={`${node.label}-${idx}`}
                  type="button"
                  onClick={() => toggleNode(idx)}
                  title={node.note || "点击勾选或取消"}
                  className={cn(
                    "inline-flex max-w-full cursor-pointer items-center gap-1 rounded-full border px-2 py-0.5 text-[11px] transition-colors",
                    checked
                      ? "border-primary/45 bg-card text-foreground"
                      : "border-border/60 bg-surface-soft/40 text-muted-foreground/55 line-through",
                  )}
                >
                  <span className="truncate font-medium">{node.label}</span>
                  {node.aliases && node.aliases.length > 0 ? (
                    <span className="truncate text-muted-foreground">
                      ({node.aliases[0]})
                    </span>
                  ) : null}
                </button>
              )
            })}
          </div>
        </div>
      ) : null}

      {edges.length > 0 ? (
        <div className="mt-2.5">
          <p className="mb-1 text-[11px] font-medium text-muted-foreground">
            新增关系（{selectedEdges.size}/{edges.length}）
          </p>
          <ul className="space-y-1.5">
            {edges.map((edge, idx) => {
              const checked = selectedEdges.has(idx)
              const color =
                CATEGORY_COLORS[
                  (edge.category as RelationEdgeCategory) ?? "other"
                ] ?? CATEGORY_COLORS.other
              const arrow =
                edge.direction === "both"
                  ? "↔"
                  : edge.direction === "none"
                    ? "—"
                    : "→"
              const certainty =
                edge.certainty && CERTAINTY_LABELS[edge.certainty]
                  ? CERTAINTY_LABELS[edge.certainty]
                  : null
              return (
                <li key={`${edge.source_label}-${edge.target_label}-${idx}`}>
                  <button
                    type="button"
                    onClick={() => toggleEdge(idx)}
                    className={cn(
                      "w-full cursor-pointer rounded-control border px-2.5 py-1.5 text-left text-[12px] transition-colors",
                      checked
                        ? "border-border/80 bg-card/90 text-foreground"
                        : "border-border/40 bg-surface-soft/30 text-muted-foreground/55 opacity-60",
                    )}
                  >
                    <div className="flex flex-wrap items-center gap-1">
                      <span
                        className="size-1.5 shrink-0 rounded-full"
                        style={{ backgroundColor: color }}
                      />
                      <span className="font-medium">{edge.source_label}</span>
                      <span className="text-muted-foreground">{arrow}</span>
                      <span className="font-medium">{edge.target_label}</span>
                      <span className="rounded bg-surface-soft px-1.5 py-0.5 text-[11px]">
                        {edge.label}
                      </span>
                      {certainty ? (
                        <span className="ml-auto text-[10px] text-muted-foreground">
                          {certainty}
                        </span>
                      ) : null}
                    </div>
                    {edge.evidence ? (
                      <p className="mt-1 line-clamp-2 text-[11px] text-muted-foreground">
                        依据：{edge.evidence}
                      </p>
                    ) : null}
                  </button>
                </li>
              )
            })}
          </ul>
        </div>
      ) : null}

      <div className="mt-3 flex items-center justify-end gap-2 border-t border-border/60 pt-2.5">
        <Button
          variant="ghost"
          size="sm"
          disabled={disabled}
          onClick={() => onDismiss(item.id)}
        >
          <X className="size-3.5" />
          忽略
        </Button>
        <Button
          variant="primary"
          size="sm"
          loading={busy}
          disabled={(disabled && !busy) || totalSelected === 0}
          onClick={handleAccept}
        >
          <Check className="size-3.5" />
          {isAllSelected ? "采纳合并" : `采纳所选 (${totalSelected})`}
        </Button>
      </div>
    </article>
  )
}

export function RelationSuggestionsPanel({
  suggestions,
  busyId,
  onAccept,
  onDismiss,
}: {
  suggestions: RelationBoardSuggestion[]
  busyId: string | null
  onAccept: (id: string, payload?: RelationBoardSuggestionAcceptRequest) => void
  onDismiss: (id: string) => void
}) {
  const [showResolved, setShowResolved] = useState(false)

  const pending = [...suggestions]
    .filter((item) => item.status === "pending")
    .sort((a, b) => (b.created_at || 0) - (a.created_at || 0))
  const resolved = [...suggestions]
    .filter((item) => item.status !== "pending")
    .sort((a, b) => (b.created_at || 0) - (a.created_at || 0))

  return (
    <div className="flex h-full flex-col">
      <header className="sticky top-0 z-10 flex items-center justify-between gap-2 border-b border-border bg-card px-4 py-3">
        <span className="flex items-center gap-2 text-body font-medium text-foreground">
          <Sparkles className="size-4 text-primary" />
          主持人关系草案
        </span>
        {pending.length > 0 ? (
          <Badge variant="primary">待审核 {pending.length}</Badge>
        ) : (
          <span className="text-caption text-muted-foreground">已全部处理</span>
        )}
      </header>

      <div className="min-h-0 flex-1 space-y-3 overflow-y-auto p-3.5">
        {pending.length === 0 ? (
          <div className="rounded-card border border-dashed border-border px-4 py-6 text-center">
            <p className="text-caption text-muted-foreground">
              暂无待审核的关系板草案。
            </p>
            <p className="mt-1 text-[11px] text-muted-foreground/80">
              当主持人在对话中调用关系板工具整理人物关系时，草案会出现在这里供你勾选采纳。
            </p>
          </div>
        ) : (
          pending.map((item) => (
            <SuggestionCard
              key={item.id}
              item={item}
              busy={busyId === item.id}
              disabled={busyId !== null}
              onAccept={onAccept}
              onDismiss={onDismiss}
            />
          ))
        )}

        {resolved.length > 0 ? (
          <div className="pt-1">
            <button
              type="button"
              onClick={() => setShowResolved((prev) => !prev)}
              className="flex w-full cursor-pointer items-center gap-1.5 rounded-control px-1.5 py-1 text-[11px] text-muted-foreground transition-colors hover:text-foreground"
            >
              <ChevronDown
                className={cn(
                  "size-3.5 transition-transform duration-150",
                  !showResolved && "-rotate-90",
                )}
              />
              已处理记录（{resolved.length}）
            </button>
            {showResolved ? (
              <ul className="mt-1.5 space-y-1.5">
                {resolved.map((item) => (
                  <li
                    key={item.id}
                    className="flex items-center justify-between gap-2 rounded-control border border-border/60 bg-surface-soft/40 px-2.5 py-2 text-caption"
                  >
                    <span className="min-w-0 flex-1 truncate text-muted-foreground">
                      {item.summary || "人物关系草案"}
                    </span>
                    <Badge
                      variant={item.status === "accepted" ? "success" : "outline"}
                    >
                      {item.status === "accepted" ? "已采纳" : "已忽略"}
                    </Badge>
                  </li>
                ))}
              </ul>
            ) : null}
          </div>
        ) : null}
      </div>
    </div>
  )
}
