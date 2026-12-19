import { toast } from "sonner"
import { create } from "zustand"

import { api, streamRoomEvents } from "./api"
import type { RoomEvent, RoomMessage, RoomState } from "./api-types"
import { queryClient } from "./query-client"

/** 正在逐字生成的气泡（主持人或某个 AI 玩家）。 */
export interface RoomBubble {
  role: string
  text: string
  playerId?: number
  name?: string
  waiting: boolean
}

export type RoomConnection = "offline" | "connecting" | "live"

interface RoomStoreState {
  roomId: string | null
  state: RoomState | null
  status: "idle" | "loading" | "ready" | "error" | "deleted"
  error: string | null
  connection: RoomConnection
  /** 回合进行中（用于禁用输入） */
  turnActive: boolean
  streaming: RoomBubble[]
  /** 已消费到的服务端事件序号 */
  lastSeq: number

  open: (roomId: string) => void
  close: () => void
  refresh: () => Promise<void>
  setTurnActive: (active: boolean) => void
}

// 连接相关的可变状态放在模块级，不进 store（避免无谓的重渲染）
let controller: AbortController | null = null
let reconnectTimer: number | null = null
let activeRoomId: string | null = null
let attempt = 0
let refreshPromise: Promise<void> | null = null

function bubbleRole(data: Record<string, unknown>): string {
  const actor = typeof data.actor === "string" ? data.actor : ""
  if (actor) return actor
  const pid = typeof data.player_id === "number" ? data.player_id : null
  return pid ? `player${pid}` : "host"
}

