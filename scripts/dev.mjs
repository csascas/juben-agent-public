#!/usr/bin/env node
/**
 * 网页版「开发模式」：FastAPI 后端（热重载）+ Vite 前端（热更新），
 * 并把前端的 /api 代理到后端端口。
 *
 *   pnpm dev                  # 后端 8000 + 前端 5173
 *   pnpm dev --port 8123      # 指定后端端口（前端代理自动跟着改）
 *   pnpm dev --front-port 5273
 *   pnpm dev --no-reload      # 关掉后端热重载
 *   pnpm dev --no-prefix      # 不实时打印两个进程的日志
 *
 * Ctrl+C 一次停掉前后端。
 */
import { spawn } from "node:child_process"
import { existsSync } from "node:fs"
import net from "node:net"
import path from "node:path"
import process from "node:process"

import { ROOT, checkPythonDeps, resolvePython } from "./py.mjs"

const args = process.argv.slice(2)
const options = {
  host: process.env.JUBEN_HOST ?? "127.0.0.1",
  port: Number(process.env.JUBEN_PORT ?? 8000),
  frontPort: Number(process.env.JUBEN_FRONT_PORT ?? 5173),
  reload: true,
  prefix: true,
}

for (let i = 0; i < args.length; i += 1) {
  const arg = args[i]
  if (arg === "--port") options.port = Number(args[++i])
  else if (arg === "--front-port") options.frontPort = Number(args[++i])
  else if (arg === "--host") options.host = args[++i]
  else if (arg === "--no-reload") options.reload = false
  else if (arg === "--no-prefix") options.prefix = false
  else if (arg === "-h" || arg === "--help") {
    console.log("用法：pnpm dev [--port 8000] [--front-port 5173] [--host 127.0.0.1] [--no-reload] [--no-prefix]")
    process.exit(0)
  }
}

const colors = { api: "\u001b[36m", web: "\u001b[35m", dim: "\u001b[2m", reset: "\u001b[0m" }
const paint = (text, color) =>
  process.stdout.isTTY ? `${color}${text}${colors.reset}` : text

function isPortFree(host, port) {
  return new Promise((resolve) => {
    const server = net.createServer()
    server.once("error", () => resolve(false))
    server.once("listening", () => server.close(() => resolve(true)))
    server.listen(port, host)
  })
}

async function pickPort(host, wanted) {
  for (let port = wanted; port < wanted + 20; port += 1) {
    if (await isPortFree(host, port)) {
      if (port !== wanted) console.log(paint(`[提示] ${wanted} 被占用，改用 ${port}`, colors.dim))
      return port
    }
  }
  console.error(`从 ${wanted} 起连续 20 个端口都被占用，请用 --port / --front-port 指定。`)
  process.exit(1)
}

function pipeWithPrefix(stream, tag, color) {
  if (!options.prefix) return
  let buffer = ""
  stream.setEncoding("utf8")
  stream.on("data", (chunk) => {
    buffer += chunk
    const lines = buffer.split("\n")
    buffer = lines.pop() ?? ""
    for (const line of lines) process.stdout.write(`${paint(`${tag}`, color)} ${line}\n`)
  })
  stream.on("end", () => {
    if (buffer) process.stdout.write(`${paint(`${tag}`, color)} ${buffer}\n`)
  })
}

const children = []
let shuttingDown = false

function killTree(child) {
  if (!child || child.exitCode !== null || child.signalCode !== null) return
  if (process.platform === "win32") {
    spawn("taskkill", ["/pid", String(child.pid), "/T", "/F"], { stdio: "ignore" })
    return
  }
  try {
    process.kill(-child.pid, "SIGTERM")
  } catch {
    try { child.kill("SIGTERM") } catch { /* 已经没了 */ }
  }
}

function shutdown(code = 0) {
  if (shuttingDown) return
  shuttingDown = true
  console.log(`\n${paint("[一键启动]", colors.dim)} 正在停止前端与后端……`)
  for (const child of children) killTree(child)
  setTimeout(() => {
    for (const child of children) killTree(child)
    process.exit(code)
  }, 600)
}

