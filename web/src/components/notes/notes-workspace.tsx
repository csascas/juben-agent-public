import {
  AlertTriangle,
  Bold,
  Check,
  CloudOff,
  Eye,
  FileText,
  Heading2,
  List,
  ListTree,
  Loader2,
  PanelLeftClose,
  PanelLeftOpen,
  Pencil,
  Plus,
  Quote,
  Search,
  Sparkles,
  StickyNote,
  Trash2,
} from "lucide-react"
import { useCallback, useEffect, useMemo, useRef, useState } from "react"
import { toast } from "sonner"

import { Markdown } from "@/components/common/markdown"
import { EmptyState, ErrorState } from "@/components/common/states"
import { Button } from "@/components/ui/button"
import {
  Dialog,
  DialogContent,
  DialogDescription,
  DialogFooter,
  DialogHeader,
  DialogTitle,
} from "@/components/ui/dialog"
import { Skeleton } from "@/components/ui/skeleton"
import { Tooltip, TooltipContent, TooltipTrigger } from "@/components/ui/tooltip"
import { ApiError } from "@/lib/api"
import type {
  Note,
  NoteAiSummaryRequest,
  NoteAiSummaryResponse,
  NoteSummaryMode,
  NoteUpdateRequest,
  SummaryScope,
} from "@/lib/api-types"
import { formatRelative } from "@/lib/format"
import { describeError } from "@/lib/queries"
import { cn } from "@/lib/utils"

const AUTOSAVE_DELAY = 800

type SaveState = "idle" | "saving" | "saved" | "error" | "conflict"

interface NoteDraft {
  noteId: string
  title: string
  content: string
  revision: number
}

interface OutlineItem {
  level: number
  text: string
  line: number
}

