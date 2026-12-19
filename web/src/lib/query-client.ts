import { QueryClient } from "@tanstack/react-query"

import { ApiError } from "./api"

/**
 * 全局唯一的 React Query 客户端。
 *
 * 抽到模块级，是为了让非 React 的代码（回合流 store）也能在流结束时
 * ``queryClient.invalidateQueries`` 刷新会话数据——即使当时页面已经卸载。
 */
export const queryClient = new QueryClient({
  defaultOptions: {
    queries: {
      staleTime: 15_000,
      refetchOnWindowFocus: false,
      retry: (failureCount, error) => {
        // 4xx 是业务结果，重试没有意义
        if (error instanceof ApiError && error.status < 500) return false
        return failureCount < 2
      },
    },
    mutations: { retry: false },
  },
})
