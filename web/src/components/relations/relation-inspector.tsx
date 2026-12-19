import { Link2, MousePointer2, Network, Trash2 } from "lucide-react"
import type { ReactNode } from "react"

import { Button } from "@/components/ui/button"
import { Input } from "@/components/ui/input"
import { Label } from "@/components/ui/label"
import { Textarea } from "@/components/ui/textarea"
import type {
  PlayerSpec,
  RelationEdge,
  RelationEdgeCategory,
  RelationEdgeCertainty,
  RelationEdgeDirection,
  RelationEdgeStatus,
  RelationNode,
} from "@/lib/api-types"
import { cn } from "@/lib/utils"

const CATEGORY_OPTIONS: Array<{
  value: RelationEdgeCategory
  label: string
}> = [
  { value: "family", label: "亲属" },
  { value: "romance", label: "情感" },
  { value: "friend", label: "朋友" },
  { value: "work", label: "同事 / 合作" },
  { value: "hostile", label: "敌对" },
  { value: "debt", label: "债务" },
  { value: "suspect", label: "怀疑" },
  { value: "other", label: "其他" },
]

const DIRECTION_OPTIONS: Array<{
  value: RelationEdgeDirection
  label: string
}> = [
  { value: "forward", label: "单向" },
  { value: "both", label: "双向" },
  { value: "none", label: "无方向" },
  { value: "unknown", label: "未知" },
]

const CERTAINTY_OPTIONS: Array<{
  value: RelationEdgeCertainty
  label: string
}> = [
  { value: "confirmed", label: "已确认" },
  { value: "guess", label: "推测" },
  { value: "rumor", label: "传闻" },
]

const STATUS_OPTIONS: Array<{
  value: RelationEdgeStatus
  label: string
}> = [
  { value: "current", label: "当前" },
  { value: "past", label: "过去" },
  { value: "unknown", label: "未知" },
]