function extractOutline(content: string): OutlineItem[] {
  return content
    .split("\n")
    .map((line, index) => {
      const match = /^(#{1,3})\s+(.+)$/.exec(line.trim())
      return match
        ? {
            level: match[1].length,
            text: match[2].replace(/[*`]/g, ""),
            line: index,
          }
        : null
    })
    .filter((item): item is OutlineItem => item !== null)
}

function snippetOf(content: string): string {
  return content
    .replace(/[#>*`_\-\[\]]+/g, " ")
    .replace(/\s+/g, " ")
    .trim()
    .slice(0, 44)
}

export interface NotesWorkspaceProps {
  notes: Note[]
  isLoading: boolean
  isError: boolean
  error: unknown
  /** 当前已推进到的章节号（>= 0 时启用 AI 总结与按章勾选） */
  currentAct?: number
  /** 可选：列表底部轻提示，例如联机房间的私密说明 */
  footerHint?: string
  /** 可选：禁用 AI 总结时的原因提示（如未开局/未配置模型/联机旁观者） */
  aiDisabledReason?: string
  onRetry: () => void
  onCreate: (title: string) => Promise<Note>
  onSave: (noteId: string, payload: NoteUpdateRequest) => Promise<Note>
  onDelete: (noteId: string) => Promise<void>
  onReloadNote?: (noteId: string) => Promise<Note | null>
  onAiSummarize?: (
    payload: NoteAiSummaryRequest,
  ) => Promise<NoteAiSummaryResponse>
}

const NOTE_SUMMARY_PRESETS = [
  {
    label: "时间线梳理",
    prompt: "请按时间先后梳理所有关键事件、人物动线与时间差，标出无法互相印证的空白时间段。",
  },
  {
    label: "核心疑点与矛盾",
    prompt: "请重点提炼各人物陈述与物证之间的矛盾、反常细节和尚未解释的核心疑点。",
  },
  {
    label: "不在场证明对照",
    prompt: "请按人物逐一列出案发前后的不在场证明、目击者与可信度评估。",
  },
] as const

export function NotesWorkspace({
  notes,
  isLoading,
  isError,
  error,
  currentAct = -1,
  footerHint,
  aiDisabledReason,
  onRetry,
  onCreate,
  onSave,
  onDelete,
  onReloadNote,
  onAiSummarize,
}: NotesWorkspaceProps) {
  const [sidebarOpen, setSidebarOpen] = useState(true)
  const [search, setSearch] = useState("")
  const [selectedId, setSelectedId] = useState<string | null>(null)
  const [draft, setDraft] = useState<NoteDraft | null>(null)
  const [saveState, setSaveState] = useState<SaveState>("idle")
  const [saveTick, setSaveTick] = useState(0)
  const [mode, setMode] = useState<"edit" | "preview">("edit")
  const [outlineOpen, setOutlineOpen] = useState(false)
  const [creating, setCreating] = useState(false)
  const [deleteTarget, setDeleteTarget] = useState<{ id: string; title: string } | null>(null)
  const [deleting, setDeleting] = useState(false)
  const [reloading, setReloading] = useState(false)

  // AI 总结弹窗状态
  const [aiDialogOpen, setAiDialogOpen] = useState(false)
  const [aiScope, setAiScope] = useState<SummaryScope>("full")
  const [aiActs, setAiActs] = useState<number[]>([])
  const [aiIncludeDiscussion, setAiIncludeDiscussion] = useState(false)
  const [aiWriteMode, setAiWriteMode] = useState<NoteSummaryMode>("new")
  const [aiPrompt, setAiPrompt] = useState("")
  const [aiRunning, setAiRunning] = useState(false)

  const unlockedActs = useMemo(
    () =>
      currentAct >= 0
        ? Array.from({ length: currentAct + 1 }, (_, index) => index)
        : [],
    [currentAct],
  )

  const titleInputRef = useRef<HTMLInputElement>(null)
  const editorRef = useRef<HTMLTextAreaElement>(null)
  const outlineRef = useRef<HTMLDivElement>(null)

  const draftRef = useRef<NoteDraft | null>(null)
  const dirtyRef = useRef(false)
  const versionRef = useRef(0)
  const inFlightRef = useRef(false)
  const queuedRef = useRef(false)
  const conflictRef = useRef(false)
  const mountedRef = useRef(true)
  const focusTitleOnNextRef = useRef(false)

  useEffect(() => {
    mountedRef.current = true
    return () => {
      mountedRef.current = false
    }
  }, [])

  // 点击外部关闭目录浮层
  useEffect(() => {
    if (!outlineOpen) return
    const onPointerDown = (event: MouseEvent) => {
      if (
        outlineRef.current &&
        !outlineRef.current.contains(event.target as Node)
      ) {
        setOutlineOpen(false)
      }
    }
    window.addEventListener("mousedown", onPointerDown)
    return () => window.removeEventListener("mousedown", onPointerDown)
  }, [outlineOpen])

  const filteredNotes = useMemo(() => {
    const keyword = search.trim().toLowerCase()
    const sorted = [...notes].sort(
      (a, b) => (b.updated_at || 0) - (a.updated_at || 0),
    )
    if (!keyword) return sorted
    return sorted.filter(
      (note) =>
        note.title.toLowerCase().includes(keyword) ||
        note.content.toLowerCase().includes(keyword),
    )
  }, [notes, search])

  const selectedServerNote = useMemo(
    () => notes.find((note) => note.id === selectedId) ?? null,
    [notes, selectedId],
  )

  // 自动选中第一篇笔记
  useEffect(() => {
    if (selectedId && notes.some((n) => n.id === selectedId)) return
    if (notes.length > 0) {
      const latest = [...notes].sort(
        (a, b) => (b.updated_at || 0) - (a.updated_at || 0),
      )[0]
      setSelectedId(latest.id)
    } else if (selectedId !== null) {
      setSelectedId(null)
      draftRef.current = null
      setDraft(null)
      dirtyRef.current = false
      conflictRef.current = false
      setSaveState("idle")
    }
  }, [notes, selectedId])

  // 当服务端笔记变化（选中新笔记，或主持人工具更新了笔记且本地无脏修改）时同步到草稿
  useEffect(() => {
    if (!selectedServerNote) return
    const current = draftRef.current
    const sameNote = current?.noteId === selectedServerNote.id
    if (sameNote && (dirtyRef.current || inFlightRef.current)) return
    if (
      sameNote &&
      current.revision === selectedServerNote.revision &&
      current.title === selectedServerNote.title &&
      current.content === selectedServerNote.content
    ) {
      return
    }
    const next: NoteDraft = {
      noteId: selectedServerNote.id,
      title: selectedServerNote.title,
      content: selectedServerNote.content,
      revision: selectedServerNote.revision,
    }
    draftRef.current = next
    setDraft(next)
    dirtyRef.current = false
    conflictRef.current = false
    setSaveState("idle")

    if (focusTitleOnNextRef.current) {
      focusTitleOnNextRef.current = false
      requestAnimationFrame(() => {
        titleInputRef.current?.focus()
        titleInputRef.current?.select()
      })
    }
  }, [selectedServerNote])

  const flushSave = useCallback(async () => {
    if (conflictRef.current) return
    if (!dirtyRef.current || !draftRef.current) return
    if (inFlightRef.current) {
      queuedRef.current = true
      return
    }

    const snapshot = { ...draftRef.current }
    const startVersion = versionRef.current
    inFlightRef.current = true
    queuedRef.current = false
    setSaveState("saving")

    try {
      const saved = await onSave(snapshot.noteId, {
        title: snapshot.title.trim() || "未命名笔记",
        content: snapshot.content,
        expected_revision: snapshot.revision,
      })
      if (!mountedRef.current) return

      if (draftRef.current?.noteId === saved.id) {
        const nextDraft: NoteDraft = {
          noteId: saved.id,
          title:
            versionRef.current === startVersion
              ? saved.title
              : draftRef.current.title,
          content:
            versionRef.current === startVersion
              ? saved.content
              : draftRef.current.content,
          revision: saved.revision,
        }
        draftRef.current = nextDraft
        setDraft(nextDraft)
      }

      if (versionRef.current !== startVersion) {
        queuedRef.current = true
      } else {
        dirtyRef.current = false
        setSaveState("saved")
      }
    } catch (err) {
      if (!mountedRef.current) return
      if (err instanceof ApiError && err.code === "note_revision_conflict") {
        conflictRef.current = true
        queuedRef.current = false
        setSaveState("conflict")
      } else {
        setSaveState("error")
        const copy = describeError(err)
        toast.error(copy.title, { description: copy.description })
      }
    } finally {
      inFlightRef.current = false
      if (queuedRef.current && !conflictRef.current && mountedRef.current) {
        queuedRef.current = false
        setSaveTick((t) => t + 1)
      }
    }
  }, [onSave])

  const flushSaveRef = useRef(flushSave)
  flushSaveRef.current = flushSave

  // 防抖自动保存
  useEffect(() => {
    if (saveTick === 0 || conflictRef.current) return
    const timer = window.setTimeout(() => {
      void flushSaveRef.current()
    }, AUTOSAVE_DELAY)
    return () => window.clearTimeout(timer)
  }, [saveTick])

  // Ctrl+S 立即保存
  useEffect(() => {
    const onKeyDown = (event: KeyboardEvent) => {
      if ((event.ctrlKey || event.metaKey) && event.key.toLowerCase() === "s") {
        event.preventDefault()
        void flushSaveRef.current()
      }
    }
    window.addEventListener("keydown", onKeyDown)
    return () => window.removeEventListener("keydown", onKeyDown)
  }, [])

  const updateDraft = useCallback(
    (patch: Partial<Pick<NoteDraft, "title" | "content">>) => {
      const current = draftRef.current
      if (!current) return
      const next: NoteDraft = { ...current, ...patch }
      draftRef.current = next
      setDraft(next)
      dirtyRef.current = true
      versionRef.current += 1
      if (!conflictRef.current) {
        setSaveState("saving")
        setSaveTick((t) => t + 1)
      }
    },
    [],
  )

  const selectNote = useCallback(
    async (noteId: string) => {
      if (noteId === selectedId) return
      if (dirtyRef.current && !conflictRef.current) {
        await flushSaveRef.current()
      }
      setOutlineOpen(false)
      dirtyRef.current = false
      conflictRef.current = false
      setSelectedId(noteId)
    },
    [selectedId],
  )

  const handleQuickCreate = useCallback(async () => {
    if (creating) return
    if (dirtyRef.current && !conflictRef.current) {
      await flushSaveRef.current()
    }
    setCreating(true)
    try {
      const created = await onCreate("未命名笔记")
      if (!mountedRef.current) return
      const nextDraft: NoteDraft = {
        noteId: created.id,
        title: created.title,
        content: created.content,
        revision: created.revision,
      }
      draftRef.current = nextDraft
      setDraft(nextDraft)
      dirtyRef.current = false
      conflictRef.current = false
      setSaveState("idle")
      setMode("edit")
      setSearch("")
      setSelectedId(created.id)
      focusTitleOnNextRef.current = true
      requestAnimationFrame(() => {
        if (titleInputRef.current) {
          focusTitleOnNextRef.current = false
          titleInputRef.current.focus()
          titleInputRef.current.select()
        }
      })
    } catch (err) {
      const copy = describeError(err)
      toast.error(copy.title, { description: copy.description })
    } finally {
      if (mountedRef.current) setCreating(false)
    }
  }, [creating, onCreate])

  const handleReloadConflict = useCallback(async () => {
    if (!draftRef.current) return
    setReloading(true)
    try {
      let latest: Note | null = null
      if (onReloadNote) {
        latest = await onReloadNote(draftRef.current.noteId)
      } else {
        onRetry()
        latest =
          notes.find((n) => n.id === draftRef.current?.noteId) ?? null
      }
      if (latest && mountedRef.current) {
        const next: NoteDraft = {
          noteId: latest.id,
          title: latest.title,
          content: latest.content,
          revision: latest.revision,
        }
        draftRef.current = next
        setDraft(next)
        dirtyRef.current = false
        conflictRef.current = false
        setSaveState("saved")
        toast.success("已载入最新版本")
      }
    } catch (err) {
      const copy = describeError(err)
      toast.error(copy.title, { description: copy.description })
    } finally {
      if (mountedRef.current) setReloading(false)
    }
  }, [notes, onReloadNote, onRetry])

  const confirmDelete = useCallback(async () => {
    if (!deleteTarget || deleting) return
    setDeleting(true)
    try {
      const targetId = deleteTarget.id
      await onDelete(targetId)
      if (!mountedRef.current) return
      setDeleteTarget(null)
      if (selectedId === targetId) {
        draftRef.current = null
        setDraft(null)
        dirtyRef.current = false
        conflictRef.current = false
        setSelectedId(null)
      }
      toast.success("笔记已删除")
    } catch (err) {
      const copy = describeError(err)
      toast.error(copy.title, { description: copy.description })
    } finally {
      if (mountedRef.current) setDeleting(false)
    }
  }, [deleteTarget, deleting, onDelete, selectedId])

  const insertFormat = useCallback(
    (before: string, after = "") => {
      const current = draftRef.current
      if (!current) return
      const editor = editorRef.current
      const start = editor?.selectionStart ?? current.content.length
      const end = editor?.selectionEnd ?? start
      const selected = current.content.slice(start, end)
      const nextContent =
        current.content.slice(0, start) +
        before +
        selected +
        after +
        current.content.slice(end)
      updateDraft({ content: nextContent })
      requestAnimationFrame(() => {
        editor?.focus()
        const caret = start + before.length + selected.length + after.length
        editor?.setSelectionRange(caret, caret)
      })
    },
    [updateDraft],
  )

  const outline = useMemo(
    () => extractOutline(draft?.content ?? ""),
    [draft?.content],
  )

  if (isError && notes.length === 0) {
    return (
      <div className="mx-auto w-full max-w-2xl px-6 py-12">
        <ErrorState error={error} onRetry={onRetry} />
      </div>
    )
  }

  return (
    <div className="flex h-full min-h-0 w-full bg-background">
      {/* 极简左侧笔记列表 */}
      {sidebarOpen ? (
        <aside className="flex w-[240px] shrink-0 flex-col border-r border-border bg-card/35 sm:w-[256px]">
          <div className="flex h-12 shrink-0 items-center gap-1.5 border-b border-border px-2.5">
            <div className="relative min-w-0 flex-1">
              <Search className="pointer-events-none absolute top-1/2 left-2.5 size-3.5 -translate-y-1/2 text-muted-foreground" />
              <input
                type="text"
                value={search}
                onChange={(event) => setSearch(event.target.value)}
                placeholder="搜索笔记…"
                className="h-8 w-full rounded-control bg-surface-soft/80 pr-2.5 pl-8 text-caption text-foreground outline-none placeholder:text-muted-foreground/75 focus:bg-surface-soft focus:ring-1 focus:ring-ring/40"
              />
            </div>
            {onAiSummarize ? (
              <Tooltip>
                <TooltipTrigger asChild>
                  <Button
                    variant="ghost"
                    size="icon-sm"
                    aria-label="AI 总结笔记"
                    disabled={Boolean(aiDisabledReason) || aiRunning || currentAct < 0}
                    onClick={() => {
                      if (currentAct >= 0 && aiActs.length === 0) {
                        setAiActs([currentAct])
                      }
                      if (!selectedId) {
                        setAiWriteMode("new")
                      }
                      setAiDialogOpen(true)
                    }}
                  >
                    {aiRunning ? (
                      <Loader2 className="size-4 animate-spin text-accent" />
                    ) : (
                      <Sparkles className="size-4 text-accent" />
                    )}
                  </Button>
                </TooltipTrigger>
                <TooltipContent side="bottom">
                  {aiDisabledReason
                    ? aiDisabledReason
                    : currentAct < 0
                      ? "开局后可使用 AI 总结笔记"
                      : "AI 总结笔记（支持单章划重点）"}
                </TooltipContent>
              </Tooltip>
            ) : null}
            <Tooltip>
              <TooltipTrigger asChild>
                <Button
                  variant="ghost"
                  size="icon-sm"
                  aria-label="新建笔记"
                  disabled={creating}
                  onClick={() => void handleQuickCreate()}
                >
                  {creating ? (
                    <Loader2 className="size-4 animate-spin" />
                  ) : (
                    <Plus className="size-4" />
                  )}
                </Button>
              </TooltipTrigger>
              <TooltipContent side="bottom">新建笔记</TooltipContent>
            </Tooltip>
          </div>

          <div className="min-h-0 flex-1 overflow-y-auto p-1.5">
            {isLoading ? (
              <div className="space-y-1.5 p-1">
                {Array.from({ length: 4 }).map((_, idx) => (
                  <Skeleton key={idx} className="h-14 w-full rounded-control" />
                ))}
              </div>
            ) : filteredNotes.length === 0 ? (
              <div className="px-3 py-10 text-center">
                <p className="text-caption text-muted-foreground">
                  {search.trim() ? "没有匹配的笔记" : "还没有笔记"}
                </p>
                {!search.trim() ? (
                  <Button
                    variant="ghost"
                    size="sm"
                    className="mt-2"
                    disabled={creating}
                    onClick={() => void handleQuickCreate()}
                  >
                    <Plus className="size-3.5" />
                    记下第一条线索
                  </Button>
                ) : null}
              </div>
            ) : (
              <ul className="space-y-0.5">
                {filteredNotes.map((note) => {
                  const active = note.id === selectedId
                  const displayTitle =
                    active && draft ? draft.title || "未命名笔记" : note.title
                  const displaySnippet = snippetOf(
                    active && draft ? draft.content : note.content,
                  )
                  return (
                    <li key={note.id} className="group relative">
                      <button
                        type="button"
                        onClick={() => void selectNote(note.id)}
                        className={cn(
                          "w-full cursor-pointer rounded-control px-2.5 py-2 pr-8 text-left transition-colors duration-[120ms]",
                          active
                            ? "bg-primary/12 text-foreground"
                            : "text-muted-foreground hover:bg-surface-soft hover:text-foreground",
                        )}
                      >
                        <div className="flex items-center justify-between gap-2">
                          <span className="truncate text-[13px] font-medium text-foreground">
                            {displayTitle}
                          </span>
                        </div>
                        <div className="mt-0.5 flex items-center justify-between gap-2 text-[11px] text-muted-foreground/85">
                          <span className="min-w-0 flex-1 truncate">
                            {displaySnippet || "空白笔记"}
                          </span>
                          <span className="shrink-0 text-[10px] text-muted-foreground/70">
                            {formatRelative(note.updated_at)}
                          </span>
                        </div>
                      </button>
                      <button
                        type="button"
                        aria-label={`删除 ${note.title}`}
                        title="删除笔记"
                        onClick={(event) => {
                          event.stopPropagation()
                          setDeleteTarget({ id: note.id, title: displayTitle })
                        }}
                        className="absolute top-2 right-1.5 grid size-6 cursor-pointer place-items-center rounded-control text-muted-foreground opacity-0 transition-opacity hover:bg-danger/10 hover:text-danger group-hover:opacity-100 focus-visible:opacity-100"
                      >
                        <Trash2 className="size-3.5" />
                      </button>
                    </li>
                  )
                })}
              </ul>
            )}
          </div>

          {footerHint ? (
            <p className="shrink-0 border-t border-border/70 px-3 py-2 text-[11px] text-muted-foreground/80">
              {footerHint}
            </p>
          ) : null}
        </aside>
      ) : null}

      {/* 沉浸式右侧文稿区 */}
      <section className="flex min-h-0 min-w-0 flex-1 flex-col">
        {/* 单行极简顶栏 */}
        <header className="flex h-12 shrink-0 items-center justify-between gap-2 border-b border-border px-3 lg:px-5">
          <div className="flex items-center gap-1.5">
            <Tooltip>
              <TooltipTrigger asChild>
                <Button
                  variant="ghost"
                  size="icon-sm"
                  aria-label={sidebarOpen ? "收起笔记列表" : "展开笔记列表"}
                  onClick={() => setSidebarOpen((open) => !open)}
                >
                  {sidebarOpen ? (
                    <PanelLeftClose className="size-4" />
                  ) : (
                    <PanelLeftOpen className="size-4" />
                  )}
                </Button>
              </TooltipTrigger>
              <TooltipContent side="bottom">
                {sidebarOpen ? "收起笔记列表" : "展开笔记列表"}
              </TooltipContent>
            </Tooltip>

            {!sidebarOpen ? (
              <Tooltip>
                <TooltipTrigger asChild>
                  <Button
                    variant="ghost"
                    size="icon-sm"
                    aria-label="新建笔记"
                    disabled={creating}
                    onClick={() => void handleQuickCreate()}
                  >
                    <Plus className="size-4" />
                  </Button>
                </TooltipTrigger>
                <TooltipContent side="bottom">新建笔记</TooltipContent>
              </Tooltip>
            ) : null}

            {draft ? (
              <div className="ml-1 inline-flex items-center rounded-control border border-border bg-surface-soft/70 p-0.5 text-[12px]">
                <button
                  type="button"
                  onClick={() => setMode("edit")}
                  className={cn(
                    "inline-flex cursor-pointer items-center gap-1 rounded-[6px] px-2.5 py-1 transition-colors",
                    mode === "edit"
                      ? "bg-card font-medium text-foreground shadow-xs"
                      : "text-muted-foreground hover:text-foreground",
                  )}
                >
                  <Pencil className="size-3" />
                  编辑
                </button>
                <button
                  type="button"
                  onClick={() => setMode("preview")}
                  className={cn(
                    "inline-flex cursor-pointer items-center gap-1 rounded-[6px] px-2.5 py-1 transition-colors",
                    mode === "preview"
                      ? "bg-card font-medium text-foreground shadow-xs"
                      : "text-muted-foreground hover:text-foreground",
                  )}
                >
                  <Eye className="size-3" />
                  阅读
                </button>
              </div>
            ) : null}
          </div>

          {draft ? (
            <div className="flex items-center gap-1">
              {mode === "edit" ? (
                <div className="mr-1 hidden items-center gap-0.5 border-r border-border pr-2 sm:flex">
                  <FormatIconButton
                    label="加粗"
                    onClick={() => insertFormat("**", "**")}
                  >
                    <Bold className="size-3.5" />
                  </FormatIconButton>
                  <FormatIconButton
                    label="小标题"
                    onClick={() => insertFormat("## ")}
                  >
                    <Heading2 className="size-3.5" />
                  </FormatIconButton>
                  <FormatIconButton
                    label="列表"
                    onClick={() => insertFormat("- ")}
                  >
                    <List className="size-3.5" />
                  </FormatIconButton>
                  <FormatIconButton
                    label="引用"
                    onClick={() => insertFormat("> ")}
                  >
                    <Quote className="size-3.5" />
                  </FormatIconButton>
                </div>
              ) : null}

              <NoteSaveBadge
                state={saveState}
                onRetry={() => void flushSaveRef.current()}
              />

              {outline.length >= 2 ? (
                <div ref={outlineRef} className="relative">
                  <Tooltip>
                    <TooltipTrigger asChild>
                      <Button
                        variant={outlineOpen ? "secondary" : "ghost"}
                        size="icon-sm"
                        aria-label="笔记目录"
                        onClick={() => setOutlineOpen((open) => !open)}
                      >
                        <ListTree className="size-3.5" />
                      </Button>
                    </TooltipTrigger>
                    <TooltipContent side="bottom">目录</TooltipContent>
                  </Tooltip>
                  {outlineOpen ? (
                    <div className="absolute top-full right-0 z-30 mt-1.5 w-56 rounded-card border border-border bg-popover p-1.5 shadow-overlay">
                      <p className="px-2 py-1 text-[11px] font-medium text-muted-foreground">
                        文内目录
                      </p>
                      <ul className="max-h-64 space-y-0.5 overflow-y-auto">
                        {outline.map((item, idx) => (
                          <li
                            key={`${item.line}-${idx}`}
                            style={{ paddingLeft: `${(item.level - 1) * 10}px` }}
                          >
                            <button
                              type="button"
                              onClick={() => {
                                setMode("edit")
                                setOutlineOpen(false)
                                requestAnimationFrame(() => {
                                  const editor = editorRef.current
                                  if (editor) {
                                    editor.focus()
                                    editor.scrollTop = item.line * 28
                                  }
                                })
                              }}
                              className="w-full cursor-pointer truncate rounded-control px-2 py-1 text-left text-caption text-muted-foreground transition-colors hover:bg-surface-soft hover:text-foreground"
                            >
                              {item.text}
                            </button>
                          </li>
                        ))}
                      </ul>
                    </div>
                  ) : null}
                </div>
              ) : null}

              <Tooltip>
                <TooltipTrigger asChild>
                  <Button
                    variant="ghost"
                    size="icon-sm"
                    aria-label="删除笔记"
                    onClick={() =>
                      setDeleteTarget({
                        id: draft.noteId,
                        title: draft.title || "未命名笔记",
                      })
                    }
                  >
                    <Trash2 className="size-3.5 text-muted-foreground hover:text-danger" />
                  </Button>
                </TooltipTrigger>
                <TooltipContent side="bottom">删除笔记</TooltipContent>
              </Tooltip>
            </div>
          ) : null}
        </header>

        {saveState === "conflict" ? (
          <div className="flex shrink-0 flex-wrap items-center justify-between gap-2 border-b border-warning/40 bg-warning/10 px-4 py-2 text-caption text-warning">
            <span className="inline-flex items-center gap-2">
              <AlertTriangle className="size-3.5" />
              这份笔记在别处被修改过（如主持人同步了内容），请载入最新版本。
            </span>
            <Button
              variant="secondary"
              size="sm"
              className="h-7"
              loading={reloading}
              onClick={() => void handleReloadConflict()}
            >
              载入最新
            </Button>
          </div>
        ) : null}

        {!draft ? (
          <div className="flex flex-1 items-center justify-center p-6">
            <EmptyState
              icon={StickyNote}
              title="还没有打开的笔记"
              description="随时记下时间线、人物动机与疑点，输入即自动保存。"
              action={
                <Button
                  variant="primary"
                  size="sm"
                  loading={creating}
                  onClick={() => void handleQuickCreate()}
                >
                  <Plus className="size-4" />
                  新建笔记
                </Button>
              }
            />
          </div>
        ) : (
          <div className="min-h-0 flex-1 overflow-y-auto">
            <div className="flex min-h-full w-full flex-col px-6 py-6 lg:px-10 xl:px-12">
              <input
                ref={titleInputRef}
                type="text"
                value={draft.title}
                onChange={(event) => updateDraft({ title: event.target.value })}
                onKeyDown={(event) => {
                  if (event.key === "Enter") {
                    event.preventDefault()
                    setMode("edit")
                    editorRef.current?.focus()
                  }
                }}
                placeholder="无标题笔记"
                className="w-full border-0 bg-transparent text-2xl font-semibold tracking-tight text-foreground outline-none placeholder:text-muted-foreground/45"
              />

              <div className="mt-4 flex min-h-0 flex-1 flex-col">
                {mode === "edit" ? (
                  <textarea
                    ref={editorRef}
                    value={draft.content}
                    onChange={(event) =>
                      updateDraft({ content: event.target.value })
                    }
                    placeholder="开始记录推理思路、时间线或嫌疑人疑点…（支持 Markdown，自动保存）"
                    className="min-h-[420px] w-full flex-1 resize-none border-0 bg-transparent text-[15px] leading-7 text-foreground outline-none placeholder:text-muted-foreground/45"
                  />
                ) : draft.content.trim() ? (
                  <div className="pb-12">
                    <Markdown content={draft.content} />
                  </div>
                ) : (
                  <div className="py-12">
                    <EmptyState
                      className="border-0"
                      icon={FileText}
                      title="正文还是空的"
                      description="切回「编辑」模式即可开始记录。"
                    />
                  </div>
                )}
              </div>
            </div>
          </div>
        )}
      </section>

      <Dialog
        open={deleteTarget !== null}
        onOpenChange={(open) => {
          if (!open) setDeleteTarget(null)
        }}
      >
        <DialogContent>
          <DialogHeader>
            <DialogTitle>删除这份笔记？</DialogTitle>
            <DialogDescription>
              「{deleteTarget?.title}」会被永久删除，无法恢复。
            </DialogDescription>
          </DialogHeader>
          <DialogFooter>
            <Button
              variant="ghost"
              size="sm"
              onClick={() => setDeleteTarget(null)}
            >
              取消
            </Button>
            <Button
              variant="danger"
              size="sm"
              loading={deleting}
              onClick={() => void confirmDelete()}
            >
              确认删除
            </Button>
          </DialogFooter>
        </DialogContent>
      </Dialog>

      {/* AI 总结笔记弹窗 */}
      <Dialog
        open={aiDialogOpen}
        onOpenChange={(open) => {
          if (!aiRunning) setAiDialogOpen(open)
        }}
      >
        <DialogContent className="sm:max-w-lg">
          <DialogHeader>
            <DialogTitle className="flex items-center gap-2">
              <Sparkles className="size-4 text-accent" />
              AI 自动总结笔记
            </DialogTitle>
            <DialogDescription>
              使用主持人同级推理模型，仅基于你的个人已解锁线索与可见讨论整理笔记（不剧透）。
            </DialogDescription>
          </DialogHeader>

          <div className="space-y-4 py-1">
            {/* 总结范围 */}
            <div className="space-y-2">
              <label className="text-caption font-medium text-foreground">
                总结范围
              </label>
              <div className="grid grid-cols-2 gap-2">
                <button
                  type="button"
                  disabled={aiRunning}
                  onClick={() => setAiScope("full")}
                  className={cn(
                    "cursor-pointer rounded-control border px-3 py-2 text-left text-caption transition-colors",
                    aiScope === "full"
                      ? "border-primary bg-primary/10 font-medium text-foreground"
                      : "border-border bg-surface-soft/50 text-muted-foreground hover:text-foreground",
                  )}
                >
                  <div>全量进度总结</div>
                  <div className="mt-0.5 text-[11px] font-normal text-muted-foreground">
                    截至第 {Math.max(0, currentAct)} 章的全部线索与讨论
                  </div>
                </button>
                <button
                  type="button"
                  disabled={aiRunning || unlockedActs.length === 0}
                  onClick={() => {
                    setAiScope("chapters")
                    if (aiActs.length === 0 && currentAct >= 0) {
                      setAiActs([currentAct])
                    }
                  }}
                  className={cn(
                    "cursor-pointer rounded-control border px-3 py-2 text-left text-caption transition-colors",
                    aiScope === "chapters"
                      ? "border-primary bg-primary/10 font-medium text-foreground"
                      : "border-border bg-surface-soft/50 text-muted-foreground hover:text-foreground",
                  )}
                >
                  <div>指定章节划重点</div>
                  <div className="mt-0.5 text-[11px] font-normal text-muted-foreground">
                    仅注入勾选章节的个人剧本原文
                  </div>
                </button>
              </div>
            </div>

            {/* 指定章节多选 + 附带讨论开关 */}
            {aiScope === "chapters" ? (
              <div className="space-y-2 rounded-control border border-border/80 bg-surface-soft/40 p-3">
                <div className="flex items-center justify-between gap-2">
                  <span className="text-[12px] font-medium text-foreground">
                    选择要划重点的章节（可多选）
                  </span>
                  {currentAct >= 0 ? (
                    <button
                      type="button"
                      disabled={aiRunning}
                      onClick={() => setAiActs([currentAct])}
                      className="cursor-pointer text-[11px] text-primary hover:underline"
                    >
                      仅当前章（第 {currentAct} 章）
                    </button>
                  ) : null}
                </div>
                <div className="flex flex-wrap gap-1.5">
                  {unlockedActs.map((act) => {
                    const checked = aiActs.includes(act)
                    return (
                      <button
                        key={act}
                        type="button"
                        disabled={aiRunning}
                        onClick={() =>
                          setAiActs((prev) =>
                            prev.includes(act)
                              ? prev.filter((item) => item !== act)
                              : [...prev, act].sort((a, b) => a - b),
                          )
                        }
                        className={cn(
                          "cursor-pointer rounded-full border px-2.5 py-0.5 text-[12px] transition-colors",
                          checked
                            ? "border-primary bg-primary text-primary-foreground"
                            : "border-border bg-background text-muted-foreground hover:border-foreground/30 hover:text-foreground",
                        )}
                      >
                        第 {act} 章
                      </button>
                    )
                  })}
                </div>
                <label className="flex cursor-pointer items-center gap-2 pt-1 text-[12px] text-muted-foreground select-none">
                  <input
                    type="checkbox"
                    disabled={aiRunning}
                    checked={aiIncludeDiscussion}
                    onChange={(event) =>
                      setAiIncludeDiscussion(event.target.checked)
                    }
                    className="size-3.5 accent-primary"
                  />
                  附带所选章节的讨论记录（默认仅看剧本/线索原文，更省 token）
                </label>
              </div>
            ) : null}

            {/* 写入方式 */}
            <div className="flex items-center gap-3 text-caption">
              <span className="text-muted-foreground">写入方式：</span>
              <label className="flex cursor-pointer items-center gap-1.5">
                <input
                  type="radio"
                  name="ai-note-write-mode"
                  disabled={aiRunning}
                  checked={aiWriteMode === "new"}
                  onChange={() => setAiWriteMode("new")}
                  className="accent-primary"
                />
                <span>新建笔记</span>
              </label>
              <label
                className={cn(
                  "flex items-center gap-1.5",
                  selectedId
                    ? "cursor-pointer"
                    : "cursor-not-allowed opacity-50",
                )}
              >
                <input
                  type="radio"
                  name="ai-note-write-mode"
                  disabled={aiRunning || !selectedId}
                  checked={aiWriteMode === "append"}
                  onChange={() => setAiWriteMode("append")}
                  className="accent-primary"
                />
                <span>追加到当前笔记</span>
              </label>
            </div>

            {/* 可选自定义提示词 */}
            <div className="space-y-1.5">
              <label className="text-caption font-medium text-foreground">
                自定义提示词（可选，留空直接按默认模板整理）
              </label>
              <textarea
                rows={3}
                disabled={aiRunning}
                value={aiPrompt}
                onChange={(event) => setAiPrompt(event.target.value)}
                placeholder="例如：重点整理 11 月 1 日晚 20:00–24:00 每个人的行踪与钥匙去向…"
                className="w-full resize-none rounded-control border border-border bg-background px-3 py-2 text-caption text-foreground outline-none placeholder:text-muted-foreground/70 focus:border-primary/60 focus:ring-1 focus:ring-ring/40"
              />
              <div className="flex flex-wrap gap-1.5">
                {NOTE_SUMMARY_PRESETS.map((preset) => (
                  <button
                    key={preset.label}
                    type="button"
                    disabled={aiRunning}
                    onClick={() => setAiPrompt(preset.prompt)}
                    className="cursor-pointer rounded-full border border-border/80 bg-surface-soft/60 px-2.5 py-0.5 text-[11px] text-muted-foreground transition-colors hover:border-accent/50 hover:text-foreground"
                  >
                    {preset.label}
                  </button>
                ))}
              </div>
            </div>
          </div>

          <DialogFooter>
            <Button
              variant="ghost"
              size="sm"
              disabled={aiRunning}
              onClick={() => setAiDialogOpen(false)}
            >
              取消
            </Button>
            <Button
              size="sm"
              loading={aiRunning}
              disabled={
                !onAiSummarize ||
                (aiScope === "chapters" && aiActs.length === 0)
              }
              onClick={async () => {
                if (!onAiSummarize) return
                if (aiScope === "chapters" && aiActs.length === 0) {
                  toast.warning("请至少选择一个已解锁章节")
                  return
                }
                setAiRunning(true)
                try {
                  if (aiWriteMode === "append") {
                    await flushSave()
                  }
                  const res = await onAiSummarize({
                    scope: aiScope,
                    acts: aiScope === "chapters" ? aiActs : undefined,
                    include_discussion:
                      aiScope === "chapters" ? aiIncludeDiscussion : false,
                    prompt: aiPrompt.trim(),
                    mode: aiWriteMode,
                    target_note_id:
                      aiWriteMode === "append" ? selectedId : undefined,
                  })
                  if (!mountedRef.current) return
                  const nextDraft: NoteDraft = {
                    noteId: res.note.id,
                    title: res.note.title,
                    content: res.note.content,
                    revision: res.note.revision,
                  }
                  draftRef.current = nextDraft
                  dirtyRef.current = false
                  conflictRef.current = false
                  setSelectedId(res.note.id)
                  setDraft(nextDraft)
                  setSaveState("saved")
                  setMode("preview")
                  setAiDialogOpen(false)
                  const extras: string[] = []
                  if (res.inspected_images.length > 0) {
                    extras.push(`已查看 ${res.inspected_images.length} 张图片线索`)
                  }
                  if (res.trimmed_messages > 0) {
                    extras.push(
                      `上下文较长，已自动折叠最早 ${res.trimmed_messages} 条闲聊`,
                    )
                  }
                  toast.success(
                    aiWriteMode === "append"
                      ? `已将 AI 总结追加到「${res.note.title}」`
                      : `已生成笔记「${res.note.title}」`,
                    extras.length > 0
                      ? { description: extras.join(" · ") }
                      : undefined,
                  )
                } catch (err) {
                  const copy = describeError(err)
                  toast.error(copy.title, { description: copy.description })
                } finally {
                  if (mountedRef.current) setAiRunning(false)
                }
              }}
            >
              <Sparkles className="size-3.5" />
              {aiRunning ? "正在推理整理…" : "开始总结"}
            </Button>
          </DialogFooter>
        </DialogContent>
      </Dialog>
    </div>
  )
}

function FormatIconButton({
  label,
  onClick,
  children,
}: {
  label: string
  onClick: () => void
  children: React.ReactNode
}) {
  return (
    <Tooltip>
      <TooltipTrigger asChild>
        <button
          type="button"
          aria-label={label}
          onClick={onClick}
          className="grid size-7 cursor-pointer place-items-center rounded-control text-muted-foreground transition-colors hover:bg-surface-soft hover:text-foreground"
        >
          {children}
        </button>
      </TooltipTrigger>
      <TooltipContent side="bottom">{label}</TooltipContent>
    </Tooltip>
  )
}

function NoteSaveBadge({
  state,
  onRetry,
}: {
  state: SaveState
  onRetry: () => void
}) {
  if (state === "saving") {
    return (
      <span className="inline-flex items-center gap-1 px-1.5 text-[11px] text-muted-foreground">
        <Loader2 className="size-3 animate-spin" />
        保存中
      </span>
    )
  }
  if (state === "saved") {
    return (
      <span className="inline-flex items-center gap-1 px-1.5 text-[11px] text-muted-foreground/80">
        <Check className="size-3 text-success" />
        已保存
      </span>
    )
  }
  if (state === "error") {
    return (
      <button
        type="button"
        onClick={onRetry}
        className="inline-flex cursor-pointer items-center gap-1 rounded-control px-1.5 py-0.5 text-[11px] text-danger hover:bg-danger/10"
      >
        <CloudOff className="size-3" />
        重试保存
      </button>
    )
  }
  if (state === "conflict") {
    return (
      <span className="inline-flex items-center gap-1 px-1.5 text-[11px] text-warning">
        <AlertTriangle className="size-3" />
        版本冲突
      </span>
    )
  }
  return null
}
