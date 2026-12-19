import { useParams } from "react-router-dom"

import { NotesWorkspace } from "@/components/notes/notes-workspace"
import { api } from "@/lib/api"
import {
  useAiSummarizeNotes,
  useCreateNote,
  useDeleteNote,
  useNotes,
  useSession,
  useUpdateNote,
} from "@/lib/queries"

export function SessionNotesRoute() {
  const { sid = "" } = useParams()
  const session = useSession(sid)
  const notes = useNotes(sid, "")
  const createNote = useCreateNote(sid)
  const updateNote = useUpdateNote(sid)
  const deleteNote = useDeleteNote(sid)
  const aiSummarize = useAiSummarizeNotes(sid)

  if (!sid) return null

  const state = session.data
  const aiDisabledReason = !state?.started
    ? "请先选择角色开局"
    : !state.agent_ready
      ? "模型尚未配置就绪，请先前往「设置」检查 API"
      : undefined

  return (
    <NotesWorkspace
      notes={notes.data ?? []}
      isLoading={notes.isPending}
      isError={notes.isError}
      error={notes.error}
      currentAct={state?.started ? state.current_act : -1}
      aiDisabledReason={aiDisabledReason}
      onRetry={() => void notes.refetch()}
      onCreate={(title) => createNote.mutateAsync({ title, content: "" })}
      onSave={(noteId, payload) =>
        updateNote.mutateAsync({ noteId, payload })
      }
      onDelete={async (noteId) => {
        await deleteNote.mutateAsync(noteId)
      }}
      onReloadNote={async (noteId) => {
        const latest = await api.getNote(sid, noteId)
        void notes.refetch()
        return latest
      }}
      onAiSummarize={(payload) => aiSummarize.mutateAsync(payload)}
    />
  )
}
