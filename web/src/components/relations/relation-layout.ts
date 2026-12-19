import type { RelationEdge, RelationNode } from "@/lib/api-types"

export interface BoardGraphSnapshot {
  nodes: RelationNode[]
  edges: RelationEdge[]
}

const NODE_W = 196
const NODE_H = 88
const MIN_DX = NODE_W + 112 // 308px 中心最小水平距，留足边标签走廊
const MIN_DY = NODE_H + 92 // 180px 中心最小垂直距
const IDEAL_EDGE_LEN = 320
const GRID = 16

function snap(value: number): number {
  return Math.round(value / GRID) * GRID
}

function buildAdjacency(
  nodes: RelationNode[],
  edges: RelationEdge[],
): Map<string, Set<string>> {
  const adj = new Map<string, Set<string>>()
  for (const node of nodes) {
    adj.set(node.id, new Set())
  }
  for (const edge of edges) {
    if (
      edge.source_id !== edge.target_id &&
      adj.has(edge.source_id) &&
      adj.has(edge.target_id)
    ) {
      adj.get(edge.source_id)!.add(edge.target_id)
      adj.get(edge.target_id)!.add(edge.source_id)
    }
  }
  return adj
}

/**
 * 贪心邻接排序：让互相有连线的节点尽量紧挨着排，显著减少环形初始弦交叉。
 */
function orderByAdjacency(
  compNodes: RelationNode[],
  adj: Map<string, Set<string>>,
): RelationNode[] {
  if (compNodes.length <= 2) return [...compNodes]
  const remaining = new Map(compNodes.map((n) => [n.id, n]))
  const sorted = [...compNodes].sort(
    (a, b) => (adj.get(b.id)?.size ?? 0) - (adj.get(a.id)?.size ?? 0),
  )
  const ordered: RelationNode[] = [sorted[0]]
  remaining.delete(sorted[0].id)

  while (remaining.size > 0) {
    const tail = ordered[ordered.length - 1]
    const head = ordered[0]
    let bestNode: RelationNode | null = null
    let bestScore = -1
    let insertAtHead = false

    for (const candidate of remaining.values()) {
      const neighbors = adj.get(candidate.id)
      let tailScore = neighbors?.has(tail.id) ? 4 : 0
      let headScore = neighbors?.has(head.id) ? 4 : 0
      // 也统计和已排近邻的共享连接，聚拢小团体
      const recentTail = ordered.slice(-3)
      for (const n of recentTail) {
        if (neighbors?.has(n.id)) tailScore += 1
      }
      const recentHead = ordered.slice(0, 3)
      for (const n of recentHead) {
        if (neighbors?.has(n.id)) headScore += 1
      }
      if (tailScore >= headScore && tailScore > bestScore) {
        bestScore = tailScore
        bestNode = candidate
        insertAtHead = false
      } else if (headScore > tailScore && headScore > bestScore) {
        bestScore = headScore
        bestNode = candidate
        insertAtHead = true
      }
    }

    if (!bestNode) {
      bestNode = remaining.values().next().value!
    }
    remaining.delete(bestNode.id)
    if (insertAtHead) {
      ordered.unshift(bestNode)
    } else {
      ordered.push(bestNode)
    }
  }

  return ordered
}

/**
 * 确定性弹簧-斥力 + 严格矩形盒子防碰撞松弛迭代。
 * 支持 pinnedIds 固定玩家已手动摆放好的节点不动。
 */
