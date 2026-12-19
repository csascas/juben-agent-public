import { NotesWorkspace } from "@/components/notes/notes-workspace"
import { api } from "@/lib/api"
import type { RoomState } from "@/lib/api-types"
import { useAuth } from "@/lib/auth"
import {
  useAiSummarizeRoomNotes,
  useCreateRoomNote,
  useDeleteRoomNote,
  useRoomNotes,
  useUpdateRoomNote,
} from "@/lib/queries"

export function RoomNotes({ room }: { room: RoomState }) {
  const { user } = useAuth()
  const notes = useRoomNotes(room.room_id)
  const createNote = useCreateRoomNote(room.room_id)
  const updateNote = useUpdateRoomNote(room.room_id)
  const deleteNote = useDeleteRoomNote(room.room_id)
  const aiSummarize = useAiSummarizeRoomNotes(room.room_id)

  const username = user?.username ?? ""
  const hasRole = Boolean(
    username && Object.values(room.role_owners ?? {}).includes(username),
  )
  const aiDisabledReason =
    room.status !== "active"
      ? "房间开局后可使用 AI 总结笔记"
      : !hasRole
        ? "旁观者没有专属角色线索，认领角色后可使用"
        : undefined

  return (
    <NotesWorkspace
      notes={notes.data ?? []}
      isLoading={notes.isPending}
      isError={notes.isError}
      error={notes.error}
      currentAct={room.status === "active" ? room.current_act : -1}
      aiDisabledReason={aiDisabledReason}
      footerHint="私人笔记仅对你自己可见，其他玩家读不到。"
      onRetry={() => void notes.refetch()}
      onCreate={(title) => createNote.mutateAsync({ title, content: "" })}
      onSave={(noteId, payload) =>
        updateNote.mutateAsync({ noteId, payload })
      }
      onDelete={async (noteId) => {
        await deleteNote.mutateAsync(noteId)
      }}
      onReloadNote={async (noteId) => {
        const latest = await api.getRoomNote(room.room_id, noteId)
        void notes.refetch()
        return latest
      }}
      onAiSummarize={(payload) => aiSummarize.mutateAsync(payload)}
    />
  )
}
