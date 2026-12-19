#!/usr/bin/env node
/**
 * 从 auth.example.json 生成 auth.json（已存在则不覆盖）。
 *
 *   pnpm init:auth
 *
 * auth.json 里是明文账号密码，已在 .gitignore 中，不随仓库分发，
 * 所以每台新机器 / 每次新克隆都要先跑一次这个。
 */
import { copyFileSync, existsSync } from "node:fs"
import path from "node:path"
import process from "node:process"
import { fileURLToPath } from "node:url"

const ROOT = path.resolve(path.dirname(fileURLToPath(import.meta.url)), "..")
const target = path.join(ROOT, "auth.json")
const example = path.join(ROOT, "auth.example.json")

if (existsSync(target)) {
  console.log("[auth] auth.json 已存在，未改动。")
  console.log("[auth] 忘记密码的话，直接编辑它然后重启服务。")
  process.exit(0)
}

if (!existsSync(example)) {
  console.error("[auth] 找不到 auth.example.json，无法生成 auth.json。")
  process.exit(1)
}

copyFileSync(example, target)
console.log("[auth] 已生成项目根目录下的 auth.json。")
console.log("[auth] 默认账号：admin / change-admin-password、alice / change-alice-password")
console.log("[auth] 请先改掉默认密码，再 pnpm start。")