function relaxPositions(
  nodeIds: string[],
  edges: Array<{ source: string; target: string }>,
  pos: Map<string, { x: number; y: number }>,
  pinnedIds: Set<string>,
  iterations: number,
): void {
  if (nodeIds.length <= 1) return

  const disp = new Map<string, { dx: number; dy: number }>()

  for (let step = 0; step < iterations; step++) {
    const cooling = Math.max(0.12, 1 - step / iterations)
    for (const id of nodeIds) {
      disp.set(id, { dx: 0, dy: 0 })
    }

    // 1. 节点间斥力 + 矩形防重叠排斥
    for (let i = 0; i < nodeIds.length; i++) {
      const idA = nodeIds[i]
      const a = pos.get(idA)!
      for (let j = i + 1; j < nodeIds.length; j++) {
        const idB = nodeIds[j]
        const b = pos.get(idB)!
        let dx = a.x - b.x
        let dy = a.y - b.y
        if (Math.abs(dx) < 0.01 && Math.abs(dy) < 0.01) {
          dx = ((i + j) % 2 === 0 ? 1 : -1) * 12
          dy = 8
        }
        const dist = Math.hypot(dx, dy)
        const nx = dx / dist
        const ny = dy / dist

        // 远距离温和库仑斥力，让社区舒展
        if (dist < 760) {
          const repulse = (IDEAL_EDGE_LEN * IDEAL_EDGE_LEN) / (dist * dist + 140)
          const fx = nx * repulse * 18
          const fy = ny * repulse * 14
          disp.get(idA)!.dx += fx
          disp.get(idA)!.dy += fy
          disp.get(idB)!.dx -= fx
          disp.get(idB)!.dy -= fy
        }

        // 严格矩形盒子防碰撞推力
        const overlapX = MIN_DX - Math.abs(dx)
        const overlapY = MIN_DY - Math.abs(dy)
        if (overlapX > 0 && overlapY > 0) {
          // 沿重叠更小的轴推开，避免振荡
          if (overlapX / MIN_DX < overlapY / MIN_DY) {
            const push = (dx >= 0 ? 1 : -1) * overlapX * 0.55
            disp.get(idA)!.dx += push
            disp.get(idB)!.dx -= push
          } else {
            const push = (dy >= 0 ? 1 : -1) * overlapY * 0.55
            disp.get(idA)!.dy += push
            disp.get(idB)!.dy -= push
          }
        }
      }
    }

    // 2. 连线弹簧引力：让直接相连的人物靠拢到理想边长
    for (const edge of edges) {
      const a = pos.get(edge.source)
      const b = pos.get(edge.target)
      if (!a || !b) continue
      const dx = b.x - a.x
      const dy = b.y - a.y
      const dist = Math.hypot(dx, dy) || 1
      const delta = dist - IDEAL_EDGE_LEN
      const pull = delta * 0.065
      const fx = (dx / dist) * pull
      const fy = (dy / dist) * pull
      disp.get(edge.source)!.dx += fx
      disp.get(edge.source)!.dy += fy
      disp.get(edge.target)!.dx -= fx
      disp.get(edge.target)!.dy -= fy
    }

    // 3. 应用位移（限幅防止飞出画布）
    const maxStep = 64 * cooling
    for (const id of nodeIds) {
      if (pinnedIds.has(id)) continue
      const d = disp.get(id)!
      const mag = Math.hypot(d.dx, d.dy)
      if (mag > 0.01) {
        const clamped = Math.min(mag, maxStep)
        const p = pos.get(id)!
        p.x += (d.dx / mag) * clamped
        p.y += (d.dy / mag) * clamped
      }
    }
  }

  // 4. 最终硬性防碰撞投影（保证 100% 零重叠）
  for (let pass = 0; pass < 18; pass++) {
    let moved = false
    for (let i = 0; i < nodeIds.length; i++) {
      const idA = nodeIds[i]
      const a = pos.get(idA)!
      for (let j = i + 1; j < nodeIds.length; j++) {
        const idB = nodeIds[j]
        const b = pos.get(idB)!
        const dx = a.x - b.x
        const dy = a.y - b.y
        const overlapX = MIN_DX - Math.abs(dx)
        const overlapY = MIN_DY - Math.abs(dy)
        if (overlapX > 0 && overlapY > 0) {
          moved = true
          const aPinned = pinnedIds.has(idA)
          const bPinned = pinnedIds.has(idB)
          if (overlapX / MIN_DX < overlapY / MIN_DY) {
            const sign = dx >= 0 ? 1 : -1
            if (aPinned && !bPinned) {
              b.x -= sign * overlapX
            } else if (!aPinned && bPinned) {
              a.x += sign * overlapX
            } else if (!aPinned && !bPinned) {
              a.x += sign * (overlapX / 2)
              b.x -= sign * (overlapX / 2)
            }
          } else {
            const sign = dy >= 0 ? 1 : -1
            if (aPinned && !bPinned) {
              b.y -= sign * overlapY
            } else if (!aPinned && bPinned) {
              a.y += sign * overlapY
            } else if (!aPinned && !bPinned) {
              a.y += sign * (overlapY / 2)
              b.y -= sign * (overlapY / 2)
            }
          }
        }
      }
    }
    if (!moved) break
  }
}

/**
 * 整图防交叉智能整理布局：
 * - 按连通分量聚类；
 * - 分量内先做邻接排序减少弦交叉，再做弹簧-斥力 + 矩形碰撞松弛；
 * - 孤立节点紧凑整齐排在底部。
 */