export function RelationInspector({
  nodes,
  edges,
  selectedNodeIds,
  selectedEdgeIds,
  players,
  onEditStart,
  onEditEnd,
  onNodePatch,
  onEdgePatch,
  onDeleteSelection,
}: {
  nodes: RelationNode[]
  edges: RelationEdge[]
  selectedNodeIds: string[]
  selectedEdgeIds: string[]
  players: PlayerSpec[]
  onEditStart: () => void
  onEditEnd: () => void
  onNodePatch: (id: string, patch: Partial<RelationNode>) => void
  onEdgePatch: (id: string, patch: Partial<RelationEdge>) => void
  onDeleteSelection: () => void
}) {
  const selectedNode =
    selectedNodeIds.length === 1
      ? nodes.find((node) => node.id === selectedNodeIds[0])
      : undefined
  const selectedEdge =
    selectedEdgeIds.length === 1
      ? edges.find((edge) => edge.id === selectedEdgeIds[0])
      : undefined
  const selectionCount = selectedNodeIds.length + selectedEdgeIds.length

  if (selectedNode) {
    const boundPlayer = players.find(
      (player) => player.pid === selectedNode.player_id,
    )
    return (
      <InspectorFrame
        icon={<Network className="size-4" />}
        title="人物"
        onDelete={onDeleteSelection}
      >
        <InspectorField label="姓名">
          <Input
            value={selectedNode.label}
            onFocus={onEditStart}
            onBlur={onEditEnd}
            onChange={(event) =>
              onNodePatch(selectedNode.id, { label: event.target.value })
            }
            placeholder="例如：陆闻舟"
          />
        </InspectorField>

        <InspectorField label="别名 / 称呼">
          <Input
            value={selectedNode.aliases.join("、")}
            onFocus={onEditStart}
            onBlur={onEditEnd}
            onChange={(event) =>
              onNodePatch(selectedNode.id, {
                aliases: event.target.value
                  .split(/[、,，]/)
                  .map((value) => value.trim())
                  .filter(Boolean),
              })
            }
            placeholder="用逗号分隔"
          />
        </InspectorField>

        <InspectorField label="绑定当前角色">
          <SelectField
            value={selectedNode.player_id == null ? "" : String(selectedNode.player_id)}
            onFocus={onEditStart}
            onBlur={onEditEnd}
            onChange={(value) =>
              onNodePatch(selectedNode.id, {
                player_id: value ? Number(value) : null,
              })
            }
          >
            <option value="">自定义人物</option>
            {players.map((player) => (
              <option key={player.pid} value={player.pid}>
                {player.name}
              </option>
            ))}
          </SelectField>
          <p className="mt-1 text-[11px] text-muted-foreground">
            {boundPlayer
              ? `已关联角色 ${boundPlayer.name}（pid ${boundPlayer.pid}）`
              : "只用于标记，不会公开你的关系板。"}
          </p>
        </InspectorField>

        <InspectorField label="备注">
          <Textarea
            value={selectedNode.note}
            onFocus={onEditStart}
            onBlur={onEditEnd}
            onChange={(event) =>
              onNodePatch(selectedNode.id, { note: event.target.value })
            }
            placeholder="身份、动机、时间线…"
            className="min-h-28"
          />
        </InspectorField>
      </InspectorFrame>
    )
  }

  if (selectedEdge) {
    const source = nodes.find((node) => node.id === selectedEdge.source_id)
    const target = nodes.find((node) => node.id === selectedEdge.target_id)
    return (
      <InspectorFrame
        icon={<Link2 className="size-4" />}
        title="人物关系"
        onDelete={onDeleteSelection}
      >
        <div className="rounded-control border border-border bg-surface-soft px-3 py-2 text-caption text-muted-foreground">
          <span className="font-medium text-foreground">
            {source?.label.trim() || "未命名人物"}
          </span>
          <span className="mx-2">→</span>
          <span className="font-medium text-foreground">
            {target?.label.trim() || "未命名人物"}
          </span>
        </div>

        <InspectorField label="关系名称">
          <Input
            value={selectedEdge.label}
            onFocus={onEditStart}
            onBlur={onEditEnd}
            onChange={(event) =>
              onEdgePatch(selectedEdge.id, { label: event.target.value })
            }
            placeholder="例如：旧日恋人"
          />
        </InspectorField>

        <div className="grid grid-cols-2 gap-3">
          <InspectorField label="类型">
            <SelectField
              value={selectedEdge.category}
              onFocus={onEditStart}
              onBlur={onEditEnd}
              onChange={(value) =>
                onEdgePatch(selectedEdge.id, {
                  category: value as RelationEdgeCategory,
                })
              }
            >
              {CATEGORY_OPTIONS.map((option) => (
                <option key={option.value} value={option.value}>
                  {option.label}
                </option>
              ))}
            </SelectField>
          </InspectorField>

          <InspectorField label="方向">
            <SelectField
              value={selectedEdge.direction}
              onFocus={onEditStart}
              onBlur={onEditEnd}
              onChange={(value) =>
                onEdgePatch(selectedEdge.id, {
                  direction: value as RelationEdgeDirection,
                })
              }
            >
              {DIRECTION_OPTIONS.map((option) => (
                <option key={option.value} value={option.value}>
                  {option.label}
                </option>
              ))}
            </SelectField>
          </InspectorField>
        </div>

        <div className="grid grid-cols-2 gap-3">
          <InspectorField label="可信度">
            <SelectField
              value={selectedEdge.certainty}
              onFocus={onEditStart}
              onBlur={onEditEnd}
              onChange={(value) =>
                onEdgePatch(selectedEdge.id, {
                  certainty: value as RelationEdgeCertainty,
                })
              }
            >
              {CERTAINTY_OPTIONS.map((option) => (
                <option key={option.value} value={option.value}>
                  {option.label}
                </option>
              ))}
            </SelectField>
          </InspectorField>

          <InspectorField label="时间状态">
            <SelectField
              value={selectedEdge.status}
              onFocus={onEditStart}
              onBlur={onEditEnd}
              onChange={(value) =>
                onEdgePatch(selectedEdge.id, {
                  status: value as RelationEdgeStatus,
                })
              }
            >
              {STATUS_OPTIONS.map((option) => (
                <option key={option.value} value={option.value}>
                  {option.label}
                </option>
              ))}
            </SelectField>
          </InspectorField>
        </div>

        <InspectorField label="证据">
          <Textarea
            value={selectedEdge.evidence}
            onFocus={onEditStart}
            onBlur={onEditEnd}
            onChange={(event) =>
              onEdgePatch(selectedEdge.id, { evidence: event.target.value })
            }
            placeholder="写下支持这条关系的线索…"
            className="min-h-24"
          />
        </InspectorField>

        <InspectorField label="备注">
          <Textarea
            value={selectedEdge.note}
            onFocus={onEditStart}
            onBlur={onEditEnd}
            onChange={(event) =>
              onEdgePatch(selectedEdge.id, { note: event.target.value })
            }
            placeholder="补充你的判断…"
            className="min-h-20"
          />
        </InspectorField>
      </InspectorFrame>
    )
  }

  return (
    <div className="flex min-h-72 flex-col items-center justify-center px-6 py-10 text-center">
      <span className="grid size-10 place-items-center rounded-full border border-border bg-surface-soft text-muted-foreground">
        <MousePointer2 className="size-4" />
      </span>
      <p className="mt-3 text-body font-medium text-foreground">
        {selectionCount > 0 ? `已选择 ${selectionCount} 项` : "未选择对象"}
      </p>
      <p className="mt-1 max-w-52 text-caption text-muted-foreground">
        {selectionCount > 0
          ? "可以删除当前选择，或只保留一个对象继续编辑。"
          : "选择一个人物或一条关系后，在这里编辑完整信息。"}
      </p>
      {selectionCount > 0 ? (
        <Button
          variant="danger"
          size="sm"
          className="mt-4"
          onClick={onDeleteSelection}
        >
          <Trash2 className="size-3.5" />
          删除所选
        </Button>
      ) : null}
    </div>
  )
}

