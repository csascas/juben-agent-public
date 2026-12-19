#!/usr/bin/env node
/**
 * 找 Python 并运行它。
 *
 * 优先用项目里的 .venv（WSL/Linux 是 .venv/bin/python，Windows 是
 * .venv\Scripts\python.exe），找不到再退回 python3 / python。
 * 可用环境变量 JUBEN_PYTHON 强制指定。
 *
 * 直接调用：node scripts/py.mjs -m deepseek_app.server --no-browser
 */
import { spawn, spawnSync } from "node:child_process"
import { existsSync } from "node:fs"
import path from "node:path"
import process from "node:process"
import { fileURLToPath } from "node:url"

export const ROOT = path.resolve(path.dirname(fileURLToPath(import.meta.url)), "..")

export function resolvePython() {
  if (process.env.JUBEN_PYTHON) return process.env.JUBEN_PYTHON
  const candidates = [
    path.join(ROOT, ".venv", "bin", "python"),
    path.join(ROOT, ".venv", "bin", "python3"),
    path.join(ROOT, ".venv", "Scripts", "python.exe"),
  ]
  return candidates.find((candidate) => existsSync(candidate))
    ?? (process.platform === "win32" ? "python" : "python3")
}

export function checkPythonDeps(python = resolvePython()) {
  const probe = spawnSync(python, ["-c", "import fastapi, uvicorn, openai"], {
    cwd: ROOT,
    stdio: "ignore",
  })
  if (probe.status !== 0) {
    console.error(`[环境] 这个 Python 缺少依赖：${python}`)
    console.error(`       先执行：${python} -m pip install -r requirements.txt`)
    process.exit(1)
  }
}

/** 以「继承 stdio」的方式跑 Python，返回值就是子进程。 */
export function spawnPython(args, options = {}) {
  return spawn(resolvePython(), args, { cwd: ROOT, stdio: "inherit", ...options })
}

const invokedDirectly =
  Boolean(process.argv[1]) &&
  path.resolve(process.argv[1]) === fileURLToPath(import.meta.url)

if (invokedDirectly) {
  const child = spawnPython(process.argv.slice(2))
  child.on("error", (error) => {
    console.error(`[环境] 启动 Python 失败：${error.message}`)
    process.exit(1)
  })
  for (const signal of ["SIGINT", "SIGTERM"]) {
    process.on(signal, () => child.kill(signal))
  }
  child.on("exit", (code, signal) => process.exit(signal ? 1 : code ?? 0))
}