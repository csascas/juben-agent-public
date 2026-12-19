import { useCallback, useMemo } from "react"

import type { ChatMessage } from "./api-types"
import type { ErrorCopy } from "./queries"
import {
  useTurnStore,
  useTurnTrack,
  type StreamingBubble,
  type TurnStatus,
} from "./turn-store"

export type { StreamingBubble, TurnStatus, TurnTrack } from "./turn-store"
export { mergeMessages, messageKey } from "./turn-store"

export interface UseTurnStreamResult {
  status: TurnStatus
  error: ErrorCopy | null
  /** 本次流里新写入的消息（与后端会话数据按时间戳去重后追加） */
  liveMessages: ChatMessage[]
  /** 正在逐字生成的气泡，按 role 分组 */
  streaming: StreamingBubble[]
  /** 最近一次章节推进到第几章 */
  advancedTo: number | null
  clearAdvanced: () => void
  send: (path: string, body: unknown) => Promise<void>
  cancel: () => void
  reset: () => void
}

/**
 * 消费后端 SSE 回合接口的 hook。
 *
 * 真正的状态在模块级 store（``turn-store.ts``）里，所以切走再切回来，
 * 正在进行的流不会丢、也不会「回到开局」。这个 hook 只是把它绑到 sid 上。
 */
export function useTurnStream(sid: string): UseTurnStreamResult {
  const track = useTurnTrack(sid)
  const sendToStore = useTurnStore((state) => state.send)
  const cancelInStore = useTurnStore((state) => state.cancel)
  const resetInStore = useTurnStore((state) => state.reset)

  const streaming = useMemo(() => Object.values(track.streams), [track.streams])

  const send = useCallback(
    (path: string, body: unknown) => sendToStore(sid, path, body),
    [sendToStore, sid],
  )
  const cancel = useCallback(() => cancelInStore(sid), [cancelInStore, sid])
  const reset = useCallback(() => resetInStore(sid), [resetInStore, sid])
  const clearAdvanced = useCallback(
    () => useTurnStore.getState().clearAdvanced(sid),
    [sid],
  )

  return {
    status: track.status,
    error: track.error,
    liveMessages: track.liveMessages,
    streaming,
    advancedTo: track.advancedTo,
    clearAdvanced,
    send,
    cancel,
    reset,
  }
}
