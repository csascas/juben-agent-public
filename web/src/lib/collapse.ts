import { useCallback, useState } from "react"

const PREFIX = "juben-collapsed-"

/**
 * 可折叠区域的开关状态，记在浏览器本地。
 *
 * 用于「顶栏 / 页面标题栏向上折叠」这类阅读体验优化：折叠后只剩一条细栏，
 * 刷新、切页都保持用户的选择。
 */
export function useCollapsed(key: string, defaultOpen = true) {
  const storageKey = `${PREFIX}${key}`

  const [open, setOpen] = useState(() => {
    if (typeof window === "undefined") return defaultOpen
    try {
      const stored = window.localStorage.getItem(storageKey)
      if (stored === "1") return false
      if (stored === "0") return true
    } catch {
      /* localStorage 不可用时用默认值 */
    }
    return defaultOpen
  })

  const toggle = useCallback(() => {
    setOpen((prev) => {
      const next = !prev
      try {
        window.localStorage.setItem(storageKey, next ? "0" : "1")
      } catch {
        /* 忽略写入失败 */
      }
      return next
    })
  }, [storageKey])

  return { open, toggle }
}
