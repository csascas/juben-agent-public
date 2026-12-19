import { toast } from "sonner"
import { create } from "zustand"

import { streamTurn } from "./api"
import type { ChatMessage, SessionState, TurnStreamEvent } from "./api-types"
import { queryClient } from "./query-client"
import { describeTurnError, type ErrorCopy } from "./queries"

export type TurnStatus = "idle" | "streaming"

export interface StreamingBubble {
  /** 讨论记录里的 role 语义，如 host / player3 */
  role: string
  text: string
  /** 仅讨论区：正在发言的 AI 玩家 */
  playerId?: number
  name?: string
  /** 已经收到 begin 但还没有任何 token */
  waiting: boolean
}

export interface TurnTrack {
  status: TurnStatus
  error: ErrorCopy | null
  /** 本次流里新写入的消息（与后端会话数据按时间戳去重后追加） */
  liveMessages: ChatMessage[]
  /** 正在逐字生成的气泡，按 role 分组 */
  streams: Record<string, StreamingBubble>
  /** 最近一次章节推进到第几章（host 回合用） */
  advancedTo: number | null
}

const EMPTY_TRACK: TurnTrack = {
  status: "idle",
  error: null,
  liveMessages: [],
  streams: {},
  advancedTo: null,
}

interface TurnStore {
  /** 按 session_id 分组的回合状态；放在模块级，切页 / 卸载组件都不会丢 */
  tracks: Record<string, TurnTrack>
  controllers: Record<string, AbortController>
  send: (sid: string, path: string, body: unknown) => Promise<void>
  cancel: (sid: string) => void
  reset: (sid: string) => void
  clearAdvanced: (sid: string) => void
  dropSession: (sid: string) => void
}

/**
 * 回合流的全局状态。
 *
 * 为什么不能放在组件里：用户点「开场」后如果切到别的页面，组件卸载会把
 * 本地 state 一起带走，流还挂在后台、界面却「回到开局」。放到模块级 store
 * 后，流继续跑、状态保留，切回来直接续上；流结束时用模块级 queryClient
 * 失效整个会话树。
 */
