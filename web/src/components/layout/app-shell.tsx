import { useEffect, useState } from "react"
import { Outlet, useMatch } from "react-router-dom"

import { IconRail } from "@/components/layout/icon-rail"
import { InfoPanel, InfoPanelBody } from "@/components/layout/info-panel"
import { SystemBanners } from "@/components/layout/system-banners"
import { TopBar } from "@/components/layout/top-bar"
import { SettingsPanel } from "@/components/settings/settings-panel"
import { Dialog, DialogContent, DialogTitle } from "@/components/ui/dialog"
import { Sheet } from "@/components/ui/sheet"
import { TooltipProvider } from "@/components/ui/tooltip"
import { useAuth } from "@/lib/auth"
import { useCollapsed } from "@/lib/collapse"
import { setCurrentSession, useCurrentSession } from "@/lib/current-session"

/**
 * 全局外壳：左侧 72px 图标栏 + 顶栏 + 主内容 +（仅聊天页按需显示的）右侧对局速览面板。
 *
 * 导航结构固定（图标栏不随路由增减）；对局上下文用「记住的当前对局」兜底，
 * 所以在 /settings、/sessions 这类没有 sid 的页面上也不会跳。
 */
export function AppShell() {
  const sessionMatch = useMatch("/sessions/:sid/*")
  const hostMatch = useMatch("/sessions/:sid/host")
  const discussMatch = useMatch("/sessions/:sid/discuss")
  const roomMatch = useMatch("/rooms/:roomId/*")
  const urlSid = sessionMatch?.params.sid
  const roomId = roomMatch?.params.roomId
  const rememberedSid = useCurrentSession()
  const { isAdmin } = useAuth()
  const [drawerOpen, setDrawerOpen] = useState(false)
  const [mobileInfoOpen, setMobileInfoOpen] = useState(false)
  const { open: infoOpen, toggle: toggleInfo } = useCollapsed(
    "info-panel",
    true,
  )
  const [settingsOpen, setSettingsOpen] = useState(false)

  useEffect(() => {
    if (urlSid) setCurrentSession(urlSid)
  }, [urlSid])

  const sid = urlSid ?? (roomId ? undefined : rememberedSid) ?? undefined
  // 右侧对局速览仅在「玩家与主持人」「玩家讨论区」显示，避免挤压线索、笔记、关系板等工作区
  const inChatPage = Boolean(hostMatch || discussMatch)
  const openSettings = () => setSettingsOpen(true)

  useEffect(() => {
    if (!inChatPage && mobileInfoOpen) {
      setMobileInfoOpen(false)
    }
  }, [inChatPage, mobileInfoOpen])

  const handleToggleInfo = () => {
    if (typeof window !== "undefined" && window.innerWidth < 1280) {
      setMobileInfoOpen((prev) => !prev)
    } else {
      toggleInfo()
    }
  }

  return (
    <TooltipProvider delayDuration={300}>
      <div className="flex h-full min-h-0 bg-background">
        <div className="hidden lg:flex">
          <IconRail sid={sid} roomId={roomId} onOpenSettings={openSettings} />
        </div>

        <Dialog open={drawerOpen} onOpenChange={setDrawerOpen}>
          <DialogContent
            showClose={false}
            className="top-0 left-0 h-full max-h-none w-[72px] max-w-none translate-x-0 translate-y-0 gap-0 rounded-none border-y-0 border-l-0 bg-sidebar p-0 lg:hidden"
          >
            <DialogTitle className="sr-only">导航</DialogTitle>
            <IconRail
              sid={sid}
              roomId={roomId}
              onOpenSettings={() => {
                setDrawerOpen(false)
                openSettings()
              }}
            />
          </DialogContent>
        </Dialog>

        <div className="flex min-w-0 flex-1 flex-col">
          <SystemBanners />
          <TopBar
            sid={sid}
            roomId={roomId}
            onOpenMenu={() => setDrawerOpen(true)}
            showInfoToggle={inChatPage}
            infoOpen={infoOpen}
            onToggleInfo={handleToggleInfo}
          />
          <div className="flex min-h-0 flex-1">
            <main className="min-h-0 flex-1 overflow-y-auto">
              <Outlet />
            </main>
            {inChatPage && infoOpen ? <InfoPanel sid={sid} /> : null}
          </div>
        </div>

        {/* 窄屏（< xl）通过右侧抽屉打开同一份对局速览 */}
        {inChatPage ? (
          <Sheet
            open={mobileInfoOpen}
            onOpenChange={setMobileInfoOpen}
            title="对局速览"
            description="点击章节跳到该章第一条对话，点右侧图标直达已知线索。"
          >
            <div className="-mx-6 -my-5 flex h-full min-h-[360px] flex-col">
              <InfoPanelBody
                sid={sid}
                onActionDone={() => setMobileInfoOpen(false)}
              />
            </div>
          </Sheet>
        ) : null}

        {isAdmin ? (
          <Sheet
            open={settingsOpen}
            onOpenChange={setSettingsOpen}
            title="模型配置与系统设置"
            description="改完保存立即生效，不需要重启后端。"
          >
            <SettingsPanel sessionId={sid} roomId={roomId} />
          </Sheet>
        ) : null}
      </div>
    </TooltipProvider>
  )
}