function InspectorFrame({
  icon,
  title,
  onDelete,
  children,
}: {
  icon: ReactNode
  title: string
  onDelete: () => void
  children: ReactNode
}) {
  return (
    <div>
      <header className="sticky top-0 z-10 flex items-center justify-between gap-3 border-b border-border bg-card px-4 py-3">
        <span className="flex items-center gap-2 text-body font-medium text-foreground">
          <span className="text-muted-foreground">{icon}</span>
          {title}
        </span>
        <Button
          variant="ghost"
          size="icon-sm"
          aria-label={`删除${title}`}
          title={`删除${title}`}
          onClick={onDelete}
        >
          <Trash2 className="size-3.5 text-danger" />
        </Button>
      </header>
      <div className="space-y-4 p-4">{children}</div>
    </div>
  )
}

function InspectorField({
  label,
  children,
}: {
  label: string
  children: ReactNode
}) {
  return (
    <div className="space-y-1.5">
      <Label>{label}</Label>
      {children}
    </div>
  )
}

function SelectField({
  value,
  onFocus,
  onBlur,
  onChange,
  children,
  className,
}: {
  value: string
  onFocus: () => void
  onBlur: () => void
  onChange: (value: string) => void
  children: ReactNode
  className?: string
}) {
  return (
    <select
      value={value}
      onFocus={onFocus}
      onBlur={onBlur}
      onChange={(event) => onChange(event.target.value)}
      className={cn(
        "h-9 w-full rounded-control border border-input bg-background px-2.5 text-body text-foreground outline-none focus-visible:border-primary focus-visible:ring-2 focus-visible:ring-ring/30",
        className,
      )}
    >
      {children}
    </select>
  )
}
