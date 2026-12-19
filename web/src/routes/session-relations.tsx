import { ReactFlowProvider } from "@xyflow/react"
import { useParams } from "react-router-dom"

import { ErrorState, LoadingState } from "@/components/common/states"
import { RelationBoardPage } from "@/components/relations/relation-board-page"
import {
  useAcceptRelationSuggestion,
  useAiSummarizeRelationBoard,
  useBootstrap,
  useDismissRelationSuggestion,
  useRelationBoard,
  useRelationSuggestions,
  useSession,
  useUpdateRelationBoard,
} from "@/lib/queries"

export function SessionRelationsRoute() {
  const { sid = "" } = useParams()
  const session = useSession(sid)
  const board = useRelationBoard(sid)
  const suggestions = useRelationSuggestions(sid)
  const bootstrap = useBootstrap(sid)
  const updateBoard = useUpdateRelationBoard(sid)
  const acceptSuggestion = useAcceptRelationSuggestion(sid)
  const dismissSuggestion = useDismissRelationSuggestion(sid)
  const aiSummarize = useAiSummarizeRelationBoard(sid)

  if (!sid) return null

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

  const state = session.data
  const aiDisabledReason = !state?.started
    ? "请先选择角色开局"
    : !state.agent_ready
      ? "模型尚未配置就绪，请先前往「设置」检查 API"
      : undefined

  return (
    <ReactFlowProvider>
      <RelationBoardPage
        key={sid}
        initialBoard={board.data}
        players={bootstrap.data?.players ?? []}
        title="私人人物关系板"
        breadcrumb={{ to: "/sessions", label: "主界面" }}
        currentAct={state?.started ? state.current_act : -1}
        aiDisabledReason={aiDisabledReason}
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
