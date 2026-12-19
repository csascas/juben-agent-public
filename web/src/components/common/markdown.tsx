import { memo, useMemo } from "react"
import rehypeKatex from "rehype-katex"
import rehypeRaw from "rehype-raw"
import rehypeSanitize, { defaultSchema } from "rehype-sanitize"
import ReactMarkdown from "react-markdown"
import remarkGfm from "remark-gfm"
import remarkMath from "remark-math"

import "katex/dist/katex.min.css"

import { preprocessMarkdown } from "@/lib/markdown-preprocess"
import { cn } from "@/lib/utils"

interface HastNode {
  type?: string
  tagName?: string
  value?: string
  properties?: Record<string, unknown>
  children?: HastNode[]
}

const SAFE_STYLE_PROPERTIES: Record<string, RegExp> = {
  "text-align": /^(?:left|right|center|justify|start|end)$/i,
  "text-decoration":
    /^(?:none|underline|line-through|overline)(?:\s+(?:solid|double|dotted|dashed|wavy|underline|line-through|overline))*$/i,
  "text-decoration-line":
    /^(?:none|underline|line-through|overline)(?:\s+(?:underline|line-through|overline))*$/i,
  "text-decoration-style": /^(?:solid|double|dotted|dashed|wavy)$/i,
  "word-wrap": /^(?:normal|break-word|anywhere)$/i,
  "overflow-wrap": /^(?:normal|break-word|anywhere)$/i,
  "white-space": /^(?:normal|pre-wrap|nowrap)$/i,
  margin:
    /^(?:auto|0|[0-9.]+(?:px|em|rem|%|vw|vh))(?:\s+(?:auto|0|[0-9.]+(?:px|em|rem|%|vw|vh))){0,3}$/i,
  "margin-top": /^(?:auto|0|[0-9.]+(?:px|em|rem|%|vw|vh))$/i,
  "margin-right": /^(?:auto|0|[0-9.]+(?:px|em|rem|%|vw|vh))$/i,
  "margin-bottom": /^(?:auto|0|[0-9.]+(?:px|em|rem|%|vw|vh))$/i,
  "margin-left": /^(?:auto|0|[0-9.]+(?:px|em|rem|%|vw|vh))$/i,
  width: /^(?:auto|[0-9.]+(?:px|em|rem|%|vw|vh))$/i,
  "min-width": /^(?:auto|[0-9.]+(?:px|em|rem|%|vw|vh))$/i,
  "max-width": /^(?:auto|none|[0-9.]+(?:px|em|rem|%|vw|vh))$/i,
  "vertical-align": /^(?:baseline|top|middle|bottom|sub|super)$/i,
}

const markdownSchema = {
  ...defaultSchema,
  tagNames: [...(defaultSchema.tagNames ?? []), "u"],
  attributes: {
    ...defaultSchema.attributes,
    "*": [...(defaultSchema.attributes?.["*"] ?? []), "style"],
    u: [...(defaultSchema.attributes?.u ?? []), ["className", "juben-tex-underline"]],
    code: [
      ...(defaultSchema.attributes?.code ?? []),
      ["className", "math-inline", "math-display"],
    ],
  },
}

function sanitizeInlineStyle(value: unknown): string | undefined {
  if (typeof value !== "string") return undefined
  const declarations = value
    .split(";")
    .map((declaration) => {
      const separator = declaration.indexOf(":")
      if (separator < 0) return ""
      const property = declaration.slice(0, separator).trim().toLowerCase()
      const propertyValue = declaration.slice(separator + 1).trim()
      const rule = SAFE_STYLE_PROPERTIES[property]
      return rule?.test(propertyValue) ? `${property}: ${propertyValue}` : ""
    })
    .filter(Boolean)
  return declarations.length > 0 ? declarations.join("; ") : undefined
}

function rehypeSafeInlineStyles() {
  return (tree: HastNode) => {
    const visit = (node: HastNode) => {
      if (node.properties && "style" in node.properties) {
        const style = sanitizeInlineStyle(node.properties.style)
        if (style) node.properties.style = style
        else delete node.properties.style
      }
      node.children?.forEach(visit)
    }
    visit(tree)
  }
}