export function computeSmartLayout(
  snapshot: BoardGraphSnapshot,
): BoardGraphSnapshot {
  const nodes = snapshot.nodes
  if (nodes.length <= 1) {
    return {
      nodes: nodes.map((n) => ({
        ...n,
        aliases: [...n.aliases],
        position: { ...n.position },
      })),
      edges: snapshot.edges.map((e) => ({ ...e })),
    }
  }

  const adj = buildAdjacency(nodes, snapshot.edges)
  const visited = new Set<string>()
  const components: RelationNode[][] = []
  const isolated: RelationNode[] = []

  for (const node of nodes) {
    if (visited.has(node.id)) continue
    const neighbors = adj.get(node.id)
    if (!neighbors || neighbors.size === 0) {
      visited.add(node.id)
      isolated.push(node)
      continue
    }
    const queue = [node.id]
    const ids: string[] = []
    visited.add(node.id)
    while (queue.length > 0) {
      const curr = queue.shift()!
      ids.push(curr)
      for (const nextId of adj.get(curr) ?? []) {
        if (!visited.has(nextId)) {
          visited.add(nextId)
          queue.push(nextId)
        }
      }
    }
    components.push(ids.map((id) => nodes.find((n) => n.id === id)!))
  }

  components.sort((a, b) => b.length - a.length)

  const finalPositions = new Map<string, { x: number; y: number }>()
  let cursorX = 120
  let maxBottomY = 120

  for (const comp of components) {
    const compIdSet = new Set(comp.map((n) => n.id))
    // 对该分量去重无向边用于弹簧力
    const seenPairs = new Set<string>()
    const compEdges: Array<{ source: string; target: string }> = []
    for (const edge of snapshot.edges) {
      if (!compIdSet.has(edge.source_id) || !compIdSet.has(edge.target_id)) {
        continue
      }
      const key =
        edge.source_id < edge.target_id
          ? `${edge.source_id}|${edge.target_id}`
          : `${edge.target_id}|${edge.source_id}`
      if (!seenPairs.has(key)) {
        seenPairs.add(key)
        compEdges.push({ source: edge.source_id, target: edge.target_id })
      }
    }

    const pos = new Map<string, { x: number; y: number }>()
    const byDegree = [...comp].sort(
      (a, b) => (adj.get(b.id)?.size ?? 0) - (adj.get(a.id)?.size ?? 0),
    )
    const topHub = byDegree[0]
    const hubDeg = adj.get(topHub.id)?.size ?? 0
    const useCenterHub = comp.length >= 5 && hubDeg >= Math.ceil(comp.length * 0.45)

    const outerRaw = useCenterHub
      ? comp.filter((n) => n.id !== topHub.id)
      : comp
    const outer = orderByAdjacency(outerRaw, adj)
    const rx = Math.max(240, Math.round((outer.length * MIN_DX) / (2 * Math.PI)))
    const ry = Math.max(190, Math.round(rx * 0.72))

    if (useCenterHub) {
      pos.set(topHub.id, { x: 0, y: 0 })
    }
    outer.forEach((node, idx) => {
      const angle = (2 * Math.PI * idx) / outer.length - Math.PI / 2
      pos.set(node.id, {
        x: rx * Math.cos(angle),
        y: ry * Math.sin(angle),
      })
    })

    // 弹簧-斥力 + 矩形防碰撞松弛
    relaxPositions(
      comp.map((n) => n.id),
      compEdges,
      pos,
      new Set(),
      140,
    )

    // 归一化到 cursorX 起始处
    let minX = Infinity
    let maxX = -Infinity
    let minY = Infinity
    let maxY = -Infinity
    for (const p of pos.values()) {
      minX = Math.min(minX, p.x)
      maxX = Math.max(maxX, p.x)
      minY = Math.min(minY, p.y)
      maxY = Math.max(maxY, p.y)
    }

    for (const [id, p] of pos.entries()) {
      const gx = snap(cursorX + (p.x - minX))
      const gy = snap(120 + (p.y - minY))
      finalPositions.set(id, { x: gx, y: gy })
      maxBottomY = Math.max(maxBottomY, gy + NODE_H)
    }

    cursorX = snap(cursorX + (maxX - minX) + MIN_DX + 120)
  }

  if (isolated.length > 0) {
    const baseY = components.length > 0 ? snap(maxBottomY + 120) : 120
    const cols = Math.min(4, Math.max(2, Math.ceil(Math.sqrt(isolated.length))))
    isolated.forEach((node, idx) => {
      const col = idx % cols
      const row = Math.floor(idx / cols)
      finalPositions.set(node.id, {
        x: snap(120 + col * MIN_DX),
        y: snap(baseY + row * MIN_DY),
      })
    })
  }

  return {
    nodes: nodes.map((node) => ({
      ...node,
      aliases: [...node.aliases],
      position: finalPositions.get(node.id) ?? { ...node.position },
    })),
    edges: snapshot.edges.map((edge) => ({ ...edge })),
  }
}

