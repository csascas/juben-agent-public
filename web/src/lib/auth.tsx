import { Loader2, WifiOff } from "lucide-react"
import {
  createContext,
  useCallback,
  useContext,
  useEffect,
  useMemo,
  useState,
  type ReactNode,
} from "react"

import { Button } from "@/components/ui/button"
import { api, ApiError, setUnauthorizedHandler } from "./api"
import type { AuthUser } from "./api-types"

type AuthStatus = "loading" | "authenticated" | "unauthenticated" | "error"

interface AuthContextValue {
  user: AuthUser | null
  status: AuthStatus
  /** 管理员才能改模型配置（后端对 /config* 强制 admin） */
  isAdmin: boolean
  retry: () => void
  logout: () => Promise<void>
}

const AuthContext = createContext<AuthContextValue | null>(null)

/**
 * 整页跳到后端静态登录页。
 *
 * 登录页不是 SPA 路由（`GET /login` 由 FastAPI 直接返回 HTML），所以只能整页导航；
 * 带上 `next` 让登录成功后回到当前页面。
 */
function redirectToLogin(): void {
  const next = `${window.location.pathname}${window.location.search}`
  const target = next.startsWith("/login") ? "/" : next
  window.location.assign(`/login?next=${encodeURIComponent(target)}`)
}

export function AuthProvider({ children }: { children: ReactNode }) {
  const [user, setUser] = useState<AuthUser | null>(null)
  const [status, setStatus] = useState<AuthStatus>("loading")
  const [nonce, setNonce] = useState(0)

  // 任何接口返回 401 authentication_required 都会触发整页跳转
  useEffect(() => {
    setUnauthorizedHandler(redirectToLogin)
    return () => setUnauthorizedHandler(null)
  }, [])

  useEffect(() => {
    let cancelled = false
    setStatus("loading")
    api
      .authMe()
      .then((me) => {
        if (cancelled) return
        setUser(me)
        setStatus("authenticated")
      })
      .catch((error: unknown) => {
        if (cancelled) return
        setUser(null)
        if (error instanceof ApiError && error.code === "authentication_required") {
          // 全局处理器已经在跳转了，这里只负责显示过渡态
          setStatus("unauthenticated")
        } else {
          setStatus("error")
        }
      })
    return () => {
      cancelled = true
    }
  }, [nonce])

  const retry = useCallback(() => setNonce((value) => value + 1), [])

  const logout = useCallback(async () => {
    try {
      await api.authLogout()
    } catch {
      /* 接口失败也照样跳走，别把用户卡在已失效的会话里 */
    }
    window.location.assign("/login")
  }, [])

  const value = useMemo<AuthContextValue>(
    () => ({ user, status, isAdmin: user?.role === "admin", retry, logout }),
    [user, status, retry, logout],
  )

  if (status === "loading") return <AuthSplash label="正在校验登录状态…" />
  if (status === "unauthenticated") {
    return <AuthSplash label="登录已失效，正在跳转到登录页…" />
  }
  if (status === "error") return <AuthError onRetry={retry} />

  return <AuthContext.Provider value={value}>{children}</AuthContext.Provider>
}

export function useAuth(): AuthContextValue {
  const context = useContext(AuthContext)
  if (!context) {
    throw new Error("useAuth 必须在 AuthProvider 内使用")
  }
  return context
}

function AuthSplash({ label }: { label: string }) {
  return (
    <div className="grid min-h-screen place-items-center bg-background px-6">
      <div className="flex items-center gap-2.5 text-body text-muted-foreground">
        <Loader2 className="size-4 animate-spin" />
        {label}
      </div>
    </div>
  )
}

function AuthError({ onRetry }: { onRetry: () => void }) {
  return (
    <div className="grid min-h-screen place-items-center bg-background px-6">
      <div className="w-full max-w-sm rounded-card border border-border bg-card p-6 text-center">
        <WifiOff className="mx-auto size-5 text-danger" />
        <h1 className="mt-3 text-h2 text-foreground">无法连接本地后端</h1>
        <p className="mt-1 text-caption text-muted-foreground">
          请确认服务已启动（默认 http://127.0.0.1:8000），然后重试。
        </p>
        <Button variant="primary" size="sm" className="mt-4" onClick={onRetry}>
          重试
        </Button>
      </div>
    </div>
  )
}
