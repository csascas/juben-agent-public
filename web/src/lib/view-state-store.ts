import { create } from "zustand"

export type ChatTabKind = "host" | "discuss"

export interface ChatViewState {
  windowStart: number
  windowEnd: number
  scrollTop: number
  isAtBottom: boolean
  lastTotal: number
  lastAct: number
}

export interface ClueChapterViewState {
  pageIndex: number
  scrollByPage: Record<number, number>
}

export interface ChapterJumpRequest {
  sid: string
  act: number
  nonce: number
}

interface ViewStateStore {
  chatViews: Record<string, ChatViewState>
  clueViews: Record<string, ClueChapterViewState>
  lastChatTabBySession: Record<string, ChatTabKind>
  lastClueActBySession: Record<string, number>
  pendingJump: ChapterJumpRequest | null

  setChatView: (key: string, next: ChatViewState) => void
  clearChatView: (key: string) => void

  setCluePage: (key: string, pageIndex: number) => void
  setClueScroll: (key: string, pageIndex: number, scrollTop: number) => void

  setLastChatTab: (sid: string, tab: ChatTabKind) => void
  setLastClueAct: (sid: string, act: number) => void

  requestChapterJump: (sid: string, act: number) => void
  clearChapterJump: (nonce?: number) => void
}

let jumpNonce = 0

export const useViewStateStore = create<ViewStateStore>()((set) => ({
  chatViews: {},
  clueViews: {},
  lastChatTabBySession: {},
  lastClueActBySession: {},
  pendingJump: null,

  setChatView: (key, next) =>
    set((state) => ({
      chatViews: { ...state.chatViews, [key]: next },
    })),

  clearChatView: (key) =>
    set((state) => {
      if (!(key in state.chatViews)) return state
      const chatViews = { ...state.chatViews }
      delete chatViews[key]
      return { chatViews }
    }),

  setCluePage: (key, pageIndex) =>
    set((state) => {
      const prev = state.clueViews[key] ?? { pageIndex: 0, scrollByPage: {} }
      if (prev.pageIndex === pageIndex) return state
      return {
        clueViews: {
          ...state.clueViews,
          [key]: { ...prev, pageIndex },
        },
      }
    }),

  setClueScroll: (key, pageIndex, scrollTop) =>
    set((state) => {
      const prev = state.clueViews[key] ?? { pageIndex, scrollByPage: {} }
      if (prev.scrollByPage[pageIndex] === scrollTop) return state
      return {
        clueViews: {
          ...state.clueViews,
          [key]: {
            ...prev,
            scrollByPage: { ...prev.scrollByPage, [pageIndex]: scrollTop },
          },
        },
      }
    }),

  setLastChatTab: (sid, tab) =>
    set((state) => {
      if (!sid || state.lastChatTabBySession[sid] === tab) return state
      return {
        lastChatTabBySession: { ...state.lastChatTabBySession, [sid]: tab },
      }
    }),

  setLastClueAct: (sid, act) =>
    set((state) => {
      if (!sid || state.lastClueActBySession[sid] === act) return state
      return {
        lastClueActBySession: { ...state.lastClueActBySession, [sid]: act },
      }
    }),

  requestChapterJump: (sid, act) => {
    jumpNonce += 1
    set({ pendingJump: { sid, act, nonce: jumpNonce } })
  },

  clearChapterJump: (nonce) =>
    set((state) => {
      if (!state.pendingJump) return state
      if (nonce !== undefined && state.pendingJump.nonce !== nonce) return state
      return { pendingJump: null }
    }),
}))

export function sessionChatViewKey(sid: string, tab: ChatTabKind): string {
  return `session:${sid}:${tab}`
}

export function roomChatViewKey(roomId: string): string {
  return `room:${roomId}:chat`
}

export function sessionClueViewKey(sid: string, act: number): string {
  return `session:${sid}:clue:${act}`
}

export function roomClueViewKey(roomId: string, act: number): string {
  return `room:${roomId}:clue:${act}`
}