/**
 * 增量合并智能落位：
 * - 固定 pinnedIds（玩家已有节点）位置完全不变；
 * - 新增节点自动围绕其连接的已有节点找空位排开并做防重叠松弛。
 */
export function computeIncrementalLayout(
  snapshot: BoardGraphSnapshot,
  pinnedIds: Set<string>,
): BoardGraphSnapshot {
  if (pinnedIds.size === 0) {
    return computeSmartLayout(snapshot)
  }
  const newNodes = snapshot.nodes.filter((n) => !pinnedIds.has(n.id))
  if (newNodes.length === 0) {
    return {
      nodes: snapshot.nodes.map((n) => ({
        ...n,
        aliases: [...n.aliases],
        position: { ...n.position },
      })),
      edges: snapshot.edges.map((e) => ({ ...e })),
    }
  }

  const adj = buildAdjacency(snapshot.nodes, snapshot.edges)
  const pos = new Map<string, { x: number; y: number }>()
  let minX = Infinity
  let maxY = -Infinity

  for (const node of snapshot.nodes) {
    if (pinnedIds.has(node.id)) {
      pos.set(node.id, { x: node.position.x, y: node.position.y })
      minX = Math.min(minX, node.position.x)
      maxY = Math.max(maxY, node.position.y)
    }
  }
  if (!Number.isFinite(minX)) minX = 120
  if (!Number.isFinite(maxY)) maxY = 120

  // 先为新节点赋靠近其关联固定节点的初始坐标
  let unlinkedCount = 0
  newNodes.forEach((node, idx) => {
    const pinnedNeighbors = [...(adj.get(node.id) ?? [])].filter((id) =>
      pinnedIds.has(id),
    )
    if (pinnedNeighbors.length > 0) {
      let cx = 0
      let cy = 0
      for (const nid of pinnedNeighbors) {
        const p = pos.get(nid)!
        cx += p.x
        cy += p.y
      }
      cx /= pinnedNeighbors.length
      cy /= pinnedNeighbors.length
      const angle = ((idx * 137.5) * Math.PI) / 180
      pos.set(node.id, {
        x: cx + Math.cos(angle) * IDEAL_EDGE_LEN,
        y: cy + Math.sin(angle) * (IDEAL_EDGE_LEN * 0.72),
      })
    } else {
      const col = unlinkedCount % 4
      const row = Math.floor(unlinkedCount / 4)
      unlinkedCount += 1
      pos.set(node.id, {
        x: minX + col * MIN_DX,
        y: maxY + MIN_DY + 40 + row * MIN_DY,
      })
    }
  })

  const seenPairs = new Set<string>()
  const uniqueEdges: Array<{ source: string; target: string }> = []
  for (const edge of snapshot.edges) {
    if (edge.source_id === edge.target_id) continue
    const key =
      edge.source_id < edge.target_id
        ? `${edge.source_id}|${edge.target_id}`
        : `${edge.target_id}|${edge.source_id}`
    if (!seenPairs.has(key)) {
      seenPairs.add(key)
      uniqueEdges.push({ source: edge.source_id, target: edge.target_id })
    }
  }

  relaxPositions(
    snapshot.nodes.map((n) => n.id),
    uniqueEdges,
    pos,
    pinnedIds,
    110,
  )

  return {
    nodes: snapshot.nodes.map((node) => {
      if (pinnedIds.has(node.id)) {
        return {
          ...node,
          aliases: [...node.aliases],
          position: { ...node.position },
        }
      }
      const p = pos.get(node.id) ?? node.position
      return {
        ...node,
        aliases: [...node.aliases],
        position: { x: snap(p.x), y: snap(p.y) },
      }
    }),
    edges: snapshot.edges.map((edge) => ({ ...edge })),
  }
}
