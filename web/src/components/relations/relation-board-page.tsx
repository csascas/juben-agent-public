import "@xyflow/react/dist/style.css"

import {
  Background,
  BackgroundVariant,
  ConnectionMode,
  MarkerType,
  ReactFlow,
  applyEdgeChanges,
  applyNodeChanges,
  useEdgesState,
  useNodesState,
  useReactFlow,
  type Connection,
  type EdgeChange,
  type NodeChange,
} from "@xyflow/react"
import {
  AlertTriangle,
  Check,
  CloudOff,
  LayoutGrid,
  Loader2,
  Maximize2,
  Network,
  Plus,
  Redo2,
  Sparkles,
  Trash2,
  Undo2,
  ZoomIn,
  ZoomOut,
} from "lucide-react"
import {
  useCallback,
  useEffect,
  useMemo,
  useRef,
  useState,
  type ReactNode,
} from "react"
import { Link } from "react-router-dom"
import { toast } from "sonner"

import { PersonNode, type PersonFlowNode } from "@/components/relations/person-node"
import {
  CATEGORY_COLORS,
  RelationEdgeComponent,
  type RelationFlowEdge,
} from "@/components/relations/relation-edge"
import { RelationInspector } from "@/components/relations/relation-inspector"
import {
  computeIncrementalLayout,
  computeSmartLayout,
} from "@/components/relations/relation-layout"
import { RelationSuggestionsPanel } from "@/components/relations/relation-suggestions-panel"
import { Button } from "@/components/ui/button"
import {
  Dialog,
  DialogContent,
  DialogDescription,
  DialogFooter,
  DialogHeader,
  DialogTitle,
} from "@/components/ui/dialog"
import { Tooltip, TooltipContent, TooltipTrigger } from "@/components/ui/tooltip"
import type {
  PlayerSpec,
  RelationBoardAiSummaryRequest,
  RelationBoardAiSummaryResponse,
  RelationBoardData,
  RelationBoardSuggestion,
  RelationBoardSuggestionAcceptRequest,
  RelationBoardUpdateRequest,
  RelationEdge,
  RelationNode,
  SummaryScope,
} from "@/lib/api-types"
import { ApiError } from "@/lib/api"
import { describeError } from "@/lib/queries"
import { cn } from "@/lib/utils"

const HISTORY_LIMIT = 60
const AUTOSAVE_DELAY = 750
const MAX_NODES = 50
const MAX_EDGES = 100

interface BoardSnapshot {
  nodes: RelationNode[]
  edges: RelationEdge[]
}

type SaveStatus = "saved" | "saving" | "error" | "conflict"

const NODE_TYPES = { person: PersonNode }
const EDGE_TYPES = { relation: RelationEdgeComponent }

export interface RelationBoardPageProps {
  initialBoard: RelationBoardData
  players: PlayerSpec[]
  title: string
  breadcrumb: {
    to: string
    label: string
  }
  currentAct?: number
  aiDisabledReason?: string
  suggestions?: RelationBoardSuggestion[]
  onAcceptSuggestion?: (
    suggestionId: string,
    payload?: RelationBoardSuggestionAcceptRequest,
  ) => Promise<RelationBoardData>
  onDismissSuggestion?: (suggestionId: string) => Promise<void>
  onAiSummarize?: (
    payload: RelationBoardAiSummaryRequest,
  ) => Promise<RelationBoardAiSummaryResponse>
  onReload: () => Promise<RelationBoardData | null>
  onSave: (payload: RelationBoardUpdateRequest) => Promise<RelationBoardData>
}

const RELATION_SUMMARY_PRESETS = [
  {
    label: "仅已确认事实",
    prompt: "只提取有明确物证或公开文本实证支持的关系（certainty=confirmed），跳过无实证的猜测。",
  },
  {
    label: "聚焦嫌疑与动机",
    prompt: "重点梳理与死者相关的仇恨、债务、利益冲突与可疑关联（严格不泄露真凶与未公开真相）。",
  },
  {
    label: "补全人物与别名",
    prompt: "重点核对目前已出场的所有人物及其化名/身份别名，补齐遗漏节点。",
  },
] as const

function cloneSnapshot(snapshot: BoardSnapshot): BoardSnapshot {
  return {
    nodes: snapshot.nodes.map((node) => ({
      ...node,
      aliases: [...node.aliases],
      position: { ...node.position },
    })),
    edges: snapshot.edges.map((edge) => ({ ...edge })),
  }
}

function snapshotFromBoard(board: RelationBoardData): BoardSnapshot {
  return cloneSnapshot({ nodes: board.nodes, edges: board.edges })
}

function snapshotsEqual(left: BoardSnapshot, right: BoardSnapshot): boolean {
  return JSON.stringify(left) === JSON.stringify(right)
}

function toneFor(value: string): number {
  let hash = 0
  for (const character of value) {
    hash = (hash * 31 + character.codePointAt(0)!) >>> 0
  }
  return hash
}

function createId(prefix: "node" | "edge"): string {
  const uuid = globalThis.crypto?.randomUUID?.()
  const fallback = `${Date.now().toString(36)}-${Math.random()
    .toString(36)
    .slice(2)}${Math.random().toString(36).slice(2)}`
  return `${prefix}-${uuid ?? fallback}`
}

function flowNodeFromRelation(node: RelationNode): PersonFlowNode {
  return {
    id: node.id,
    type: "person",
    position: { ...node.position },
    data: {
      relation: {
        ...node,
        aliases: [...node.aliases],
        position: { ...node.position },
      },
      tone: toneFor(node.id),
    },
  }
}

function nodesFromSnapshot(snapshot: BoardSnapshot): PersonFlowNode[] {
  return snapshot.nodes.map(flowNodeFromRelation)
}

function flowEdgeFromRelation(edge: RelationEdge): RelationFlowEdge {
  return {
    id: edge.id,
    source: edge.source_id,
    target: edge.target_id,
    type: "relation",
    data: { relation: { ...edge } },
  }
}

function edgesFromSnapshot(snapshot: BoardSnapshot): RelationFlowEdge[] {
  return snapshot.edges.map(flowEdgeFromRelation)
}

function snapshotFromFlow(
  nodes: PersonFlowNode[],
  edges: RelationFlowEdge[],
): BoardSnapshot {
  return {
    nodes: nodes.map((node) => ({
      ...node.data.relation,
      position: { ...node.position },
    })),
    edges: edges.map((edge) => ({ ...edge.data!.relation })),
  }
}