export const useTurnStore = create<TurnStore>()((set, get) => {
  const patch = (sid: string, updater: (track: TurnTrack) => TurnTrack) =>
    set((state) => ({
      tracks: {
        ...state.tracks,
        [sid]: updater(state.tracks[sid] ?? EMPTY_TRACK),
      },
    }))

  const settle = (sid: string) =>
    set((state) => {
      const controllers = { ...state.controllers }
      delete controllers[sid]
      const track = state.tracks[sid] ?? EMPTY_TRACK
      return {
        controllers,
        tracks: {
          ...state.tracks,
          [sid]: { ...track, status: "idle" as const, streams: {} },
        },
      }
    })

  return {
    tracks: {},
    controllers: {},

    send: async (sid, path, body) => {
      if (get().controllers[sid]) return // 上一回合还在跑
      const controller = new AbortController()
      set((state) => ({
        controllers: { ...state.controllers, [sid]: controller },
        tracks: {
          ...state.tracks,
          [sid]: {
            ...(state.tracks[sid] ?? EMPTY_TRACK),
            status: "streaming",
            error: null,
          },
        },
      }))

      const handle = (event: TurnStreamEvent) => {
        switch (event.type) {
          case "message": {
            const { type: _type, ...message } = event
            patch(sid, (track) => {
              const streams = { ...track.streams }
              delete streams[message.role]
              return {
                ...track,
                liveMessages: [...track.liveMessages, message],
                streams,
              }
            })
            break
          }
          case "begin": {
            const actor = (event as { actor?: unknown }).actor
            const isHost = actor === "host" || event.player_id === undefined
            const role = isHost ? "host" : `player${event.player_id}`
            patch(sid, (track) => ({
              ...track,
              streams: {
                ...track.streams,
                [role]: {
                  role,
                  text: "",
                  playerId: isHost ? undefined : event.player_id,
                  name: isHost ? undefined : event.name,
                  waiting: true,
                },
              },
            }))
            break
          }
          case "token": {
            const role = event.player_id ? `player${event.player_id}` : "host"
            patch(sid, (track) => {
              const current = track.streams[role]
              return {
                ...track,
                streams: {
                  ...track.streams,
                  [role]: {
                    role,
                    playerId: event.player_id ?? current?.playerId,
                    name: current?.name,
                    text: (current?.text ?? "") + event.text,
                    waiting: false,
                  },
                },
              }
            })
            break
          }
          case "act_advanced": {
            patch(sid, (track) => ({ ...track, advancedTo: event.current_act }))
            queryClient.setQueryData<SessionState>(
              ["sessions", sid],
              (prev) =>
                prev
                  ? {
                      ...prev,
                      current_act: event.current_act,
                      hint_level: event.hint_level,
                    }
                  : prev,
            )
            break
          }
          case "relation_suggestion": {
            void queryClient.invalidateQueries({
              queryKey: ["sessions", sid, "relation-board", "suggestions"],
            })
            const summary = event.summary?.trim()
            toast.info("主持人整理了人物关系草案", {
              description: summary
                ? `${summary}（请前往「人物关系板」审核采纳）`
                : "请前往「人物关系板」审核并决定是否合并到画布。",
            })
            break
          }
          case "notes_changed": {
            void queryClient.invalidateQueries({
              queryKey: ["sessions", sid, "notes"],
            })
            break
          }
          case "error": {
            patch(sid, (track) => ({
              ...track,
              error: describeTurnError(event.code, event.message),
              streams: {},
            }))
            void queryClient.invalidateQueries({ queryKey: ["health"] })
            void queryClient.invalidateQueries({ queryKey: ["config", "status"] })
            break
          }
          case "done": {
            if (event.advanced) {
              patch(sid, (track) => ({ ...track, advancedTo: event.current_act }))
            }
            if (typeof event.hint_level === "number") {
              const nextHint = event.hint_level
              const nextAct = event.current_act
              queryClient.setQueryData<SessionState>(
                ["sessions", sid],
                (prev) =>
                  prev
                    ? {
                        ...prev,
                        current_act: nextAct,
                        hint_level: nextHint,
                      }
                    : prev,
              )
            }
            void queryClient.invalidateQueries({ queryKey: ["health"] })
            void queryClient.invalidateQueries({ queryKey: ["config", "status"] })
            break
          }
        }
      }

      try {
        await streamTurn(path, body, { signal: controller.signal, onEvent: handle })
      } catch (cause) {
        if (!controller.signal.aborted) {
          patch(sid, (track) => ({
            ...track,
            error: describeTurnError("network_error", describeNetworkMessage(cause)),
          }))
        }
      } finally {
        settle(sid)
        // 回合会写讨论记录、可能推进章节并解锁线索 → 整个会话树全部重取
        void queryClient.invalidateQueries({ queryKey: ["sessions", sid] })
      }
    },

    cancel: (sid) => {
      get().controllers[sid]?.abort()
      settle(sid)
    },

    reset: (sid) =>
      set((state) => ({ tracks: { ...state.tracks, [sid]: EMPTY_TRACK } })),

    clearAdvanced: (sid) =>
      set((state) => {
        const track = state.tracks[sid]
        if (!track) return state
        return { tracks: { ...state.tracks, [sid]: { ...track, advancedTo: null } } }
      }),

    dropSession: (sid) =>
      set((state) => {
        const tracks = { ...state.tracks }
        delete tracks[sid]
        return { tracks }
      }),
  }
})

/** 订阅某个会话的回合状态；没有记录时返回稳定的空状态。 */
export function useTurnTrack(sid: string | undefined): TurnTrack {
  return useTurnStore((state) => (sid ? state.tracks[sid] : undefined)) ?? EMPTY_TRACK
}

const messageKey = (message: ChatMessage) =>
  `${message.role}|${message.timestamp}|${message.content}`

/**
 * 把后端返回的历史消息和本次流里新写入的消息合并去重。
 *
 * 后端在流里发的 message 事件带的就是落库后的真实时间戳，
 * 所以刷新拿到同一批数据后，按 role+timestamp+content 去重即可稳定。
 */
export function mergeMessages(
  serverMessages: ChatMessage[],
  liveMessages: ChatMessage[],
): ChatMessage[] {
  if (liveMessages.length === 0) return serverMessages
  const seen = new Set(serverMessages.map(messageKey))
  const extra = liveMessages.filter((message) => !seen.has(messageKey(message)))
  if (extra.length === 0) return serverMessages
  return [...serverMessages, ...extra].sort((a, b) => a.timestamp - b.timestamp)
}

function describeNetworkMessage(cause: unknown): string {
  if (cause instanceof Error && cause.message) return cause.message
  return "流式连接中断，请重试。"
}

export { messageKey }
