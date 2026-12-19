import { useSyncExternalStore } from "react"

const STORAGE_KEY = "juben-current-session"

let listeners = new Set<() => void>()
let current: string | null = read()

function read(): string | null {
  if (typeof window === "undefined") return null
  try {
    return window.localStorage.getItem(STORAGE_KEY)
  } catch {
    return null
  }
}

function emit() {
  for (const listener of listeners) listener()
}

function subscribe(listener: () => void): () => void {
  listeners.add(listener)
  return () => {
    listeners.delete(listener)
  }
}

/** 记住最近进入的对局，让侧栏在没有 sid 的页面上也保持稳定。 */
export function setCurrentSession(sid: string | null | undefined): void {
  if (!sid || sid === current) return
  current = sid
  try {
    window.localStorage.setItem(STORAGE_KEY, sid)
  } catch {
    /* localStorage 不可用时忽略 */
  }
  emit()
}

export function clearCurrentSession(): void {
  if (current === null) return
  current = null
  try {
    window.localStorage.removeItem(STORAGE_KEY)
  } catch {
    /* 忽略写入失败 */
  }
  emit()
}

/** 某个对局被删除时调用：只有它正是「当前对局」才清掉记忆。 */
export function forgetSession(sid: string | null | undefined): void {
  if (!sid || sid !== current) return
  clearCurrentSession()
}

export function useCurrentSession(): string | null {
  return useSyncExternalStore(subscribe, () => current, () => null)
}
