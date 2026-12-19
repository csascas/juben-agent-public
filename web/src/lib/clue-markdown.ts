import type { ClueImage } from "./api-types"

const IMAGE_EXT = /\.(?:jpe?g|png|gif|webp)$/i
const IMAGE_TAG = /<([^<>\s]+?\.(?:jpe?g|png|gif|webp))>/gi
const IMAGE_MD = /!\[([^\]]*)\]\(([^)\s]+?\.(?:jpe?g|png|gif|webp))\)/gi
const HTML_IMG =
  /(<img\b[^>]*?\bsrc\s*=\s*)(["'])(.*?)\2([^>]*>)/gis
const CLUE_PAGE_BREAK =
  /<div\s+style=(?:"page-break-after\s*:\s*always;?"|'page-break-after\s*:\s*always;?')\s*>\s*<\/div>/gi

function normalizeImageReference(raw: string): string {
  let value = raw.trim().replace(/^\.\/+/, "").replace(/\\/g, "/")
  try {
    value = decodeURIComponent(value)
  } catch {
    /* 保留浏览器原始写法 */
  }
  return value
}

function imageBasename(name: string): string {
  return normalizeImageReference(name).split("/").pop() ?? name
}

function isRemoteOrAbsolute(raw: string): boolean {
  return /^[a-z][a-z0-9+.-]*:/i.test(raw) || raw.startsWith("/")
}

/** 去掉扩展名并小写，用来做「宽松匹配」。 */
export function imageStem(name: string): string {
  return normalizeImageReference(name)
    .replace(IMAGE_EXT, "")
    .toLowerCase()
}

/**
 * 按剧本正文里的打印分页标记拆分线索页。
 *
 * 标记只作为前端分页控制符，不会交给 Markdown 渲染；普通正文保持原样，
 * 连续标记产生的空白页会被忽略。
 */
export function splitCluePages(content: string): string[] {
  const pages = content
    .split(CLUE_PAGE_BREAK)
    .filter((page) => page.trim().length > 0)
  return pages.length > 0 ? pages : [""]
}

export interface ClueImageTargets {
  /** 该章真实存在的图片（来自 `clues/{act}` 的 images） */
  images: ClueImage[]
  /** 正文默认使用低清预览图，点击后由灯箱加载原图。 */
  variant?: "full" | "preview"
}

function withVariant(url: string, variant: "full" | "preview"): string {
  if (variant !== "preview") return url
  return `${url}${url.includes("?") ? "&" : "?"}variant=preview`
}

/**
 * 把剧本正文里的图片引用改写成 Markdown 图片，指向章节图片接口。
 *
 * 剧本用的是自定义写法 `<1.jpg>`，CommonMark 不认识它，会把整串当纯文本渲染出来
 * （页面上就是一行 `<1.jpg>`）。这里做两层替换：
 *
 *   - `<1.jpg>`            → `![1.jpg](接口URL)`
 *   - `![说明](1.jpg)`     → 裸文件名补全成接口 URL（已经是 URL 的不动）
 *   - `<img src="图片路径">` → 保留 HTML，仅替换受控资源 URL
 *
 * 名字对不上时按「去扩展名」匹配实际存在的图片 —— 剧本里写 `<1.jpg>` 但文件
 * 其实是 `1.png` 的情况是存在的。
 */
export function rewriteClueImageRefs(
  content: string,
  { images, variant = "full" }: ClueImageTargets,
): string {
  if (!content) return content

  const byReference = new Map<string, ClueImage>()
  const byFilename = new Map<string, ClueImage>()
  for (const image of images) {
    byReference.set(
      normalizeImageReference(image.name).toLowerCase(),
      image,
    )
    byFilename.set(imageBasename(image.name).toLowerCase(), image)
  }

  const resolve = (raw: string): ClueImage | undefined => {
    const name = normalizeImageReference(raw)
    return (
      byReference.get(name.toLowerCase()) ??
      byFilename.get(imageBasename(name).toLowerCase())
    )
  }

  const resolveUrl = (raw: string): string | null => {
    const image = resolve(raw)
    if (image) return withVariant(image.url, variant)
    return null
  }

  return content
    .replace(IMAGE_TAG, (_match, raw: string) => {
      const url = resolveUrl(raw)
      return url ? `![${raw}](${url})` : _match
    })
    .replace(IMAGE_MD, (match, alt: string, raw: string) => {
      // 已经是完整 URL / 站内绝对路径的，原样保留
      if (isRemoteOrAbsolute(raw)) return match
      const url = resolveUrl(raw)
      return url ? `![${alt}](${url})` : match
    })
    .replace(HTML_IMG, (match, prefix: string, quote: string, raw: string, suffix: string) => {
      if (isRemoteOrAbsolute(raw)) return match
      const url = resolveUrl(raw)
      return url ? `${prefix}${quote}${url}${quote}${suffix}` : match
    })
}

/** 正文中引用到的图片名（原始写法），用于避免底部图片区与正文重复。 */
export function extractClueImageRefs(content: string): string[] {
  if (!content) return []
  const names = new Set<string>()
  for (const match of content.matchAll(IMAGE_TAG)) names.add(match[1])
  for (const match of content.matchAll(IMAGE_MD)) {
    const raw = match[2]
    if (isRemoteOrAbsolute(raw)) continue
    names.add(normalizeImageReference(raw))
  }
  for (const match of content.matchAll(HTML_IMG)) {
    const raw = match[3]
    if (isRemoteOrAbsolute(raw)) continue
    names.add(normalizeImageReference(raw))
  }
  return [...names]
}
