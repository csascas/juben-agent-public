import path from "node:path"
import { defineConfig } from "vite"
import react from "@vitejs/plugin-react"
import tailwindcss from "@tailwindcss/vite"

export default defineConfig({
  plugins: [react(), tailwindcss()],
  resolve: {
    alias: {
      "@": path.resolve(import.meta.dirname, "./src"),
    },
  },
  server: {
    host: "127.0.0.1",
    port: 5173,
    strictPort: false,
    proxy: Object.fromEntries(
      // 登录/退出页由后端直接托管，也要代理过来；否则 dev 模式下未登录会落到
      // SPA 的 404（Vite 只代理了 /api）。
      ["/api", "/login", "/logout"].map((path) => [
        path,
        {
          target: process.env.JUBEN_API_TARGET ?? "http://127.0.0.1:8000",
          changeOrigin: true,
        },
      ]),
    ),
  },
  build: {
    outDir: "dist",
    emptyOutDir: true,
    sourcemap: false,
  },
})