export const useRoomStore = create<RoomStoreState>()((set, get) => {
  const teardown = () => {
    controller?.abort()
    controller = null
    if (reconnectTimer !== null) {
      window.clearTimeout(reconnectTimer)
      reconnectTimer = null
    }
  }

  /** 拉一次房间快照，然后从 last_seq 接着订阅事件。 */
  const bootstrap = async (): Promise<void> => {
    const roomId = activeRoomId
    if (!roomId) return
    try {
      const state = await api.getRoom(roomId)
      if (activeRoomId !== roomId) return
      set({
        state,
        status: "ready",
        error: null,
        lastSeq: state.last_seq,
        // 快照是权威来源：清掉可能残留的流式气泡
        streaming: [],
      })
      connect()
    } catch (error) {
      if (activeRoomId !== roomId) return
      set({
        status: get().state ? "ready" : "error",
        error: error instanceof Error ? error.message : "房间状态加载失败",
      })
      scheduleReconnect()
    }
  }

  const scheduleReconnect = () => {
    const roomId = activeRoomId
    if (!roomId) return
    if (reconnectTimer !== null) window.clearTimeout(reconnectTimer)
    attempt += 1
    const delay = Math.min(800 * attempt, 5_000)
    set({ connection: "connecting" })
    reconnectTimer = window.setTimeout(() => {
      reconnectTimer = null
      void bootstrap()
    }, delay)
  }

  const connect = () => {
    const roomId = activeRoomId
    if (!roomId) return
    teardown()
    controller = new AbortController()
    const signal = controller.signal
    set({ connection: "connecting" })

    streamRoomEvents(roomId, get().lastSeq, {
      signal,
      onOpen: () => {
        attempt = 0
        set({ connection: "live" })
      },
      onEvent: (event) => handleEvent(roomId, event),
    })
      .then(() => {
        // 服务端正常收流（例如被踢下线）→ 不重连，交给下一次 refresh
        if (!signal.aborted && activeRoomId === roomId) {
          set({ connection: "offline" })
        }
      })
      .catch(() => {
        if (signal.aborted || activeRoomId !== roomId) return
        set({ connection: "offline" })
        scheduleReconnect()
      })
  }

  const handleEvent = (roomId: string, event: RoomEvent) => {
    if (activeRoomId !== roomId) return
    set((s) => ({ lastSeq: Math.max(s.lastSeq, event.seq) }))
    const data = (event.data ?? {}) as Record<string, unknown>

    switch (event.type) {
      case "sync.required":
        // 事件日志有缺口：重新拉快照 + 重连
        void bootstrap()
        return

      case "turn.begin": {
        const role = bubbleRole(data)
        const pid = typeof data.player_id === "number" ? data.player_id : undefined
        set((s) => ({
          turnActive: true,
          streaming: [
            ...s.streaming.filter((bubble) => bubble.role !== role),
            {
              role,
              text: "",
              playerId: pid,
              name: typeof data.name === "string" ? data.name : undefined,
              waiting: true,
            },
          ],
        }))
        return
      }

      case "turn.token": {
        const role = bubbleRole(data)
        const text = typeof data.text === "string" ? data.text : ""
        const pid = typeof data.player_id === "number" ? data.player_id : undefined
        set((s) => {
          const existing = s.streaming.find((bubble) => bubble.role === role)
          const next: RoomBubble = {
            role,
            playerId: pid ?? existing?.playerId,
            name: existing?.name,
            text: (existing?.text ?? "") + text,
            waiting: false,
          }
          return {
            streaming: [
              ...s.streaming.filter((bubble) => bubble.role !== role),
              next,
            ],
          }
        })
        return
      }

      case "turn.completed": {
        const nextHint =
          typeof data.hint_level === "number" ? data.hint_level : undefined
        const nextAct =
          typeof data.current_act === "number" ? data.current_act : undefined
        set((s) => ({
          turnActive: false,
          state:
            s.state && (nextHint !== undefined || nextAct !== undefined)
              ? {
                  ...s.state,
                  ...(nextAct !== undefined ? { current_act: nextAct } : {}),
                  ...(nextHint !== undefined ? { hint_level: nextHint } : {}),
                }
              : s.state,
        }))
        return
      }

      case "turn.cancelled": {
        const nextHint =
          typeof data.hint_level === "number" ? data.hint_level : undefined
        const nextAct =
          typeof data.current_act === "number" ? data.current_act : undefined
        set((s) => ({
          turnActive: false,
          streaming: [],
          state:
            s.state && (nextHint !== undefined || nextAct !== undefined)
              ? {
                  ...s.state,
                  ...(nextAct !== undefined ? { current_act: nextAct } : {}),
                  ...(nextHint !== undefined ? { hint_level: nextHint } : {}),
                }
              : s.state,
        }))
        return
      }

      case "turn.error": {
        set({ turnActive: false, streaming: [] })
        void queryClient.invalidateQueries({ queryKey: ["health"] })
        void queryClient.invalidateQueries({ queryKey: ["config", "status"] })
        return
      }

      case "message.created": {
        const message = event.data as RoomMessage | null
        if (!message || typeof message.id !== "string") return
        set((s) => {
          const state = s.state
          if (!state) return { streaming: [] }
          const exists = state.messages.some((item) => item.id === message.id)
          return {
            state: exists
              ? state
              : { ...state, messages: [...state.messages, message] },
            // 完整消息到了，对应的流式气泡撤掉
            streaming: s.streaming.filter((bubble) => bubble.role !== message.role),
          }
        })
        return
      }

      case "relation_suggestion.created": {
        void queryClient.invalidateQueries({
          queryKey: ["rooms", roomId, "relation-board", "suggestions"],
        })
        const summary =
          typeof data.summary === "string" ? data.summary.trim() : ""
        toast.info("主持人整理了人物关系草案", {
          description: summary
            ? `${summary}（请前往「人物关系板」审核采纳）`
            : "请前往「人物关系板」审核并决定是否合并到你的关系板。",
        })
        return
      }

      case "public_notes.updated": {
        void queryClient.invalidateQueries({
          queryKey: ["rooms", roomId, "notes"],
        })
        return
      }

      // 结构性变化：直接重拉快照，省得前端自己拼状态
      case "member.joined":
      case "member.left":
      case "member.updated":
      case "room.started":
      case "room.closed":
      case "room.reset":
      case "act.advanced":
        void refresh()
        return

      case "room.deleted":
        teardown()
        activeRoomId = null
        attempt = 0
        set({
          roomId: null,
          state: null,
          status: "deleted",
          error: "房间已被房主删除",
          connection: "offline",
          turnActive: false,
          streaming: [],
          lastSeq: 0,
        })
        return

      default:
        return
    }
  }

  /** 合并并发 refresh，避免一堆事件同时触发多次请求。 */
  const refresh = (): Promise<void> => {
    if (refreshPromise) return refreshPromise
    const roomId = activeRoomId
    if (!roomId) return Promise.resolve()
    refreshPromise = api
      .getRoom(roomId)
      .then((state) => {
        if (activeRoomId !== roomId) return
        set({ state, status: "ready", error: null })
      })
      .catch(() => {
        /* 拉不到就等下一次事件 / 重连 */
      })
      .finally(() => {
        refreshPromise = null
      })
    return refreshPromise
  }

  return {
    roomId: null,
    state: null,
    status: "idle",
    error: null,
    connection: "offline",
    turnActive: false,
    streaming: [],
    lastSeq: 0,

    open: (roomId) => {
      if (activeRoomId === roomId && get().status !== "idle") return
      teardown()
      activeRoomId = roomId
      attempt = 0
      set({
        roomId,
        state: null,
        status: "loading",
        error: null,
        connection: "connecting",
        turnActive: false,
        streaming: [],
        lastSeq: 0,
      })
      void bootstrap()
    },

    close: () => {
      teardown()
      activeRoomId = null
      attempt = 0
      set({
        roomId: null,
        state: null,
        status: "idle",
        error: null,
        connection: "offline",
        turnActive: false,
        streaming: [],
        lastSeq: 0,
      })
    },

    refresh,

    setTurnActive: (active) => set({ turnActive: active }),
  }
})