function validateSnapshot(snapshot: BoardSnapshot): string | null {
  if (snapshot.nodes.length > MAX_NODES) {
    return `人物最多 ${MAX_NODES} 个，请先删除一些人物。`
  }
  if (snapshot.edges.length > MAX_EDGES) {
    return `关系最多 ${MAX_EDGES} 条，请先删除一些关系。`
  }
  return null
}

export function RelationBoardPage({
  initialBoard,
  players,
  title,
  breadcrumb,
  currentAct = -1,
  aiDisabledReason,
  suggestions = [],
  onAcceptSuggestion,
  onDismissSuggestion,
  onAiSummarize,
  onReload,
  onSave,
}: RelationBoardPageProps) {
  const canvasRef = useRef<HTMLDivElement>(null)
  const { fitView, screenToFlowPosition, zoomIn, zoomOut } =
    useReactFlow<PersonFlowNode, RelationFlowEdge>()

  const initialSnapshotRef = useRef<BoardSnapshot | null>(null)
  if (initialSnapshotRef.current === null) {
    initialSnapshotRef.current = snapshotFromBoard(initialBoard)
  }

  const [nodes, setNodes] = useNodesState<PersonFlowNode>(
    nodesFromSnapshot(initialSnapshotRef.current),
  )
  const [edges, setEdges] = useEdgesState<RelationFlowEdge>(
    edgesFromSnapshot(initialSnapshotRef.current),
  )
  const [business, setBusiness] = useState<BoardSnapshot>(
    initialSnapshotRef.current,
  )
  const [history, setHistory] = useState<{
    past: BoardSnapshot[]
    future: BoardSnapshot[]
  }>({ past: [], future: [] })
  const [saveStatus, setSaveStatus] = useState<SaveStatus>("saved")
  const [saveTick, setSaveTick] = useState(0)
  const [revision, setRevision] = useState(initialBoard.revision)
  const [reloading, setReloading] = useState(false)
  const [busySuggestionId, setBusySuggestionId] = useState<string | null>(null)
  const [showSuggestionsPanel, setShowSuggestionsPanel] = useState(false)
  const [aiDialogOpen, setAiDialogOpen] = useState(false)
  const [aiScope, setAiScope] = useState<SummaryScope>("full")
  const [aiActs, setAiActs] = useState<number[]>([])
  const [aiIncremental, setAiIncremental] = useState(true)
  const [aiPrompt, setAiPrompt] = useState("")
  const [aiRunning, setAiRunning] = useState(false)

  const unlockedActs = useMemo(
    () =>
      currentAct >= 0
        ? Array.from({ length: currentAct + 1 }, (_, index) => index)
        : [],
    [currentAct],
  )

  const nodesRef = useRef(nodes)
  const edgesRef = useRef(edges)
  const businessRef = useRef(business)
  const historyRef = useRef(history)
  const revisionRef = useRef(initialBoard.revision)
  const localVersionRef = useRef(0)
  const editBaselineRef = useRef<BoardSnapshot | null>(null)
  const dragBaselineRef = useRef<BoardSnapshot | null>(null)
  const interactionRef = useRef(false)
  const inFlightRef = useRef(false)
  const queuedSaveRef = useRef(false)
  const conflictRef = useRef(false)
  const mountedRef = useRef(true)
  const saveCurrentRef = useRef<() => Promise<void>>(async () => {})
  const lastGoodRef = useRef<BoardSnapshot>(
    cloneSnapshot(initialSnapshotRef.current),
  )

  useEffect(() => {
    mountedRef.current = true
    return () => {
      mountedRef.current = false
    }
  }, [])

  const setCanvasNodes = useCallback(
    (
      next:
        | PersonFlowNode[]
        | ((current: PersonFlowNode[]) => PersonFlowNode[]),
    ) => {
      setNodes((current) => {
        const resolved = typeof next === "function" ? next(current) : next
        nodesRef.current = resolved
        return resolved
      })
    },
    [setNodes],
  )

  const setCanvasEdges = useCallback(
    (
      next:
        | RelationFlowEdge[]
        | ((current: RelationFlowEdge[]) => RelationFlowEdge[]),
    ) => {
      setEdges((current) => {
        const resolved = typeof next === "function" ? next(current) : next
        edgesRef.current = resolved
        return resolved
      })
    },
    [setEdges],
  )

  const replaceBusiness = useCallback((snapshot: BoardSnapshot) => {
    businessRef.current = snapshot
    setBusiness(snapshot)
  }, [])

  const replaceCanvas = useCallback(
    (snapshot: BoardSnapshot) => {
      setCanvasNodes(nodesFromSnapshot(snapshot))
      setCanvasEdges(edgesFromSnapshot(snapshot))
    },
    [setCanvasEdges, setCanvasNodes],
  )

  const replaceBoard = useCallback(
    (snapshot: BoardSnapshot) => {
      replaceCanvas(snapshot)
      replaceBusiness(snapshot)
    },
    [replaceBusiness, replaceCanvas],
  )

  const updateHistory = useCallback(
    (
      next:
        | { past: BoardSnapshot[]; future: BoardSnapshot[] }
        | ((
            current: { past: BoardSnapshot[]; future: BoardSnapshot[] },
          ) => { past: BoardSnapshot[]; future: BoardSnapshot[] }),
    ) => {
      const resolved =
        typeof next === "function" ? next(historyRef.current) : next
      historyRef.current = resolved
      setHistory(resolved)
    },
    [],
  )

  const pushHistory = useCallback(
    (snapshot: BoardSnapshot) => {
      updateHistory((current) => ({
        past: [
          ...current.past.slice(-(HISTORY_LIMIT - 1)),
          cloneSnapshot(snapshot),
        ],
        future: [],
      }))
    },
    [updateHistory],
  )

  const markChanged = useCallback(() => {
    localVersionRef.current += 1
    setSaveStatus((current) => (current === "conflict" ? current : "saving"))
    setSaveTick((value) => value + 1)
  }, [])

  const beginEdit = useCallback(() => {
    if (!editBaselineRef.current) {
      editBaselineRef.current = cloneSnapshot(businessRef.current)
    }
  }, [])

  const finishEdit = useCallback(() => {
    const baseline = editBaselineRef.current
    editBaselineRef.current = null
    if (baseline && !snapshotsEqual(baseline, businessRef.current)) {
      pushHistory(baseline)
    }
  }, [pushHistory])

  const saveCurrent = useCallback(async () => {
    if (conflictRef.current) return
    if (interactionRef.current) {
      queuedSaveRef.current = true
      return
    }
    if (inFlightRef.current) {
      queuedSaveRef.current = true
      return
    }

    const snapshot = cloneSnapshot(businessRef.current)
    const limitError = validateSnapshot(snapshot)
    if (limitError) {
      setSaveStatus("error")
      toast.error(limitError)
      return
    }

    const version = localVersionRef.current
    inFlightRef.current = true
    queuedSaveRef.current = false
    setSaveStatus("saving")

    try {
      const board = await onSave({
        expected_revision: revisionRef.current,
        nodes: snapshot.nodes,
        edges: snapshot.edges,
      })
      if (!mountedRef.current) return

      revisionRef.current = board.revision
      setRevision(board.revision)
      lastGoodRef.current = cloneSnapshot(snapshot)

      if (version !== localVersionRef.current && !conflictRef.current) {
        queuedSaveRef.current = true
      } else if (!conflictRef.current) {
        setSaveStatus("saved")
      }
    } catch (error) {
      if (
        error instanceof ApiError &&
        error.code === "relation_board_revision_conflict"
      ) {
        conflictRef.current = true
        queuedSaveRef.current = false
        setSaveStatus("conflict")
        toast.warning("关系板有冲突", {
          description:
            "服务器上的版本已变化，本地内容仍保留。请重新载入后再继续编辑。",
        })
      } else {
        const copy = describeError(error)
        setSaveStatus("error")
        toast.error(copy.title, { description: copy.description })
      }
    } finally {
      inFlightRef.current = false
      if (queuedSaveRef.current && !conflictRef.current) {
        queuedSaveRef.current = false
        setSaveTick((value) => value + 1)
      }
    }
  }, [onSave])

  saveCurrentRef.current = saveCurrent

  useEffect(() => {
    if (saveTick === 0 || conflictRef.current) return
    const timer = window.setTimeout(() => {
      void saveCurrentRef.current()
    }, AUTOSAVE_DELAY)
    return () => window.clearTimeout(timer)
  }, [saveTick])

  const undo = useCallback(() => {
    finishEdit()
    const currentHistory = historyRef.current
    if (currentHistory.past.length === 0) return
    const previous = currentHistory.past[currentHistory.past.length - 1]
    updateHistory((current) => ({
      past: current.past.slice(0, -1),
      future: [cloneSnapshot(businessRef.current), ...current.future].slice(
        0,
        HISTORY_LIMIT,
      ),
    }))
    replaceBoard(cloneSnapshot(previous))
    markChanged()
  }, [finishEdit, markChanged, replaceBoard, updateHistory])

  const redo = useCallback(() => {
    finishEdit()
    const currentHistory = historyRef.current
    if (currentHistory.future.length === 0) return
    const next = currentHistory.future[0]
    updateHistory((current) => ({
      past: [
        ...current.past.slice(-(HISTORY_LIMIT - 1)),
        cloneSnapshot(businessRef.current),
      ],
      future: current.future.slice(1),
    }))
    replaceBoard(cloneSnapshot(next))
    markChanged()
  }, [finishEdit, markChanged, replaceBoard, updateHistory])

  const deleteSelection = useCallback(() => {
    finishEdit()
    const selectedNodeIds = new Set(
      nodesRef.current.filter((node) => node.selected).map((node) => node.id),
    )
    const selectedEdgeIds = new Set(
      edgesRef.current.filter((edge) => edge.selected).map((edge) => edge.id),
    )
    if (selectedNodeIds.size === 0 && selectedEdgeIds.size === 0) return

    const current = businessRef.current
    const next: BoardSnapshot = {
      nodes: current.nodes.filter((node) => !selectedNodeIds.has(node.id)),
      edges: current.edges.filter(
        (edge) =>
          !selectedEdgeIds.has(edge.id) &&
          !selectedNodeIds.has(edge.source_id) &&
          !selectedNodeIds.has(edge.target_id),
      ),
    }
    pushHistory(current)
    replaceBusiness(next)
    setCanvasNodes((currentNodes) =>
      currentNodes.filter((node) => !selectedNodeIds.has(node.id)),
    )
    setCanvasEdges((currentEdges) =>
      currentEdges.filter(
        (edge) =>
          !selectedEdgeIds.has(edge.id) &&
          !selectedNodeIds.has(edge.source) &&
          !selectedNodeIds.has(edge.target),
      ),
    )
    markChanged()
  }, [
    finishEdit,
    markChanged,
    pushHistory,
    replaceBusiness,
    setCanvasEdges,
    setCanvasNodes,
  ])

  useEffect(() => {
    const onKeyDown = (event: KeyboardEvent) => {
      const target = event.target
      const editing =
        target instanceof HTMLElement &&
        (target.isContentEditable ||
          target.tagName === "INPUT" ||
          target.tagName === "TEXTAREA" ||
          target.tagName === "SELECT")

      if ((event.ctrlKey || event.metaKey) && event.key.toLowerCase() === "z") {
        if (editing) return
        event.preventDefault()
        if (event.shiftKey) redo()
        else undo()
        return
      }

      if ((event.ctrlKey || event.metaKey) && event.key.toLowerCase() === "y") {
        if (editing) return
        event.preventDefault()
        redo()
        return
      }

      if (
        !editing &&
        (event.key === "Delete" || event.key === "Backspace")
      ) {
        event.preventDefault()
        deleteSelection()
      }
    }

    window.addEventListener("keydown", onKeyDown)
    return () => window.removeEventListener("keydown", onKeyDown)
  }, [deleteSelection, redo, undo])

  const addNode = useCallback(() => {
    finishEdit()
    if (nodesRef.current.length >= MAX_NODES) {
      toast.error(`人物最多 ${MAX_NODES} 个，请先删除一些人物。`)
      return
    }

    const rect = canvasRef.current?.getBoundingClientRect()
    const center = screenToFlowPosition({
      x: rect ? rect.left + rect.width / 2 : window.innerWidth / 2,
      y: rect ? rect.top + rect.height / 2 : window.innerHeight / 2,
    })
    const offset = (businessRef.current.nodes.length % 6) * 24
    const node: RelationNode = {
      id: createId("node"),
      player_id: null,
      label: "新人物",
      aliases: [],
      note: "",
      position: {
        x: Math.round(center.x - 104 + offset),
        y: Math.round(center.y - 36 + offset),
      },
    }
    const current = businessRef.current
    const next: BoardSnapshot = {
      nodes: [...current.nodes, node],
      edges: current.edges,
    }
    pushHistory(current)
    replaceBusiness(next)
    setCanvasNodes((currentNodes) => [
      ...currentNodes.map((currentNode) => ({
        ...currentNode,
        selected: false,
      })),
      { ...flowNodeFromRelation(node), selected: true },
    ])
    setCanvasEdges((currentEdges) =>
      currentEdges.map((edge) => ({ ...edge, selected: false })),
    )
    markChanged()
  }, [
    finishEdit,
    markChanged,
    pushHistory,
    replaceBusiness,
    screenToFlowPosition,
    setCanvasEdges,
    setCanvasNodes,
  ])

  const connectNodes = useCallback(
    (connection: Connection) => {
      if (
        !connection.source ||
        !connection.target ||
        connection.source === connection.target
      ) {
        return
      }
      finishEdit()
      if (edgesRef.current.length >= MAX_EDGES) {
        toast.error(`关系最多 ${MAX_EDGES} 条，请先删除一些关系。`)
        return
      }

      const edge: RelationEdge = {
        id: createId("edge"),
        source_id: connection.source,
        target_id: connection.target,
        label: "新关系",
        category: "other",
        direction: "unknown",
        certainty: "guess",
        status: "unknown",
        evidence: "",
        note: "",
      }
      const current = businessRef.current
      const next: BoardSnapshot = {
        nodes: current.nodes,
        edges: [...current.edges, edge],
      }
      pushHistory(current)
      replaceBusiness(next)
      setCanvasNodes((currentNodes) =>
        currentNodes.map((node) => ({ ...node, selected: false })),
      )
      setCanvasEdges((currentEdges) => [
        ...currentEdges.map((currentEdge) => ({
          ...currentEdge,
          selected: false,
        })),
        { ...flowEdgeFromRelation(edge), selected: true },
      ])
      markChanged()
    },
    [
      finishEdit,
      markChanged,
      pushHistory,
      replaceBusiness,
      setCanvasEdges,
      setCanvasNodes,
    ],
  )

  const patchNode = useCallback(
    (id: string, patch: Partial<RelationNode>) => {
      beginEdit()
      setCanvasNodes((current) =>
        current.map((node) =>
          node.id === id
            ? {
                ...node,
                data: {
                  ...node.data,
                  relation: { ...node.data.relation, ...patch },
                },
              }
            : node,
        ),
      )
      replaceBusiness({
        nodes: businessRef.current.nodes.map((node) =>
          node.id === id ? { ...node, ...patch } : node,
        ),
        edges: businessRef.current.edges,
      })
      markChanged()
    },
    [beginEdit, markChanged, replaceBusiness, setCanvasNodes],
  )

  const patchEdge = useCallback(
    (id: string, patch: Partial<RelationEdge>) => {
      beginEdit()
      setCanvasEdges((current) =>
        current.map((edge) =>
          edge.id === id
            ? {
                ...edge,
                data: { relation: { ...edge.data!.relation, ...patch } },
              }
            : edge,
        ),
      )
      replaceBusiness({
        nodes: businessRef.current.nodes,
        edges: businessRef.current.edges.map((edge) =>
          edge.id === id ? { ...edge, ...patch } : edge,
        ),
      })
      markChanged()
    },
    [beginEdit, markChanged, replaceBusiness, setCanvasEdges],
  )

  const handleNodesChange = useCallback(
    (changes: NodeChange<PersonFlowNode>[]) => {
      setCanvasNodes((current) => applyNodeChanges(changes, current))
    },
    [setCanvasNodes],
  )

  const handleEdgesChange = useCallback(
    (changes: EdgeChange<RelationFlowEdge>[]) => {
      setCanvasEdges((current) => applyEdgeChanges(changes, current))
    },
    [setCanvasEdges],
  )

  const startDrag = useCallback(() => {
    interactionRef.current = true
    if (!dragBaselineRef.current) {
      dragBaselineRef.current = cloneSnapshot(businessRef.current)
    }
  }, [])

  const finishDrag = useCallback(() => {
    interactionRef.current = false
    const baseline = dragBaselineRef.current
    dragBaselineRef.current = null
    if (!baseline) return

    const next = snapshotFromFlow(nodesRef.current, edgesRef.current)
    if (snapshotsEqual(baseline, next)) return
    pushHistory(baseline)
    replaceBusiness(next)
    markChanged()
  }, [markChanged, pushHistory, replaceBusiness])

  const reload = useCallback(async () => {
    setReloading(true)
    try {
      const board = await onReload()
      if (!board) {
        toast.error("重新载入失败", {
          description: "没有拿到最新版本，请稍后重试。",
        })
        return
      }
      const snapshot = snapshotFromBoard(board)
      if (
        snapshot.nodes.length === 0 &&
        businessRef.current.nodes.length > 0 &&
        !window.confirm("服务端返回了空关系板，仍要用它替换当前内容吗？")
      ) {
        toast.info("已保留当前关系板")
        return
      }

      replaceBoard(snapshot)
      lastGoodRef.current = cloneSnapshot(snapshot)
      revisionRef.current = board.revision
      setRevision(board.revision)
      localVersionRef.current = 0
      queuedSaveRef.current = false
      conflictRef.current = false
      editBaselineRef.current = null
      dragBaselineRef.current = null
      interactionRef.current = false
      updateHistory({ past: [], future: [] })
      setSaveTick(0)
      setSaveStatus("saved")
      toast.success("已重新载入最新关系板")
      requestAnimationFrame(() => {
        void fitView({ padding: 0.24, duration: 260 })
      })
    } finally {
      setReloading(false)
    }
  }, [fitView, onReload, replaceBoard, updateHistory])

  const pendingSuggestions = useMemo(
    () => suggestions.filter((item) => item.status === "pending"),
    [suggestions],
  )

  const clearCanvasSelection = useCallback(() => {
    setCanvasNodes((current) =>
      current.some((n) => n.selected)
        ? current.map((n) => (n.selected ? { ...n, selected: false } : n))
        : current,
    )
    setCanvasEdges((current) =>
      current.some((e) => e.selected)
        ? current.map((e) => (e.selected ? { ...e, selected: false } : e))
        : current,
    )
  }, [setCanvasEdges, setCanvasNodes])

  const openSuggestions = useCallback(() => {
    finishEdit()
    clearCanvasSelection()
    setShowSuggestionsPanel(true)
  }, [clearCanvasSelection, finishEdit])

  const autoLayout = useCallback(() => {
    finishEdit()
    const current = businessRef.current
    if (current.nodes.length <= 1) return
    const next = computeSmartLayout(current)
    if (snapshotsEqual(current, next)) return
    pushHistory(current)
    replaceBoard(next)
    markChanged()
    requestAnimationFrame(() => {
      void fitView({ padding: 0.24, duration: 260 })
    })
  }, [finishEdit, fitView, markChanged, pushHistory, replaceBoard])

  const handleAcceptSuggestion = useCallback(
    async (
      suggestionId: string,
      payload?: RelationBoardSuggestionAcceptRequest,
    ) => {
      if (!onAcceptSuggestion || busySuggestionId) return
      finishEdit()
      setBusySuggestionId(suggestionId)
      try {
        // 先把尚未落库的本地改动刷到后端，避免覆盖玩家刚刚做的拖拽/修改
        if (
          !snapshotsEqual(businessRef.current, lastGoodRef.current) &&
          !conflictRef.current
        ) {
          await saveCurrentRef.current()
          if (conflictRef.current) return
        }
        const before = cloneSnapshot(businessRef.current)
        const pinnedIds = new Set(before.nodes.map((node) => node.id))
        const board = await onAcceptSuggestion(suggestionId, payload)
        if (!mountedRef.current) return
        const rawMerged = snapshotFromBoard(board)
        // 空画布整图智能防交叉排版；已有画布固定原节点不动，仅将新节点贴近关联人物防重叠排布
        const laidOut = computeIncrementalLayout(rawMerged, pinnedIds)
        const layoutMoved = !snapshotsEqual(rawMerged, laidOut)

        pushHistory(before)
        replaceBoard(laidOut)
        lastGoodRef.current = cloneSnapshot(rawMerged)
        revisionRef.current = board.revision
        setRevision(board.revision)
        conflictRef.current = false
        if (layoutMoved) {
          markChanged()
        } else {
          setSaveTick(0)
          setSaveStatus("saved")
        }
        toast.success("已合并并整理关系板", {
          description: "选中任意人物可聚焦查看其直连关系，也可按 Ctrl+Z 撤销。",
        })
        requestAnimationFrame(() => {
          void fitView({ padding: 0.24, duration: 260 })
        })
      } catch (error) {
        const copy = describeError(error)
        toast.error(copy.title, { description: copy.description })
      } finally {
        if (mountedRef.current) setBusySuggestionId(null)
      }
    },
    [
      busySuggestionId,
      finishEdit,
      fitView,
      markChanged,
      onAcceptSuggestion,
      pushHistory,
      replaceBoard,
    ],
  )

  const handleDismissSuggestion = useCallback(
    async (suggestionId: string) => {
      if (!onDismissSuggestion || busySuggestionId) return
      setBusySuggestionId(suggestionId)
      try {
        await onDismissSuggestion(suggestionId)
        toast.info("已忽略该关系草案")
      } catch (error) {
        const copy = describeError(error)
        toast.error(copy.title, { description: copy.description })
      } finally {
        if (mountedRef.current) setBusySuggestionId(null)
      }
    },
    [busySuggestionId, onDismissSuggestion],
  )

  const selectedNodeIds = useMemo(
    () => nodes.filter((node) => node.selected).map((node) => node.id),
    [nodes],
  )
  const selectedEdgeIds = useMemo(
    () => edges.filter((edge) => edge.selected).map((edge) => edge.id),
    [edges],
  )
  const hasSelection =
    selectedNodeIds.length > 0 || selectedEdgeIds.length > 0

  // 聚焦高亮集合：选中人物或关系时，只突出直连节点和边，其余温和淡化
  const focusSets = useMemo(() => {
    if (selectedNodeIds.length === 0 && selectedEdgeIds.length === 0) {
      return null
    }
    const activeNodes = new Set<string>(selectedNodeIds)
    const activeEdges = new Set<string>(selectedEdgeIds)
    for (const flowEdge of edges) {
      if (
        selectedNodeIds.includes(flowEdge.source) ||
        selectedNodeIds.includes(flowEdge.target) ||
        selectedEdgeIds.includes(flowEdge.id)
      ) {
        activeEdges.add(flowEdge.id)
        activeNodes.add(flowEdge.source)
        activeNodes.add(flowEdge.target)
      }
    }
    return { activeNodes, activeEdges }
  }, [edges, selectedEdgeIds, selectedNodeIds])

  const flowNodes = useMemo<PersonFlowNode[]>(() => {
    if (!focusSets) return nodes
    return nodes.map((node) => {
      const dimmed = !focusSets.activeNodes.has(node.id)
      if (Boolean(node.data.dimmed) === dimmed) return node
      return {
        ...node,
        data: {
          ...node.data,
          dimmed,
        },
      }
    })
  }, [focusSets, nodes])

  const flowEdges = useMemo<RelationFlowEdge[]>(() => {
    const pairBuckets = new Map<string, string[]>()
    for (const flowEdge of edges) {
      const key =
        flowEdge.source < flowEdge.target
          ? `${flowEdge.source}|${flowEdge.target}`
          : `${flowEdge.target}|${flowEdge.source}`
      const list = pairBuckets.get(key)
      if (list) list.push(flowEdge.id)
      else pairBuckets.set(key, [flowEdge.id])
    }

    return edges.map((flowEdge) => {
      const edge = flowEdge.data!.relation
      const color = CATEGORY_COLORS[edge.category] ?? CATEGORY_COLORS.other
      const arrow =
        edge.direction === "forward" || edge.direction === "both"
          ? { type: MarkerType.ArrowClosed, color, width: 16, height: 16 }
          : undefined
      const key =
        flowEdge.source < flowEdge.target
          ? `${flowEdge.source}|${flowEdge.target}`
          : `${flowEdge.target}|${flowEdge.source}`
      const bucket = pairBuckets.get(key) ?? [flowEdge.id]
      const parallelIndex = bucket.indexOf(flowEdge.id)
      const dimmed = focusSets ? !focusSets.activeEdges.has(flowEdge.id) : false

      return {
        ...flowEdge,
        type: "relation",
        animated: edge.certainty === "guess" && !dimmed,
        markerStart: edge.direction === "both" ? arrow : undefined,
        markerEnd: arrow,
        data: {
          relation: edge,
          parallelIndex: parallelIndex >= 0 ? parallelIndex : 0,
          parallelCount: bucket.length,
          dimmed,
        },
      }
    })
  }, [edges, focusSets])

  useEffect(() => {
    if (hasSelection && showSuggestionsPanel) {
      setShowSuggestionsPanel(false)
    }
  }, [hasSelection, showSuggestionsPanel])

  const showingSuggestions =
    !hasSelection && (showSuggestionsPanel || pendingSuggestions.length > 0)

  return (
    <div className="flex h-full min-h-[680px] flex-col bg-background">
      <header className="flex shrink-0 flex-wrap items-center justify-between gap-3 border-b border-border px-4 py-4 lg:px-6">
        <div className="min-w-0">
          <p className="text-caption text-muted-foreground">
            <Link to={breadcrumb.to} className="hover:text-foreground">
              {breadcrumb.label}
            </Link>{" "}
            › 人物关系板
          </p>
          <h1 className="mt-0.5 text-h1 text-foreground">{title}</h1>
        </div>
        <div className="flex items-center gap-2">
          {onAiSummarize ? (
            <Tooltip>
              <TooltipTrigger asChild>
                <Button
                  variant="secondary"
                  size="sm"
                  disabled={Boolean(aiDisabledReason) || aiRunning || currentAct < 0}
                  onClick={() => {
                    if (currentAct >= 0 && aiActs.length === 0) {
                      setAiActs([currentAct])
                    }
                    setAiDialogOpen(true)
                  }}
                >
                  {aiRunning ? (
                    <Loader2 className="size-3.5 animate-spin text-accent" />
                  ) : (
                    <Sparkles className="size-3.5 text-accent" />
                  )}
                  AI 整理关系
                </Button>
              </TooltipTrigger>
              {aiDisabledReason || currentAct < 0 ? (
                <TooltipContent side="bottom">
                  {aiDisabledReason || "开局后可使用 AI 整理人物关系"}
                </TooltipContent>
              ) : null}
            </Tooltip>
          ) : null}
          {suggestions.length > 0 ? (
            <Button
              variant={pendingSuggestions.length > 0 ? "secondary" : "ghost"}
              size="sm"
              onClick={openSuggestions}
              className={cn(
                pendingSuggestions.length > 0 &&
                  "border-primary/40 bg-primary/10 text-foreground hover:bg-primary/15",
              )}
            >
              <Sparkles className="size-3.5 text-primary" />
              AI 草案
              {pendingSuggestions.length > 0 ? (
                <span className="ml-0.5 rounded-full bg-primary px-1.5 py-0.2 text-[10px] font-semibold text-primary-foreground">
                  {pendingSuggestions.length}
                </span>
              ) : null}
            </Button>
          ) : null}
          <SaveIndicator
            status={saveStatus}
            onRetry={() => void saveCurrentRef.current()}
          />
          <span className="hidden text-caption text-muted-foreground sm:inline">
            rev {revision}
          </span>
        </div>
      </header>

      {saveStatus === "conflict" ? (
        <div className="flex shrink-0 flex-wrap items-center justify-between gap-3 border-b border-warning/40 bg-warning/10 px-4 py-2.5 text-caption text-warning lg:px-6">
          <span className="inline-flex items-center gap-2">
            <AlertTriangle className="size-3.5" />
            服务器版本已变化。你的本地内容仍在这里，请重新载入后再继续。
          </span>
          <Button
            variant="secondary"
            size="sm"
            className="h-7"
            loading={reloading}
            onClick={() => void reload()}
          >
            重新载入
          </Button>
        </div>
      ) : null}

      <div className="flex min-h-0 flex-1 flex-col lg:flex-row">
        <section className="relative min-h-[520px] min-w-0 flex-1 lg:min-h-0">
          <div
            ref={canvasRef}
            className="absolute inset-0 [--xy-background-color:var(--background)] [--xy-edge-stroke-default:var(--muted-foreground)] [--xy-handle-background-color:var(--accent)] [--xy-minimap-background-color:var(--card)]"
          >
            <ReactFlow<PersonFlowNode, RelationFlowEdge>
              nodes={flowNodes}
              edges={flowEdges}
              nodeTypes={NODE_TYPES}
              edgeTypes={EDGE_TYPES}
              connectionMode={ConnectionMode.Loose}
              onNodesChange={handleNodesChange}
              onEdgesChange={handleEdgesChange}
              onConnect={connectNodes}
              onNodeDragStart={startDrag}
              onNodeDragStop={finishDrag}
              onSelectionDragStart={startDrag}
              onSelectionDragStop={finishDrag}
              isValidConnection={(connection) =>
                connection.source !== connection.target
              }
              onPaneClick={finishEdit}
              minZoom={0.25}
              maxZoom={1.8}
              fitView
              fitViewOptions={{ padding: 0.24 }}
              snapToGrid
              snapGrid={[16, 16]}
              deleteKeyCode={null}
              multiSelectionKeyCode={["Meta", "Control"]}
              selectionKeyCode="Shift"
              connectionLineStyle={{
                stroke: "var(--accent)",
                strokeWidth: 2,
              }}
              className="bg-background"
            >
              <Background
                variant={BackgroundVariant.Dots}
                gap={20}
                size={1.1}
                color="var(--border)"
              />
            </ReactFlow>
          </div>

          <div className="pointer-events-none absolute top-3 left-3 flex max-w-[calc(100%-1.5rem)] flex-wrap items-center gap-1 rounded-card border border-border bg-popover/92 p-1 shadow-overlay backdrop-blur">
            <ToolbarButton
              label="新增人物"
              onClick={addNode}
              className="pointer-events-auto"
            >
              <Plus className="size-4" />
            </ToolbarButton>
            <span className="mx-0.5 h-5 w-px bg-border" />
            <ToolbarButton
              label="撤销"
              onClick={undo}
              disabled={history.past.length === 0}
              className="pointer-events-auto"
            >
              <Undo2 className="size-4" />
            </ToolbarButton>
            <ToolbarButton
              label="重做"
              onClick={redo}
              disabled={history.future.length === 0}
              className="pointer-events-auto"
            >
              <Redo2 className="size-4" />
            </ToolbarButton>
            <span className="mx-0.5 h-5 w-px bg-border" />
            <ToolbarButton
              label="缩小"
              onClick={() => void zoomOut({ duration: 180 })}
              className="pointer-events-auto"
            >
              <ZoomOut className="size-4" />
            </ToolbarButton>
            <ToolbarButton
              label="放大"
              onClick={() => void zoomIn({ duration: 180 })}
              className="pointer-events-auto"
            >
              <ZoomIn className="size-4" />
            </ToolbarButton>
            <ToolbarButton
              label="适应画布"
              onClick={() => void fitView({ padding: 0.24, duration: 240 })}
              className="pointer-events-auto"
            >
              <Maximize2 className="size-4" />
            </ToolbarButton>
            <ToolbarButton
              label="自动整理布局"
              onClick={autoLayout}
              disabled={business.nodes.length <= 1}
              className="pointer-events-auto"
            >
              <LayoutGrid className="size-4" />
            </ToolbarButton>
            <span className="mx-0.5 h-5 w-px bg-border" />
            <ToolbarButton
              label="删除所选"
              onClick={deleteSelection}
              disabled={!hasSelection}
              className="pointer-events-auto"
            >
              <Trash2 className="size-4 text-danger" />
            </ToolbarButton>
          </div>

          {business.nodes.length === 0 ? (
            <div className="pointer-events-none absolute inset-0 grid place-items-center px-6">
              <div className="pointer-events-auto max-w-xs text-center">
                <span className="mx-auto grid size-11 place-items-center rounded-full border border-border bg-surface-soft text-muted-foreground">
                  <Network className="size-5" />
                </span>
                <p className="mt-3 text-h2 text-foreground">关系板还是空的</p>
                <p className="mt-1 text-caption text-muted-foreground">
                  先放入一个人物，再拖拽节点之间的圆点建立关系。
                </p>
                <div className="mt-4 flex items-center justify-center gap-2">
                  <Button variant="primary" size="sm" onClick={addNode}>
                    <Plus className="size-3.5" />
                    新增人物
                  </Button>
                  {onAiSummarize ? (
                    <Button
                      variant="secondary"
                      size="sm"
                      disabled={Boolean(aiDisabledReason) || aiRunning || currentAct < 0}
                      onClick={() => {
                        if (currentAct >= 0 && aiActs.length === 0) {
                          setAiActs([currentAct])
                        }
                        setAiDialogOpen(true)
                      }}
                    >
                      <Sparkles className="size-3.5 text-accent" />
                      AI 整理关系
                    </Button>
                  ) : null}
                </div>
              </div>
            </div>
          ) : null}
        </section>

        <aside className="shrink-0 border-t border-border bg-card lg:w-[336px] lg:overflow-y-auto lg:border-t-0 lg:border-l">
          {showingSuggestions ? (
            <RelationSuggestionsPanel
              suggestions={suggestions}
              busyId={busySuggestionId}
              onAccept={(id, payload) => void handleAcceptSuggestion(id, payload)}
              onDismiss={(id) => void handleDismissSuggestion(id)}
            />
          ) : (
            <RelationInspector
              nodes={business.nodes}
              edges={business.edges}
              selectedNodeIds={selectedNodeIds}
              selectedEdgeIds={selectedEdgeIds}
              players={players}
              onEditStart={beginEdit}
              onEditEnd={finishEdit}
              onNodePatch={patchNode}
              onEdgePatch={patchEdge}
              onDeleteSelection={deleteSelection}
            />
          )}
        </aside>
      </div>

      {/* AI 整理人物关系弹窗 */}
      <Dialog
        open={aiDialogOpen}
        onOpenChange={(open) => {
          if (!aiRunning) setAiDialogOpen(open)
        }}
      >
        <DialogContent className="sm:max-w-lg">
          <DialogHeader>
            <DialogTitle className="flex items-center gap-2">
              <Sparkles className="size-4 text-accent" />
              AI 整理人物关系草案
            </DialogTitle>
            <DialogDescription>
              复用主持人同级推理与缓存，严格防剧透（不泄露真凶与未公开剧情）；结果先进入右侧「待审核草案」，勾选后再增量合并到画布。
            </DialogDescription>
          </DialogHeader>

          <div className="space-y-4 py-1">
            {/* 分析范围 */}
            <div className="space-y-2">
              <label className="text-caption font-medium text-foreground">
                整理范围
              </label>
              <div className="grid grid-cols-2 gap-2">
                <button
                  type="button"
                  disabled={aiRunning}
                  onClick={() => setAiScope("full")}
                  className={cn(
                    "cursor-pointer rounded-control border px-3 py-2 text-left text-caption transition-colors",
                    aiScope === "full"
                      ? "border-primary bg-primary/10 font-medium text-foreground"
                      : "border-border bg-surface-soft/50 text-muted-foreground hover:text-foreground",
                  )}
                >
                  <div>全量进度梳理</div>
                  <div className="mt-0.5 text-[11px] font-normal text-muted-foreground">
                    截至第 {Math.max(0, currentAct)} 章的全部已公开关系
                  </div>
                </button>
                <button
                  type="button"
                  disabled={aiRunning || unlockedActs.length === 0}
                  onClick={() => {
                    setAiScope("chapters")
                    if (aiActs.length === 0 && currentAct >= 0) {
                      setAiActs([currentAct])
                    }
                  }}
                  className={cn(
                    "cursor-pointer rounded-control border px-3 py-2 text-left text-caption transition-colors",
                    aiScope === "chapters"
                      ? "border-primary bg-primary/10 font-medium text-foreground"
                      : "border-border bg-surface-soft/50 text-muted-foreground hover:text-foreground",
                  )}
                >
                  <div>聚焦指定章节</div>
                  <div className="mt-0.5 text-[11px] font-normal text-muted-foreground">
                    仅整理勾选章节新出现的人物与关系
                  </div>
                </button>
              </div>
            </div>

            {aiScope === "chapters" ? (
              <div className="space-y-2 rounded-control border border-border/80 bg-surface-soft/40 p-3">
                <div className="flex items-center justify-between gap-2">
                  <span className="text-[12px] font-medium text-foreground">
                    选择聚焦章节（可多选）
                  </span>
                  {currentAct >= 0 ? (
                    <button
                      type="button"
                      disabled={aiRunning}
                      onClick={() => setAiActs([currentAct])}
                      className="cursor-pointer text-[11px] text-primary hover:underline"
                    >
                      仅当前章（第 {currentAct} 章）
                    </button>
                  ) : null}
                </div>
                <div className="flex flex-wrap gap-1.5">
                  {unlockedActs.map((act) => {
                    const checked = aiActs.includes(act)
                    return (
                      <button
                        key={act}
                        type="button"
                        disabled={aiRunning}
                        onClick={() =>
                          setAiActs((prev) =>
                            prev.includes(act)
                              ? prev.filter((item) => item !== act)
                              : [...prev, act].sort((a, b) => a - b),
                          )
                        }
                        className={cn(
                          "cursor-pointer rounded-full border px-2.5 py-0.5 text-[12px] transition-colors",
                          checked
                            ? "border-primary bg-primary text-primary-foreground"
                            : "border-border bg-background text-muted-foreground hover:border-foreground/30 hover:text-foreground",
                        )}
                      >
                        第 {act} 章
                      </button>
                    )
                  })}
                </div>
              </div>
            ) : null}

            {/* 画布感知增量开关 */}
            <label className="flex cursor-pointer items-center gap-2 text-[12px] text-muted-foreground select-none">
              <input
                type="checkbox"
                disabled={aiRunning}
                checked={aiIncremental}
                onChange={(event) => setAiIncremental(event.target.checked)}
                className="size-3.5 accent-primary"
              />
              参考当前画布已有节点与连线做增量补充（复用已有称谓、减少重复边）
            </label>

            {/* 可选自定义提示词 */}
            <div className="space-y-1.5">
              <label className="text-caption font-medium text-foreground">
                自定义提示词（可选，留空按默认规则整理）
              </label>
              <textarea
                rows={3}
                disabled={aiRunning}
                value={aiPrompt}
                onChange={(event) => setAiPrompt(event.target.value)}
                placeholder="例如：重点整理与中村健有金钱或债务往来的人物关系…"
                className="w-full resize-none rounded-control border border-border bg-background px-3 py-2 text-caption text-foreground outline-none placeholder:text-muted-foreground/70 focus:border-primary/60 focus:ring-1 focus:ring-ring/40"
              />
              <div className="flex flex-wrap gap-1.5">
                {RELATION_SUMMARY_PRESETS.map((preset) => (
                  <button
                    key={preset.label}
                    type="button"
                    disabled={aiRunning}
                    onClick={() => setAiPrompt(preset.prompt)}
                    className="cursor-pointer rounded-full border border-border/80 bg-surface-soft/60 px-2.5 py-0.5 text-[11px] text-muted-foreground transition-colors hover:border-accent/50 hover:text-foreground"
                  >
                    {preset.label}
                  </button>
                ))}
              </div>
            </div>
          </div>

          <DialogFooter>
            <Button
              variant="ghost"
              size="sm"
              disabled={aiRunning}
              onClick={() => setAiDialogOpen(false)}
            >
              取消
            </Button>
            <Button
              size="sm"
              loading={aiRunning}
              disabled={
                !onAiSummarize ||
                (aiScope === "chapters" && aiActs.length === 0)
              }
              onClick={async () => {
                if (!onAiSummarize) return
                if (aiScope === "chapters" && aiActs.length === 0) {
                  toast.warning("请至少选择一个已解锁章节")
                  return
                }
                setAiRunning(true)
                try {
                  if (aiIncremental) {
                    await saveCurrentRef.current()
                  }
                  const res = await onAiSummarize({
                    scope: aiScope,
                    acts: aiScope === "chapters" ? aiActs : undefined,
                    prompt: aiPrompt.trim(),
                    incremental: aiIncremental,
                  })
                  if (!mountedRef.current) return
                  setAiDialogOpen(false)
                  openSuggestions()
                  toast.success("已生成人物关系草案", {
                    description: `${res.suggestion.summary}（+${res.suggestion.nodes.length} 人物 / +${res.suggestion.edges.length} 关系，请在右侧勾选采纳）`,
                  })
                } catch (err) {
                  const copy = describeError(err)
                  toast.error(copy.title, { description: copy.description })
                } finally {
                  if (mountedRef.current) setAiRunning(false)
                }
              }}
            >
              <Sparkles className="size-3.5" />
              {aiRunning ? "正在推理整理…" : "生成待审核草案"}
            </Button>
          </DialogFooter>
        </DialogContent>
      </Dialog>
    </div>
  )
}

