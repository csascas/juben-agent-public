#!/usr/bin/env node
/**
 * 网页版「日常启动」：确保前端已构建，然后**一个进程**同时提供 API 与网页。
 *
 *   pnpm start                 # 默认 127.0.0.1:8000，自动打开浏览器
 *   pnpm start --port 8123
 *   pnpm start --rebuild       # 强制重新构建前端再启动
 *   pnpm start --no-browser
 *   pnpm start --host 0.0.0.0  # 局域网可访问（注意别把含 Key 的设置页暴露出去）
 *
 * 改代码时请用 pnpm dev（前后端热更新）。
 */
import { spawn } from "node:child_process"
import { existsSync, readdirSync, statSync } from "node:fs"
import path from "node:path"
import process from "node:process"

import { ROOT, checkPythonDeps, resolvePython } from "./py.mjs"

const options = {
  host: process.env.JUBEN_HOST ?? "127.0.0.1",
  port: Number(process.env.JUBEN_PORT ?? 8000),
  rebuild: false,
  openBrowser: true,
}

const args = process.argv.slice(2)
for (let i = 0; i < args.length; i += 1) {
  const arg = args[i]
  if (arg === "--port") options.port = Number(args[++i])
  else if (arg === "--host") options.host = args[++i]
  else if (arg === "--rebuild") options.rebuild = true
  else if (arg === "--no-browser") options.openBrowser = false
  else if (arg === "-h" || arg === "--help") {
    console.log("用法：pnpm start [--port 8000] [--host 127.0.0.1] [--rebuild] [--no-browser]")
    process.exit(0)
  }
}

checkPythonDeps()
const python = resolvePython()

function run(command, commandArgs, extra = {}) {
  return new Promise((resolve) => {
    const child = spawn(command, commandArgs, {
      cwd: ROOT,
      stdio: "inherit",
      // Windows 的 pnpm 是 pnpm.cmd，Node 不通过 shell 时无法直接找到它。
      shell: process.platform === "win32",
      ...extra,
    })
    child.on("error", (error) => {
      console.error(`[环境] 无法执行 ${command}：${error.message}`)
      resolve(1)
    })
    child.on("exit", (code) => resolve(code ?? 1))
  })
}

/** 目录树下最新的修改时间；目录不存在返回 0。 */
function newestMtime(target) {
  if (!existsSync(target)) return 0
  const stat = statSync(target)
  if (!stat.isDirectory()) return stat.mtimeMs
  let newest = 0
  for (const name of readdirSync(target)) {
    if (name === "node_modules") continue
    const child = newestMtime(path.join(target, name))
    if (child > newest) newest = child
  }
  return newest
}

/**
 * 前端是否需要重新构建。
 *
 * 只看「dist 在不在」是不够的：改完 web/src 直接 pnpm start 会继续吃旧产物，
 * 界面看着像「改了没生效」。这里改成对比 src 与 dist 的修改时间，源更新就重建。
 */
function isFrontendStale(distIndex) {
  if (!existsSync(distIndex)) return true
  const builtAt = statSync(distIndex).mtimeMs
  const sources = [
    path.join(ROOT, "web", "src"),
    path.join(ROOT, "web", "index.html"),
    path.join(ROOT, "web", "vite.config.ts"),
    path.join(ROOT, "web", "package.json"),
  ]
  return sources.some((entry) => newestMtime(entry) > builtAt)
}

const distIndex = path.join(ROOT, "web", "dist", "index.html")
if (options.rebuild || isFrontendStale(distIndex)) {
  const viteBin = path.join(ROOT, "web", "node_modules", "vite", "bin", "vite.js")
  if (!existsSync(viteBin)) {
    console.log("[前端] 还没装依赖，先跑 pnpm --dir web install ……")
    const installCode = await run("pnpm", ["--dir", "web", "install"])
    if (installCode !== 0) process.exit(installCode)
  }
  console.log("[前端] 构建产物 → web/dist")
  const buildCode = await run("pnpm", ["--dir", "web", "build"])
  if (buildCode !== 0) process.exit(buildCode)
}

const serverArgs = [
  "-m", "deepseek_app.server",
  "--host", options.host,
  "--port", String(options.port),
  "--project-root", ROOT,
]
if (!options.openBrowser) serverArgs.push("--no-browser")

console.log(`[启动] http://${options.host}:${options.port}  （网页 + API 同一个进程）`)
const child = spawn(python, serverArgs, {
  cwd: ROOT,
  stdio: "inherit",
  // Windows 才需要 shell（python 可能是 python.exe / PATH 里的命令）；
  // 其余平台直接 exec，既避开 Node 的 DEP0190，也不会被带空格的路径拆坏参数。
  shell: process.platform === "win32",
})
for (const signal of ["SIGINT", "SIGTERM"]) {
  process.on(signal, () => child.kill(signal))
}
child.on("error", (error) => {
  console.error(`[环境] 启动失败：${error.message}`)
  process.exit(1)
})
child.on("exit", (code, signal) => process.exit(signal ? 0 : code ?? 0))