const UNDERLINE_TEXT = /^\\u(?:nder)?line\s*\{\s*(?:\\text\s*\{)?([^{}]*)\}?\s*\}$/

function classNameList(node: HastNode): string[] {
  const value = node.properties?.className
  if (Array.isArray(value)) return value.filter((item): item is string => typeof item === "string")
  return typeof value === "string" ? value.split(/\s+/) : []
}

function findTexAnnotation(node: HastNode): string | undefined {
  if (
    node.tagName === "annotation" &&
    node.properties?.encoding === "application/x-tex"
  ) {
    return node.children?.map((child) => child.value ?? "").join("")
  }
  for (const child of node.children ?? []) {
    const value = findTexAnnotation(child)
    if (value !== undefined) return value
  }
  return undefined
}

/**
 * 二次兜底：若仍有简单的 KaTeX \underline{\text{...}} / \underline{...} 落到渲染阶段，
 * 替换为语义 <u> 下划线，避免零宽辅助线在中文缩放下错位。
 */
function rehypeSimplifyTexUnderline() {
  return (tree: HastNode) => {
    const visit = (node: HastNode) => {
      if (node.tagName === "span" && classNameList(node).includes("katex")) {
        const tex = findTexAnnotation(node)?.trim()
        const match = tex?.match(UNDERLINE_TEXT)
        if (match) {
          node.tagName = "u"
          node.properties = { className: ["juben-tex-underline"] }
          node.children = [{ type: "text", value: match[1] }]
          return
        }
      }
      node.children?.forEach(visit)
    }
    visit(tree)
  }
}

const REMARK_PLUGINS_WITH_MATH = [remarkGfm, remarkMath]
const REMARK_PLUGINS_NO_MATH = [remarkGfm]

const REHYPE_PLUGINS_WITH_MATH = [
  rehypeRaw,
  rehypeSafeInlineStyles,
  [rehypeSanitize, markdownSchema] as const,
  [rehypeKatex, { strict: "ignore" }] as const,
  rehypeSimplifyTexUnderline,
]
const REHYPE_PLUGINS_NO_MATH = [
  rehypeRaw,
  rehypeSafeInlineStyles,
  [rehypeSanitize, markdownSchema] as const,
]

const MARKDOWN_COMPONENTS = {
  a: ({ node: _node, ...props }: React.AnchorHTMLAttributes<HTMLAnchorElement> & { node?: unknown }) => (
    <a {...props} target="_blank" rel="noreferrer noopener" />
  ),
  table: ({ node: _node, ...props }: React.TableHTMLAttributes<HTMLTableElement> & { node?: unknown }) => (
    <div className="markdown-table-wrap">
      <table {...props} />
    </div>
  ),
}

/**
 * 剧本 / 线索 / 笔记 / 对话正文渲染。
 * HTML 先经过白名单净化，脚本、事件处理器和危险 URL 不会进入 DOM。
 */
export const Markdown = memo(function Markdown({
  content,
  className,
  enableMath = true,
}: {
  content: string
  className?: string
  /** 是否开启数学公式解析（线索/笔记默认开启；聊天气泡关闭以避免 $ 金额误触发公式）。 */
  enableMath?: boolean
}) {
  const prepared = useMemo(
    () => (content ? preprocessMarkdown(content) : "_(空)_"),
    [content],
  )
  return (
    <div className={cn("markdown-body", className)}>
      <ReactMarkdown
        remarkPlugins={enableMath ? REMARK_PLUGINS_WITH_MATH : REMARK_PLUGINS_NO_MATH}
        // eslint-disable-next-line @typescript-eslint/no-explicit-any
        rehypePlugins={(enableMath ? REHYPE_PLUGINS_WITH_MATH : REHYPE_PLUGINS_NO_MATH) as any}
        components={MARKDOWN_COMPONENTS}
      >
        {prepared}
      </ReactMarkdown>
    </div>
  )
})
