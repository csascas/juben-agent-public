/**
 * Markdown 渲染前轻量预处理：
 * 1. 把常见 LaTeX 下划线（\underline / \uline 及其嵌套 \text / \textbf / 上标）
 *    规约为干净的语义 <u>...</u>，避免 KaTeX 在中文下划线错位及划词高亮偏移。
 * 2. 修复 CommonMark 严格 flanking 规则下，中文紧贴全角标点导致的 **加粗** 失效
 *    （例如：形成**【涂黑】**、怀疑**“张三”**、**《合照》**的背后）。
 *
 * 严格跳过 fenced code blocks 与行内 code spans，绝不破坏代码片段。
 */

const FENCED_OR_INLINE_CODE =
  /(^|\n)([ \t]{0,3}(?:`{3,}|~{3,})[^\n]*\n[\s\S]*?(?:\n[ \t]{0,3}(?:`{3,}|~{3,})[ \t]*(?=\n|$)|$))|(`+)([\s\S]*?)\3/g

const INLINE_MATH = /(?<!\\)(?<!\$)\$(?!\$)([^\n$]+?)(?<!\\)\$(?!\$)/g

const BOLD_PAIR = /(?<!\*)\*\*(?!\*|\s)((?:[^*\n]|\*(?!\*))+?)(?<!\s|\*)\*\*(?!\*)/g

const NON_SPACE_NON_PUNCT = /[^\s\p{P}\p{S}]/u
const PUNCT_OR_SYMBOL = /[\p{P}\p{S}]/u

function escapeHtmlText(text: string): string {
  return text
    .replace(/&/g, "&amp;")
    .replace(/</g, "&lt;")
    .replace(/>/g, "&gt;")
}

/** 读取从 start（指向 '{'）开始的配对花括号内容，返回 [内容, 闭合花括号后的下标]。 */
function readBracedGroup(source: string, start: number): [string, number] | null {
  if (source[start] !== "{") return null
  let depth = 0
  let i = start
  while (i < source.length) {
    const ch = source[i]
    if (ch === "\\" && i + 1 < source.length) {
      i += 2
      continue
    }
    if (ch === "{") depth += 1
    else if (ch === "}") {
      depth -= 1
      if (depth === 0) {
        return [source.slice(start + 1, i), i + 1]
      }
    }
    i += 1
  }
  return null
}

/**
 * 把纯文本型 LaTeX 片段（仅含 \underline / \uline / \text / \textbf / \textit / 简单上标）
 * 转换为语义 HTML；若遇到真正的数学命令（如 \frac、\sqrt 等），返回 null 交回 KaTeX。
 */
function renderSimpleTexFragment(source: string): string | null {
  let out = ""
  let i = 0
  while (i < source.length) {
    const ch = source[i]
    if (ch === "\\") {
      // 转义字符（如 \%, \_, \{, \}, \&, \$）或命令空格
      const next = source[i + 1]
      if (next && !/[a-zA-Z]/.test(next)) {
        if (next === " " || next === "," || next === ";" || next === ":") {
          out += " "
        } else {
          out += escapeHtmlText(next)
        }
        i += 2
        continue
      }
      const cmdMatch = source.slice(i + 1).match(/^([a-zA-Z]+)/)
      if (!cmdMatch) return null
      const cmd = cmdMatch[1]
      let cursor = i + 1 + cmd.length
      while (cursor < source.length && source[cursor] === " ") cursor += 1

      if (
        cmd === "underline" ||
        cmd === "uline" ||
        cmd === "text" ||
        cmd === "textrm" ||
        cmd === "mathrm" ||
        cmd === "textbf" ||
        cmd === "mathbf" ||
        cmd === "textit" ||
        cmd === "emph"
      ) {
        const group = readBracedGroup(source, cursor)
        if (!group) return null
        const [inner, nextIndex] = group
        const renderedInner = renderSimpleTexFragment(inner)
        if (renderedInner === null) return null
        if (cmd === "underline" || cmd === "uline") {
          out += `<u class="juben-tex-underline">${renderedInner}</u>`
        } else if (cmd === "textbf" || cmd === "mathbf") {
          out += `<strong>${renderedInner}</strong>`
        } else if (cmd === "textit" || cmd === "emph") {
          out += `<em>${renderedInner}</em>`
        } else {
          out += renderedInner
        }
        i = nextIndex
        continue
      }
      // 存在其他数学命令（如 \frac, \sqrt, \alpha），交回 KaTeX 处理
      return null
    }

    if (ch === "^") {
      let cursor = i + 1
      while (cursor < source.length && source[cursor] === " ") cursor += 1
      if (source[cursor] === "{") {
        const group = readBracedGroup(source, cursor)
        if (!group) return null
        const [inner, nextIndex] = group
        const renderedInner = renderSimpleTexFragment(inner)
        if (renderedInner === null) return null
        out += `<sup>${renderedInner}</sup>`
        i = nextIndex
        continue
      }
      if (cursor < source.length && /[0-9a-zA-Z*†‡]/.test(source[cursor])) {
        out += `<sup>${escapeHtmlText(source[cursor])}</sup>`
        i = cursor + 1
        continue
      }
      return null
    }

    if (ch === "{") {
      const group = readBracedGroup(source, i)
      if (!group) return null
      const [inner, nextIndex] = group
      const renderedInner = renderSimpleTexFragment(inner)
      if (renderedInner === null) return null
      out += renderedInner
      i = nextIndex
      continue
    }

    if (ch === "_" || ch === "}") {
      return null
    }

    out += escapeHtmlText(ch)
    i += 1
  }
  return out
}

function convertTexUnderlines(segment: string): string {
  if (!segment.includes("$") || !/\\u(?:nder)?line\b/.test(segment)) {
    return segment
  }
  return segment.replace(INLINE_MATH, (full, body: string) => {
    if (!/\\u(?:nder)?line\b/.test(body)) return full
    const rendered = renderSimpleTexFragment(body.trim())
    return rendered !== null ? rendered : full
  })
}

function fixCjkBoldBoundaries(segment: string): string {
  if (!segment.includes("**")) return segment
  return segment.replace(
    BOLD_PAIR,
    (full, inner: string, offset: number, source: string) => {
      const prevChar = offset > 0 ? source[offset - 1] : ""
      const nextChar =
        offset + full.length < source.length ? source[offset + full.length] : ""
      const firstInner = inner[0] ?? ""
      const lastInner = inner[inner.length - 1] ?? ""

      const openBlocked =
        prevChar !== "" &&
        NON_SPACE_NON_PUNCT.test(prevChar) &&
        PUNCT_OR_SYMBOL.test(firstInner)
      const closeBlocked =
        nextChar !== "" &&
        NON_SPACE_NON_PUNCT.test(nextChar) &&
        PUNCT_OR_SYMBOL.test(lastInner)

      if (!openBlocked && !closeBlocked) return full
      return `<strong>${inner}</strong>`
    },
  )
}

function transformPlainSegment(segment: string): string {
  return fixCjkBoldBoundaries(convertTexUnderlines(segment))
}

export function preprocessMarkdown(content: string): string {
  if (!content) return content
  if (!content.includes("**") && !content.includes("$")) return content

  let result = ""
  let lastIndex = 0
  FENCED_OR_INLINE_CODE.lastIndex = 0
  let match: RegExpExecArray | null
  while ((match = FENCED_OR_INLINE_CODE.exec(content)) !== null) {
    const start = match.index
    if (start > lastIndex) {
      result += transformPlainSegment(content.slice(lastIndex, start))
    }
    result += match[0]
    lastIndex = start + match[0].length
  }
  if (lastIndex < content.length) {
    result += transformPlainSegment(content.slice(lastIndex))
  }
  return result
}
