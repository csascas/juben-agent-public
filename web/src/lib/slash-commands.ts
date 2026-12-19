import { ArchiveRestore, Layers, type LucideIcon } from "lucide-react"

/**
 * 斜杠指令的唯一事实来源。
 *
 * 约定：任何以 `/` 开头的输入都是指令，不会作为发言发给模型；没有匹配到
 * 注册表里的条目时由调用方提示「指令无效」。后端只做守卫
 * （`deepseek_app/application/slash_commands.py`），真正执行在输入框这一层。
 */
export type SlashCommandId = "compact" | "undocompact"

export interface SlashCommandSpec {
  id: SlashCommandId
  /** 补全后填进输入框的文本，含前导斜杠 */
  name: string
  /** 预选菜单里显示的英文名 */
  label: string
  description: string
  icon: LucideIcon
}

export const SLASH_COMMANDS: readonly SlashCommandSpec[] = [
  {
    id: "compact",
    name: "/compact",
    label: "Compact",
    description: "压缩当前范围的历史上下文",
    icon: Layers,
  },
  {
    id: "undocompact",
    name: "/undocompact",
    label: "Undo Compact",
    description: "恢复压缩前的完整上下文",
    icon: ArchiveRestore,
  },
]

export type SlashParse =
  | { kind: "text" }
  | { kind: "command"; id: SlashCommandId; spec: SlashCommandSpec }
  | { kind: "unknown"; text: string }

/** 解析一条输入：普通文本、已知指令、或无效指令。 */
export function parseSlashInput(value: string): SlashParse {
  const text = value.trim()
  if (!text.startsWith("/")) return { kind: "text" }
  const spec = SLASH_COMMANDS.find(
    (item) => item.name === text.toLowerCase(),
  )
  if (spec) return { kind: "command", id: spec.id, spec }
  return { kind: "unknown", text }
}

/** 无效指令时统一使用的提示文案。 */
export function invalidCommandCopy(text: string): {
  title: string
  description: string
} {
  const supported = SLASH_COMMANDS.map((item) => item.name).join("、")
  return {
    title: "指令无效",
    description: `没有“${text}”这条指令。当前可用指令：${supported}`,
  }
}

/** 只有「单个词、且以 / 开头」的输入才可能弹出预选菜单。 */
const SLASH_MENU_PATTERN = /^\/\S*$/

/**
 * 需要展示的预选候选。
 *
 * 已经和某条指令完全一致时返回空数组：这样补全后菜单自动收起，
 * Enter 仍然是换行，不会把按键抢走。
 */
export function matchSlashCommands(value: string): SlashCommandSpec[] {
  const text = value.trim()
  if (!SLASH_MENU_PATTERN.test(text)) return []
  const lower = text.toLowerCase()
  if (SLASH_COMMANDS.some((item) => item.name === lower)) return []
  const query = lower.slice(1)
  return SLASH_COMMANDS.filter((item) =>
    item.name.slice(1).startsWith(query),
  )
}
