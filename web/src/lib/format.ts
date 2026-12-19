export function formatDateTime(epochSeconds: number | null | undefined): string {
  if (!epochSeconds) return "—"
  const date = new Date(epochSeconds * 1000)
  if (Number.isNaN(date.getTime())) return "—"
  const pad = (n: number) => String(n).padStart(2, "0")
  return `${date.getFullYear()}-${pad(date.getMonth() + 1)}-${pad(date.getDate())} ${pad(
    date.getHours(),
  )}:${pad(date.getMinutes())}`
}

export function formatRelative(epochSeconds: number | null | undefined): string {
  if (!epochSeconds) return "—"
  const diff = Date.now() / 1000 - epochSeconds
  if (diff < 60) return "刚刚"
  if (diff < 3600) return `${Math.floor(diff / 60)} 分钟前`
  if (diff < 86400) return `${Math.floor(diff / 3600)} 小时前`
  if (diff < 86400 * 7) return `${Math.floor(diff / 86400)} 天前`
  return formatDateTime(epochSeconds)
}

export function formatClock(epochSeconds: number | null | undefined): string {
  if (!epochSeconds) return ""
  const date = new Date(epochSeconds * 1000)
  if (Number.isNaN(date.getTime())) return ""
  const pad = (n: number) => String(n).padStart(2, "0")
  return `${pad(date.getHours())}:${pad(date.getMinutes())}`
}
