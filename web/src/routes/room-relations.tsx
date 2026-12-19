import { ReactFlowProvider } from "@xyflow/react"
import { useMemo } from "react"
import { useParams } from "react-router-dom"

import { ErrorState, LoadingState } from "@/components/common/states"
import { RelationBoardPage } from "@/components/relations/relation-board-page"
import {
  useAcceptRoomRelationSuggestion,
  useAiSummarizeRoomRelationBoard,
  useDismissRoomRelationSuggestion,
  useRoomRelationBoard,
  useRoomRelationSuggestions,
  useUpdateRoomRelationBoard,
} from "@/lib/queries"
import { useRoomStore } from "@/lib/room-store"

export function RoomRelationsRoute() {
  const { roomId = "" } = useParams()
  const room = useRoomStore((state) => state.state)
  const enabled = Boolean(roomId) && room?.status === "active"
  const board = useRoomRelationBoard(roomId, enabled)
  const suggestions = useRoomRelationSuggestions(roomId, enabled)
  const updateBoard = useUpdateRoomRelationBoard(roomId)
  const acceptSuggestion = useAcceptRoomRelationSuggestion(roomId)
  const dismissSuggestion = useDismissRoomRelationSuggestion(roomId)
  const aiSummarize = useAiSummarizeRoomRelationBoard(roomId)

  const players = useMemo(
    () =>
      Object.entries(room?.player_names ?? {})
        .map(([pid, name]) => {
          const owner = room?.role_owners[pid]
          return {
            pid: Number(pid),
            name: owner ? `${name} · ${owner}` : name,
          }
        })
        .sort((left, right) => left.pid - right.pid),
    [room?.player_names, room?.role_owners],
  )

  if (!enabled) return null

  if (board.isPending) {
    return <LoadingState label="载入人物关系板" className="h-full" />
  }

  if (board.isError || !board.data) {
    return (
      <div className="px-4 py-6 lg:px-8">
        <ErrorState
          error={board.error}
          onRetry={() => void board.refetch()}
        />
      </div>
    )
  }

  return (
    <ReactFlowProvider>
      <RelationBoardPage
        key={roomId}
        initialBoard={board.data}
        players={players}
        title="私人人物关系板"
        breadcrumb={{ to: `/rooms/${roomId}/host`, label: "联机房间" }}
        currentAct={room?.status === "active" ? room.current_act : -1}
        suggestions={suggestions.data ?? []}
        onAcceptSuggestion={async (suggestionId, payload) =>
          (await acceptSuggestion.mutateAsync({ suggestionId, payload })).board
        }
        onDismissSuggestion={async (suggestionId) => {
          await dismissSuggestion.mutateAsync(suggestionId)
        }}
        onAiSummarize={(payload) => aiSummarize.mutateAsync(payload)}
        onReload={async () => (await board.refetch()).data ?? null}
        onSave={(payload) => updateBoard.mutateAsync(payload)}
      />
    </ReactFlowProvider>
  )
}