function ToolbarButton({
  label,
  onClick,
  disabled = false,
  className,
  children,
}: {
  label: string
  onClick: () => void
  disabled?: boolean
  className?: string
  children: ReactNode
}) {
  return (
    <Tooltip>
      <TooltipTrigger asChild>
        <button
          type="button"
          aria-label={label}
          disabled={disabled}
          onClick={onClick}
          className={cn(
            "grid size-8 place-items-center rounded-control text-muted-foreground transition-colors hover:bg-muted hover:text-foreground disabled:pointer-events-none disabled:opacity-35",
            className,
          )}
        >
          {children}
        </button>
      </TooltipTrigger>
      <TooltipContent side="bottom">{label}</TooltipContent>
    </Tooltip>
  )
}

function SaveIndicator({
  status,
  onRetry,
}: {
  status: SaveStatus
  onRetry: () => void
}) {
  if (status === "saving") {
    return (
      <span className="inline-flex items-center gap-1.5 text-caption text-muted-foreground">
        <Loader2 className="size-3.5 animate-spin" />
        保存中
      </span>
    )
  }

  if (status === "error") {
    return (
      <button
        type="button"
        onClick={onRetry}
        className="inline-flex items-center gap-1.5 rounded-control px-2 py-1 text-caption text-danger transition-colors hover:bg-danger/10"
      >
        <CloudOff className="size-3.5" />
        保存失败，重试
      </button>
    )
  }

  if (status === "conflict") {
    return (
      <span className="inline-flex items-center gap-1.5 text-caption text-warning">
        <AlertTriangle className="size-3.5" />
        版本冲突
      </span>
    )
  }

  return (
    <span className="inline-flex items-center gap-1.5 text-caption text-muted-foreground">
      <Check className="size-3.5 text-success" />
      已保存
    </span>
  )
}