process.on("SIGINT", () => shutdown(0))
process.on("SIGTERM", () => shutdown(0))

async function waitForHealth(url, timeoutMs = 40_000) {
  const deadline = Date.now() + timeoutMs
  while (Date.now() < deadline) {
    try {
      const response = await fetch(url, { signal: AbortSignal.timeout(1500) })
      if (response.ok) return true
    } catch {
      /* 还没起来 */
    }
    await new Promise((resolve) => setTimeout(resolve, 250))
  }
  return false
}

checkPythonDeps()
const python = resolvePython()
console.log(paint(`[环境] python=${python}  node=${process.execPath}`, colors.dim))

const port = await pickPort(options.host, options.port)
const frontPort = await pickPort(options.host, options.frontPort)
const apiTarget = `http://${options.host}:${port}`

const viteBin = path.join(ROOT, "web", "node_modules", "vite", "bin", "vite.js")
if (!existsSync(viteBin)) {
  console.log(paint("[前端] 还没装依赖，先跑 pnpm --dir web install ……", colors.dim))
  const install = spawn("pnpm", ["--dir", "web", "install"], {
    cwd: ROOT,
    stdio: "inherit",
    shell: process.platform === "win32",
  })
  const code = await new Promise((resolve) => {
    install.on("error", (error) => {
      console.error(`[环境] 无法执行 pnpm：${error.message}`)
      resolve(1)
    })
    install.on("exit", resolve)
  })
  if (code !== 0) process.exit(code ?? 1)
}

const apiArgs = [
  "-m", "deepseek_app.server",
  "--host", options.host,
  "--port", String(port),
  "--project-root", ROOT,
  "--no-browser",
  "--no-port-fallback",
]
if (options.reload) apiArgs.push("--reload")

console.log(paint(`[后端] python -m deepseek_app.server --port ${port}  (热重载 ${options.reload ? "开" : "关"})`, colors.dim))
const api = spawn(python, apiArgs, {
  cwd: ROOT,
  stdio: ["ignore", "pipe", "pipe"],
  detached: process.platform !== "win32",
})
children.push(api)
pipeWithPrefix(api.stdout, "[后端]", colors.api)
pipeWithPrefix(api.stderr, "[后端]", colors.api)
api.on("exit", (code) => {
  if (!shuttingDown) {
    console.error(`[后端] 进程退出了（code=${code}），停止前端。`)
    shutdown(1)
  }
})

if (!(await waitForHealth(`${apiTarget}/api/v1/health`))) {
  console.error("[后端] 40 秒内没起来，请看上面的日志。")
  shutdown(1)
} else {
  console.log(paint(`[后端] 就绪 → ${apiTarget}  (接口文档 ${apiTarget}/docs)`, colors.api))
}

console.log(paint(`[前端] vite dev --port ${frontPort}  (/api → ${apiTarget})`, colors.dim))
const web = spawn(process.execPath, [viteBin, "--host", options.host, "--port", String(frontPort), "--strictPort"], {
  cwd: path.join(ROOT, "web"),
  env: { ...process.env, JUBEN_API_TARGET: apiTarget },
  stdio: ["ignore", "pipe", "pipe"],
  detached: process.platform !== "win32",
})
children.push(web)
pipeWithPrefix(web.stdout, "[前端]", colors.web)
pipeWithPrefix(web.stderr, "[前端]", colors.web)
web.on("exit", (code) => {
  if (!shuttingDown) {
    console.error(`[前端] 进程退出了（code=${code}），停止后端。`)
    shutdown(1)
  }
})

console.log(`
============================================================
  网页前端（热更新）: http://${options.host}:${frontPort}
  后端 API          : ${apiTarget}
  接口文档          : ${apiTarget}/docs
  前端 /api 已代理到后端，改代码即可，不用重启
  Ctrl+C 结束（前后端一起停）
============================================================
`)
