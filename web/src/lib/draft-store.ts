import { useCallback } from "react"
import { create } from "zustand"

interface DraftStore {
  drafts: Record<string, string>
  setValue: (key: string, value: string) => void
  clear: (key: string) => void
}

export const sessionDraftKey = (
  sid: string,
  area: "discuss" | "host",
): string => `session:${sid}:${area}`

export const roomChatDraftKey = (roomId: string, username: string): string =>
  `room:${roomId}:${username}:chat`

export const useDraftStore = create<DraftStore>()((set) => ({
  drafts: {},

  setValue: (key, value) =>
    set((state) => {
      if (state.drafts[key] === value) return state
      const drafts = { ...state.drafts }
      if (value) drafts[key] = value
      else delete drafts[key]
      return { drafts }
    }),

  clear: (key) =>
    set((state) => {
      if (!(key in state.drafts)) return state
      const drafts = { ...state.drafts }
      delete drafts[key]
      return { drafts }
    }),
}))

/** 只保存在当前页面的模块级内存中，页面卸载或切换 Tab 后仍可恢复。 */
export function useDraft(key: string) {
  const value = useDraftStore((state) => state.drafts[key] ?? "")
  const setValueInStore = useDraftStore((state) => state.setValue)
  const clearInStore = useDraftStore((state) => state.clear)
  const setValue = useCallback(
    (next: string) => setValueInStore(key, next),
    [key, setValueInStore],
  )
  const clear = useCallback(() => clearInStore(key), [clearInStore, key])
  return { value, setValue, clear }
}
