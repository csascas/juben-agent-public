import { Compass } from "lucide-react"
import { Link, useLocation } from "react-router-dom"

import { EmptyState } from "@/components/common/states"
import { Button } from "@/components/ui/button"

export function NotFoundRoute() {
  const location = useLocation()
  return (
    <div className="mx-auto w-full max-w-[720px] px-4 py-16 lg:px-8">
      <EmptyState
        icon={Compass}
        title="页面不存在"
        description={`没有找到 ${location.pathname}，可能是链接过期或会话被删除了。`}
        action={
          <Button asChild variant="primary" size="sm">
            <Link to="/sessions">回到对局列表</Link>
          </Button>
        }
      />
    </div>
  )
}
