import { useEffect, useState } from "react"
import { Link } from "react-router-dom"

import { Banner } from "@/components/common/banner"
import { Button } from "@/components/ui/button"
import { useHealth } from "@/lib/queries"

/** 顶栏上方的全局横幅：断线 / 未配置模型 / Key 失效或余额不足。 */
export function SystemBanners() {
  const health = useHealth()
  const [dismissed, setDismissed] = useState(false)

  const apiStatus = health.data?.api_status
  const checkedAt = health.data?.api_checked_at ?? 0

  useEffect(() => {
    setDismissed(false)
  }, [apiStatus, checkedAt])

  if (health.isPending) return null

  if (health.isError) {
    return (
      <Banner
        tone="danger"
        action={
          <Button
            variant="ghost"
            size="sm"
            className="h-7 text-current"
            onClick={() => void health.refetch()}
          >
            立即重试
          </Button>
        }
      >
        连接已断开，正在尝试重新连接本地后端…
      </Banner>
    )
  }

  if (!health.data?.api_configured && !dismissed) {
    return (
      <Banner
        tone="warning"
        onDismiss={() => setDismissed(true)}
        action={
          <Button asChild variant="ghost" size="sm" className="h-7 text-current">
            <Link to="/settings">去设置</Link>
          </Button>
        }
      >
        尚未配置模型 API，对话功能暂不可用。
      </Banner>
    )
  }

  if (
    (apiStatus === "auth_error" ||
      apiStatus === "quota_error" ||
      apiStatus === "error") &&
    !dismissed
  ) {
    const fallbackMessage =
      apiStatus === "auth_error"
        ? "API Key 无效或已失效，请在「设置」中检查并更新 API Key。"
        : apiStatus === "quota_error"
          ? "模型账号余额或额度不足，请充值或更换可用 API Key。"
          : "模型接口连接异常，请到「设置」测试或检查配置。"
    return (
      <Banner
        tone="danger"
        onDismiss={() => setDismissed(true)}
        action={
          <Button asChild variant="ghost" size="sm" className="h-7 text-current">
            <Link to="/settings">去设置</Link>
          </Button>
        }
      >
        {health.data?.api_error_message || fallbackMessage}
      </Banner>
    )
  }

  return null
}
