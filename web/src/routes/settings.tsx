import { Settings2, ShieldAlert } from "lucide-react"
import { Link } from "react-router-dom"

import { EmptyState } from "@/components/common/states"
import { SettingsPanel } from "@/components/settings/settings-panel"
import { Button } from "@/components/ui/button"
import { useAuth } from "@/lib/auth"
import { useCurrentSession } from "@/lib/current-session"

/**
 * `/settings` 深链页面。
 *
 * 日常入口是图标栏上的按钮（在 AppShell 里以右侧抽屉打开）；这个页面是
 * 直接访问 URL 时的回退，内容与抽屉一致。
 */
export function SettingsRoute() {
  const { isAdmin } = useAuth()
  const sessionId = useCurrentSession()

  if (!isAdmin) {
    return (
      <div className="mx-auto w-full max-w-[860px] px-4 py-8 lg:px-8">
        <EmptyState
          className="mt-6"
          icon={ShieldAlert}
          title="需要管理员权限"
          description="模型配置只能由管理员修改。你的对局、笔记和存档不受影响，可以继续正常游玩。"
          action={
            <Button asChild variant="primary" size="sm">
              <Link to="/sessions">返回对局列表</Link>
            </Button>
          }
        />
      </div>
    )
  }

  return (
    <div className="mx-auto w-full max-w-[560px] px-4 py-8 lg:px-8">
      <header className="flex items-center gap-2 border-b border-border pb-4">
        <Settings2 className="size-4 text-muted-foreground" />
        <h1 className="text-h1 text-foreground">模型配置与系统设置</h1>
      </header>
      <div className="mt-5">
        <SettingsPanel sessionId={sessionId ?? undefined} />
      </div>
    </div>
  )
}
