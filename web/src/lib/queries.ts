import {
  useMutation,
  useQueries,
  useQuery,
  useQueryClient,
  type QueryClient,
} from "@tanstack/react-query"

import { api, ApiError, NetworkError } from "./api"
import type {
  ConfigSaveRequest,
  NoteAiSummaryRequest,
  NoteCreateRequest,
  NoteUpdateRequest,
  RelationBoardAiSummaryRequest,
  RelationBoardSuggestionAcceptRequest,
  RelationBoardUpdateRequest,
  SaveCreateRequest,
  SessionCreateRequest,
  UsageRecordsQuery,
  UsageWindow,
} from "./api-types"
import { useRoomStore } from "./room-store"

export const qk = {
  health: ["health"] as const,
  configStatus: ["config-status"] as const,
  config: ["config"] as const,
  usageSummary: (window: UsageWindow, username: string) =>
    ["usage", "summary", window, username] as const,
  usageTimeseries: (window: UsageWindow, username: string) =>
    ["usage", "timeseries", window, username] as const,
  usageRecords: (params: UsageRecordsQuery) =>
    ["usage", "records", params] as const,
  sessions: ["sessions"] as const,
  session: (sid: string) => ["sessions", sid] as const,
  relationBoard: (sid: string) =>
    ["sessions", sid, "relation-board"] as const,
  relationSuggestions: (sid: string) =>
    ["sessions", sid, "relation-board", "suggestions"] as const,
  bootstrap: (sid: string) => ["sessions", sid, "bootstrap"] as const,
  contextCompaction: (sid: string) =>
    ["sessions", sid, "context-compaction"] as const,
  clue: (sid: string, act: number) => ["sessions", sid, "clues", act] as const,
  notes: (sid: string, query: string) => ["sessions", sid, "notes", query] as const,
  saves: (sid: string) => ["sessions", sid, "saves"] as const,
  note: (sid: string, noteId: string) =>
    ["sessions", sid, "notes", "detail", noteId] as const,
}

export function useHealth() {
  return useQuery({
    queryKey: qk.health,
    queryFn: api.health,
    refetchInterval: 15_000,
    retry: false,
  })
}

export function useConfigStatus() {
  return useQuery({
    queryKey: qk.configStatus,
    queryFn: api.configStatus,
    retry: false,
  })
}

export function useConfig() {
  return useQuery({ queryKey: qk.config, queryFn: api.getConfig, retry: false })
}

export function useSaveConfig() {
  const client = useQueryClient()
  return useMutation({
    mutationFn: (payload: ConfigSaveRequest) => api.saveConfig(payload),
    onSuccess: () => {
      void client.invalidateQueries({ queryKey: qk.config })
      void client.invalidateQueries({ queryKey: qk.configStatus })
      void client.invalidateQueries({ queryKey: qk.health })
      // 客户端换了，已开局会话的 agent_ready 会变，状态要重取
      void client.invalidateQueries({ queryKey: qk.sessions })
    },
  })
}

export function useModelList() {
  const client = useQueryClient()
  return useMutation({
    mutationFn: (payload: ConfigSaveRequest) => api.listModels(payload),
    onSettled: () => {
      void client.invalidateQueries({ queryKey: qk.health })
      void client.invalidateQueries({ queryKey: qk.configStatus })
    },
  })
}

export function useTestConfig() {
  const client = useQueryClient()
  return useMutation({
    mutationFn: (payload?: ConfigSaveRequest) => api.testConfig(payload ?? {}),
    onSettled: () => {
      void client.invalidateQueries({ queryKey: qk.health })
      void client.invalidateQueries({ queryKey: qk.configStatus })
    },
  })
}

export function useUsageSummary(window: UsageWindow, username: string) {
  return useQuery({
    queryKey: qk.usageSummary(window, username),
    queryFn: () => api.usageSummary(window, username),
    retry: false,
  })
}

export function useUsageTimeseries(window: UsageWindow, username: string) {
  return useQuery({
    queryKey: qk.usageTimeseries(window, username),
    queryFn: () => api.usageTimeseries(window, username),
    retry: false,
  })
}

export function useUsageRecords(params: UsageRecordsQuery) {
  return useQuery({
    queryKey: qk.usageRecords(params),
    queryFn: () => api.usageRecords(params),
    retry: false,
    placeholderData: (previous) => previous,
  })
}

export function useSessions() {
  return useQuery({ queryKey: qk.sessions, queryFn: api.listSessions })
}

/** 剧本库列表（项目根目录下的所有剧本）。 */
export function useScripts() {
  return useQuery({
    queryKey: ["scripts"] as const,
    queryFn: api.listScripts,
    staleTime: 5 * 60_000,
  })
}

/**
 * 把目录名换成剧本显示名（如 `juben` → `猫岛谋杀循环`）。
 *
 * 后端列表接口只回 `script_root`，显示名在剧本库里；查不到就退回目录名。
 */
export function useScriptName(scriptRoot: string | undefined): string {
  const scripts = useScripts()
  if (!scriptRoot) return ""
  return (
    scripts.data?.find((item) => item.script_root === scriptRoot)?.name ??
    scriptRoot
  )
}

export function useSession(sid: string | undefined) {
  return useQuery({
    queryKey: qk.session(sid ?? ""),
    queryFn: () => api.getSession(sid as string),
    enabled: Boolean(sid),
  })
}

export function useRelationBoard(sid: string | undefined) {
  return useQuery({
    queryKey: qk.relationBoard(sid ?? ""),
    queryFn: ({ signal }) => api.getRelationBoard(sid as string, signal),
    enabled: Boolean(sid),
    retry: false,
  })
}

export function useUpdateRelationBoard(sid: string) {
  const client = useQueryClient()
  return useMutation({
    mutationFn: (payload: RelationBoardUpdateRequest) =>
      api.updateRelationBoard(sid, payload),
    onSuccess: (board) => {
      client.setQueryData(qk.relationBoard(sid), board)
    },
  })
}

export function useRelationSuggestions(sid: string | undefined) {
  return useQuery({
    queryKey: qk.relationSuggestions(sid ?? ""),
    queryFn: ({ signal }) => api.listRelationSuggestions(sid as string, signal),
    enabled: Boolean(sid),
    retry: false,
  })
}

export function useAcceptRelationSuggestion(sid: string) {
  const client = useQueryClient()
  return useMutation({
    mutationFn: (
      arg:
        | string
        | { suggestionId: string; payload?: RelationBoardSuggestionAcceptRequest },
    ) =>
      typeof arg === "string"
        ? api.acceptRelationSuggestion(sid, arg)
        : api.acceptRelationSuggestion(sid, arg.suggestionId, arg.payload),
    onSuccess: (result) => {
      client.setQueryData(qk.relationBoard(sid), result.board)
      void client.invalidateQueries({ queryKey: qk.relationSuggestions(sid) })
    },
  })
}

export function useDismissRelationSuggestion(sid: string) {
  const client = useQueryClient()
  return useMutation({
    mutationFn: (suggestionId: string) =>
      api.dismissRelationSuggestion(sid, suggestionId),
    onSuccess: () => {
      void client.invalidateQueries({ queryKey: qk.relationSuggestions(sid) })
    },
  })
}

export function useBootstrap(sid: string | undefined) {
  return useQuery({
    queryKey: qk.bootstrap(sid ?? ""),
    queryFn: () => api.bootstrap(sid as string),
    enabled: Boolean(sid),
  })
}

export function useSessionContextCompaction(sid: string | undefined) {
  return useQuery({
    queryKey: qk.contextCompaction(sid ?? ""),
    queryFn: () => api.getSessionContextCompaction(sid as string),
    enabled: Boolean(sid),
    retry: false,
  })
}

export function useUpdateSessionContextCompaction(sid: string) {
  const client = useQueryClient()
  return useMutation({
    mutationFn: (limit: number) =>
      api.updateSessionContextCompaction(sid, limit),
    onSuccess: (status) => {
      client.setQueryData(qk.contextCompaction(sid), status)
    },
  })
}

export function useCompressSessionContext(sid: string) {
  const client = useQueryClient()
  return useMutation({
    mutationFn: (scope: "host" | "players" | "all") =>
      api.compressSessionContext(sid, scope),
    onSuccess: () => {
      // 后端会往讨论流里写一条 system 提示，重取会话才能看到
      void client.invalidateQueries({ queryKey: qk.session(sid) })
      void client.invalidateQueries({ queryKey: qk.contextCompaction(sid) })
    },
  })
}

export function useUndoSessionContext(sid: string) {
  const client = useQueryClient()
  return useMutation({
    mutationFn: (scope: "host" | "players" | "all") =>
      api.undoSessionContext(sid, scope),
    onSuccess: () => {
      void client.invalidateQueries({ queryKey: qk.session(sid) })
      void client.invalidateQueries({ queryKey: qk.contextCompaction(sid) })
    },
  })
}

/**
 * 批量取多个会话的 bootstrap，只为了列表页的章节进度。
 *
 * 列表接口不回 `max_act`，又不想动后端，就先在前端补：会话数上限 32，
 * 这点并发请求可以接受，而且结果会被 react-query 缓存复用。
 */
export function useSessionBootstraps(sids: string[]) {
  return useQueries({
    queries: sids.map((sid) => ({
      queryKey: qk.bootstrap(sid),
      queryFn: () => api.bootstrap(sid),
      staleTime: 5 * 60_000,
      retry: false,
    })),
  })
}

export function useClueChapter(
  sid: string | undefined,
  act: number | undefined,
  options?: { enabled?: boolean },
) {
  return useQuery({
    queryKey: qk.clue(sid ?? "", act ?? -1),
    queryFn: ({ signal }) => api.getClueChapter(sid as string, act as number, signal),
    enabled: Boolean(sid) && act !== undefined && (options?.enabled ?? true),
    retry: false,
  })
}

/**
 * 批量取已解锁章节的标题，供右侧面板的「章节速览」用。
 *
 * 后端没有章节清单接口（`clues/{act}` 一次只回一章），所以在前端并发补拉；
 * 章数不多、结果会被 react-query 缓存，本地服务开销可以忽略。
 */
export function useChapterTitles(sid: string | undefined, acts: number[]) {
  return useQueries({
    queries: acts.map((act) => ({
      queryKey: qk.clue(sid ?? "", act),
      queryFn: () => api.getClueChapter(sid as string, act),
      enabled: Boolean(sid),
      staleTime: 5 * 60_000,
      retry: false,
    })),
  })
}

export function useNotes(sid: string | undefined, query: string) {
  return useQuery({
    queryKey: qk.notes(sid ?? "", query),
    queryFn: () => api.listNotes(sid as string, query),
    enabled: Boolean(sid),
    placeholderData: (previous) => previous,
  })
}

export function useCreateSession() {
  const client = useQueryClient()
  return useMutation({
    mutationFn: (payload: SessionCreateRequest) => api.createSession(payload),
    onSuccess: () => {
      void client.invalidateQueries({ queryKey: qk.sessions })
    },
  })
}

export function useDeleteSession() {
  const client = useQueryClient()
  return useMutation({
    mutationFn: (sid: string) => api.deleteSession(sid),
    onSuccess: (_data, sid) => {
      void client.invalidateQueries({ queryKey: qk.sessions })
      client.removeQueries({ queryKey: qk.session(sid) })
      client.removeQueries({ queryKey: qk.bootstrap(sid) })
      client.removeQueries({ queryKey: qk.relationBoard(sid) })
    },
  })
}

export function usePersonas() {
  return useQuery({
    queryKey: ["personas"] as const,
    queryFn: api.listPersonas,
    staleTime: 30 * 60_000,
  })
}

export function useStartSession(sid: string) {
  const client = useQueryClient()
  return useMutation({
    mutationFn: (
      input: number | { human_pid: number; ai_personas?: Record<string, string> | null },
    ) =>
      api.startSession(
        sid,
        typeof input === "number" ? { human_pid: input } : input,
      ),
    onSuccess: () => {
      void client.invalidateQueries({ queryKey: qk.session(sid) })
      void client.invalidateQueries({ queryKey: qk.bootstrap(sid) })
      void client.invalidateQueries({ queryKey: qk.sessions })
    },
  })
}

export function useSaves(sid: string | undefined, enabled = true) {
  return useQuery({
    queryKey: qk.saves(sid ?? ""),
    queryFn: ({ signal }) => api.listSaves(sid as string, signal),
    enabled: Boolean(sid) && enabled,
  })
}

export function useCreateSave(sid: string) {
  const client = useQueryClient()
  return useMutation({
    mutationFn: (payload: SaveCreateRequest) => api.createSave(sid, payload),
    onSuccess: (data) => {
      client.setQueryData(qk.saves(sid), data)
    },
  })
}

export function useLoadSave(sid: string) {
  const client = useQueryClient()
  return useMutation({
    mutationFn: (saveId: string) => api.loadSave(sid, saveId),
    onSuccess: () => {
      // 读档会整体替换会话状态（章节、讨论记录、线索解锁），全部失效重取
      void client.invalidateQueries({ queryKey: ["sessions", sid] })
    },
  })
}

export function useDeleteSave(sid: string) {
  const client = useQueryClient()
  return useMutation({
    mutationFn: (saveId: string) => api.deleteSave(sid, saveId),
    onSuccess: () => {
      void client.invalidateQueries({ queryKey: qk.saves(sid) })
    },
  })
}

export function useManualAdvanceSession(sid: string) {
  const client = useQueryClient()
  return useMutation({
    mutationFn: (reason?: string) => api.manualAdvanceSession(sid, reason ?? ""),
    onSuccess: () => {
      void client.invalidateQueries({ queryKey: ["sessions", sid] })
      void client.invalidateQueries({ queryKey: qk.sessions })
    },
  })
}

function syncNotesToSession(client: QueryClient, sid: string) {
  void client.invalidateQueries({ queryKey: ["sessions", sid], exact: false })
}

export function useCreateNote(sid: string) {
  const client = useQueryClient()
  return useMutation({
    mutationFn: (payload: NoteCreateRequest) => api.createNote(sid, payload),
    onSuccess: () => {
      void client.invalidateQueries({ queryKey: ["sessions", sid, "notes"] })
      syncNotesToSession(client, sid)
    },
  })
}

export function useUpdateNote(sid: string) {
  const client = useQueryClient()
  return useMutation({
    mutationFn: ({ noteId, payload }: { noteId: string; payload: NoteUpdateRequest }) =>
      api.updateNote(sid, noteId, payload),
    onSuccess: (note) => {
      client.setQueryData(qk.note(sid, note.id), note)
      void client.invalidateQueries({ queryKey: ["sessions", sid, "notes"] })
      syncNotesToSession(client, sid)
    },
  })
}

export function useDeleteNote(sid: string) {
  const client = useQueryClient()
  return useMutation({
    mutationFn: (noteId: string) => api.deleteNote(sid, noteId),
    onSuccess: (_data, noteId) => {
      client.removeQueries({ queryKey: qk.note(sid, noteId) })
      void client.invalidateQueries({ queryKey: ["sessions", sid, "notes"] })
      syncNotesToSession(client, sid)
    },
  })
}

export function useAiSummarizeNotes(sid: string) {
  const client = useQueryClient()
  return useMutation({
    mutationFn: (payload: NoteAiSummaryRequest) =>
      api.aiSummarizeNotes(sid, payload),
    onSuccess: (result) => {
      client.setQueryData(qk.note(sid, result.note.id), result.note)
      void client.invalidateQueries({ queryKey: ["sessions", sid, "notes"] })
      syncNotesToSession(client, sid)
    },
  })
}

export function useAiSummarizeRelationBoard(sid: string) {
  const client = useQueryClient()
  return useMutation({
    mutationFn: (payload: RelationBoardAiSummaryRequest) =>
      api.aiSummarizeRelationBoard(sid, payload),
    onSuccess: () => {
      void client.invalidateQueries({
        queryKey: qk.relationSuggestions(sid),
      })
    },
  })
}

/* ==================== 联机房间 ==================== */

export const roomKeys = {
  list: ["rooms"] as const,
  state: (roomId: string) => ["rooms", roomId] as const,
  clue: (roomId: string, act: number) => ["rooms", roomId, "clues", act] as const,
  relationBoard: (roomId: string) =>
    ["rooms", roomId, "relation-board"] as const,
  relationSuggestions: (roomId: string) =>
    ["rooms", roomId, "relation-board", "suggestions"] as const,
  contextCompaction: (roomId: string) =>
    ["rooms", roomId, "context-compaction"] as const,
  notes: (roomId: string) => ["rooms", roomId, "notes"] as const,
  saves: (roomId: string) => ["rooms", roomId, "saves"] as const,
}

export function useRooms() {
  return useQuery({
    queryKey: roomKeys.list,
    queryFn: api.listRooms,
    refetchInterval: 10_000,
  })
}

export function useCreateRoom() {
  const client = useQueryClient()
  return useMutation({
    mutationFn: (payload: SessionCreateRequest) => api.createRoom(payload),
    onSuccess: () => {
      void client.invalidateQueries({ queryKey: roomKeys.list })
    },
  })
}

export function useJoinRoom() {
  const client = useQueryClient()
  return useMutation({
    mutationFn: (code: string) => api.joinRoom(code),
    onSuccess: () => {
      void client.invalidateQueries({ queryKey: roomKeys.list })
    },
  })
}

/* 房间内的写操作都由事件流驱动界面更新，这里不需要额外失效缓存 */

export function useCreateRoomInvitation(roomId: string) {
  return useMutation({ mutationFn: () => api.createRoomInvitation(roomId) })
}

export function useUpdateRoomMember(roomId: string) {
  return useMutation({
    mutationFn: (payload: { role?: number | null; ready?: boolean }) =>
      api.updateRoomMember(roomId, payload),
  })
}

export function useLeaveRoom(roomId: string) {
  const client = useQueryClient()
  return useMutation({
    mutationFn: () => api.leaveRoom(roomId),
    onSuccess: () => {
      useRoomStore.getState().close()
      void client.invalidateQueries({ queryKey: roomKeys.list })
    },
  })
}

export function useStartRoom(roomId: string) {
  return useMutation({
    mutationFn: (aiPersonas?: Record<string, string> | null) =>
      api.startRoom(roomId, aiPersonas),
  })
}

export function useCloseRoom(roomId: string) {
  const client = useQueryClient()
  return useMutation({
    mutationFn: () => api.closeRoom(roomId),
    onSuccess: () => {
      void client.invalidateQueries({ queryKey: roomKeys.list })
    },
  })
}

export function useDeleteRoom() {
  const client = useQueryClient()
  return useMutation({
    mutationFn: (roomId: string) => api.deleteRoom(roomId),
    onSuccess: (_data, roomId) => {
      if (useRoomStore.getState().roomId === roomId) {
        useRoomStore.getState().close()
      }
      client.removeQueries({ queryKey: roomKeys.state(roomId) })
      void client.invalidateQueries({ queryKey: roomKeys.list })
    },
  })
}

export function useSendRoomMessage(roomId: string) {
  return useMutation({
    mutationFn: (payload: { message: string; client_message_id?: string }) =>
      api.sendRoomMessage(roomId, payload),
  })
}

export function useRoomHostTurn(roomId: string) {
  const client = useQueryClient()
  return useMutation({
    mutationFn: (payload: {
      message?: string
      opening?: boolean
      request_hint?: boolean
      client_message_id?: string
    }) => api.roomHostTurn(roomId, payload),
    onSettled: () => {
      void client.invalidateQueries({ queryKey: qk.health })
      void client.invalidateQueries({ queryKey: qk.configStatus })
    },
  })
}

export function useRoomAiTurn(roomId: string) {
  const client = useQueryClient()
  return useMutation({
    mutationFn: (payload: {
      player_id?: number | null
      ai_replies?: number
      mode?: "auto" | "all" | "single" | null
      max_speakers?: number
      client_message_id?: string
    }) => api.roomAiTurn(roomId, payload),
    onSettled: () => {
      void client.invalidateQueries({ queryKey: qk.health })
      void client.invalidateQueries({ queryKey: qk.configStatus })
    },
  })
}

export function useManualAdvanceRoom(roomId: string) {
  return useMutation({
    mutationFn: (reason?: string) => api.manualAdvanceRoom(roomId, reason ?? ""),
    onSuccess: () => {
      void useRoomStore.getState().refresh()
    },
  })
}

export function useCancelRoomTurn(roomId: string) {
  return useMutation({
    mutationFn: () => api.cancelRoomTurn(roomId),
  })
}

export function useRoomContextCompaction(roomId: string | undefined) {
  return useQuery({
    queryKey: roomKeys.contextCompaction(roomId ?? ""),
    queryFn: () => api.getRoomContextCompaction(roomId as string),
    enabled: Boolean(roomId),
    retry: false,
  })
}

export function useUpdateRoomContextCompaction(roomId: string) {
  const client = useQueryClient()
  return useMutation({
    mutationFn: (limit: number) =>
      api.updateRoomContextCompaction(roomId, limit),
    onSuccess: (status) => {
      client.setQueryData(roomKeys.contextCompaction(roomId), status)
    },
  })
}

export function useCompressRoomContext(roomId: string) {
  const client = useQueryClient()
  return useMutation({
    mutationFn: (scope: "host" | "players" | "all") =>
      api.compressRoomContext(roomId, scope),
    onSuccess: () => {
      void client.invalidateQueries({
        queryKey: roomKeys.contextCompaction(roomId),
      })
      // 房间靠事件流更新；这里再兜一次快照，保证 system 提示立刻可见
      void useRoomStore.getState().refresh()
    },
  })
}

export function useUndoRoomContext(roomId: string) {
  const client = useQueryClient()
  return useMutation({
    mutationFn: (scope: "host" | "players" | "all") =>
      api.undoRoomContext(roomId, scope),
    onSuccess: () => {
      void client.invalidateQueries({
        queryKey: roomKeys.contextCompaction(roomId),
      })
      void useRoomStore.getState().refresh()
    },
  })
}

export function useContextCompactionSettings(
  sessionId: string | undefined,
  roomId: string | undefined,
) {
  return useQuery({
    queryKey: roomId
      ? roomKeys.contextCompaction(roomId)
      : qk.contextCompaction(sessionId ?? ""),
    queryFn: () =>
      roomId
        ? api.getRoomContextCompaction(roomId)
        : api.getSessionContextCompaction(sessionId as string),
    enabled: Boolean(roomId || sessionId),
    retry: false,
  })
}

export function useUpdateContextCompactionSettings(
  sessionId: string | undefined,
  roomId: string | undefined,
) {
  const client = useQueryClient()
  return useMutation({
    mutationFn: (limit: number) =>
      roomId
        ? api.updateRoomContextCompaction(roomId, limit)
        : api.updateSessionContextCompaction(sessionId as string, limit),
    onSuccess: (status) => {
      client.setQueryData(
        roomId
          ? roomKeys.contextCompaction(roomId)
          : qk.contextCompaction(sessionId ?? ""),
        status,
      )
    },
  })
}

export function useRoomClue(
  roomId: string | undefined,
  act: number | undefined,
  enabled = true,
) {
  return useQuery({
    queryKey: roomKeys.clue(roomId ?? "", act ?? -1),
    queryFn: ({ signal }) => api.roomClueChapter(roomId as string, act as number, signal),
    enabled: Boolean(roomId) && act !== undefined && enabled,
    retry: false,
  })
}

export function useRoomRelationBoard(
  roomId: string | undefined,
  enabled = true,
) {
  return useQuery({
    queryKey: roomKeys.relationBoard(roomId ?? ""),
    queryFn: ({ signal }) =>
      api.getRoomRelationBoard(roomId as string, signal),
    enabled: Boolean(roomId) && enabled,
    retry: false,
  })
}

export function useUpdateRoomRelationBoard(roomId: string) {
  const client = useQueryClient()
  return useMutation({
    mutationFn: (payload: RelationBoardUpdateRequest) =>
      api.updateRoomRelationBoard(roomId, payload),
    onSuccess: (board) => {
      client.setQueryData(roomKeys.relationBoard(roomId), board)
    },
  })
}

export function useRoomRelationSuggestions(
  roomId: string | undefined,
  enabled = true,
) {
  return useQuery({
    queryKey: roomKeys.relationSuggestions(roomId ?? ""),
    queryFn: ({ signal }) =>
      api.listRoomRelationSuggestions(roomId as string, signal),
    enabled: Boolean(roomId) && enabled,
    retry: false,
  })
}

export function useAcceptRoomRelationSuggestion(roomId: string) {
  const client = useQueryClient()
  return useMutation({
    mutationFn: (
      arg:
        | string
        | { suggestionId: string; payload?: RelationBoardSuggestionAcceptRequest },
    ) =>
      typeof arg === "string"
        ? api.acceptRoomRelationSuggestion(roomId, arg)
        : api.acceptRoomRelationSuggestion(roomId, arg.suggestionId, arg.payload),
    onSuccess: (result) => {
      client.setQueryData(roomKeys.relationBoard(roomId), result.board)
      void client.invalidateQueries({
        queryKey: roomKeys.relationSuggestions(roomId),
      })
    },
  })
}

export function useDismissRoomRelationSuggestion(roomId: string) {
  const client = useQueryClient()
  return useMutation({
    mutationFn: (suggestionId: string) =>
      api.dismissRoomRelationSuggestion(roomId, suggestionId),
    onSuccess: () => {
      void client.invalidateQueries({
        queryKey: roomKeys.relationSuggestions(roomId),
      })
    },
  })
}

export function useAiSummarizeRoomRelationBoard(roomId: string) {
  const client = useQueryClient()
  return useMutation({
    mutationFn: (payload: RelationBoardAiSummaryRequest) =>
      api.aiSummarizeRoomRelationBoard(roomId, payload),
    onSuccess: () => {
      void client.invalidateQueries({
        queryKey: roomKeys.relationSuggestions(roomId),
      })
    },
  })
}

export function useAiSummarizeRoomNotes(roomId: string) {
  const client = useQueryClient()
  return useMutation({
    mutationFn: (payload: NoteAiSummaryRequest) =>
      api.aiSummarizeRoomNotes(roomId, payload),
    onSuccess: () => {
      void client.invalidateQueries({ queryKey: roomKeys.notes(roomId) })
    },
  })
}

export function useRoomNotes(roomId: string | undefined, enabled = true) {
  return useQuery({
    queryKey: roomKeys.notes(roomId ?? ""),
    queryFn: () => api.listRoomNotes(roomId as string),
    enabled: Boolean(roomId) && enabled,
  })
}

export function useCreateRoomNote(roomId: string) {
  const client = useQueryClient()
  return useMutation({
    mutationFn: (payload: NoteCreateRequest) => api.createRoomNote(roomId, payload),
    onSuccess: () => {
      void client.invalidateQueries({ queryKey: roomKeys.notes(roomId) })
    },
  })
}

export function useUpdateRoomNote(roomId: string) {
  const client = useQueryClient()
  return useMutation({
    mutationFn: ({ noteId, payload }: { noteId: string; payload: NoteUpdateRequest }) =>
      api.updateRoomNote(roomId, noteId, payload),
    onSuccess: () => {
      void client.invalidateQueries({ queryKey: roomKeys.notes(roomId) })
    },
  })
}

export function useDeleteRoomNote(roomId: string) {
  const client = useQueryClient()
  return useMutation({
    mutationFn: (noteId: string) => api.deleteRoomNote(roomId, noteId),
    onSuccess: () => {
      void client.invalidateQueries({ queryKey: roomKeys.notes(roomId) })
    },
  })
}

export function useRoomSaves(roomId: string | undefined, enabled = true) {
  return useQuery({
    queryKey: roomKeys.saves(roomId ?? ""),
    queryFn: () => api.listRoomSaves(roomId as string),
    enabled: Boolean(roomId) && enabled,
  })
}

export function useCreateRoomSave(roomId: string) {
  const client = useQueryClient()
  return useMutation({
    mutationFn: (payload: SaveCreateRequest) => api.createRoomSave(roomId, payload),
    onSuccess: (data) => {
      client.setQueryData(roomKeys.saves(roomId), {
        room_id: data.room_id,
        saves: data.saves,
      })
    },
  })
}

export function useLoadRoomSave(roomId: string) {
  const client = useQueryClient()
  return useMutation({
    mutationFn: (saveId: string) => api.loadRoomSave(roomId, saveId),
    onSuccess: () => {
      void useRoomStore.getState().refresh()
      void client.invalidateQueries({ queryKey: roomKeys.saves(roomId) })
    },
  })
}

export function useDeleteRoomSave(roomId: string) {
  const client = useQueryClient()
  return useMutation({
    mutationFn: (saveId: string) => api.deleteRoomSave(roomId, saveId),
    onSuccess: () => {
      void client.invalidateQueries({ queryKey: roomKeys.saves(roomId) })
    },
  })
}

export interface ErrorCopy {
  title: string
  description: string
  /** 是否属于"后端没起 / 连不上"这类环境问题 */
  offline: boolean
  code: string
}

/** 把后端错误码翻译成界面文案（错误码表见 docs/api-inventory.md）。 */
export function describeError(error: unknown): ErrorCopy {
  if (error instanceof NetworkError) {
    return {
      title: "连接不上后端",
      description: "请确认本地后端已启动（默认 http://127.0.0.1:8000），然后重试。",
      offline: true,
      code: "network_error",
    }
  }

  if (error instanceof ApiError) {
    const copy = API_ERROR_COPY[error.code]
    return {
      title: copy?.title ?? "请求失败",
      description: copy?.description ?? error.message,
      offline: false,
      code: error.code,
    }
  }

  if (error instanceof Error) {
    return {
      title: "出了点问题",
      description: error.message,
      offline: false,
      code: "unknown",
    }
  }

  return {
    title: "出了点问题",
    description: "未知错误，请重试。",
    offline: false,
    code: "unknown",
  }
}

const API_ERROR_COPY: Record<string, { title: string; description: string }> = {
  session_not_found: {
    title: "会话不存在",
    description: "这个对局可能已被删除，请回到对局列表重新选择。",
  },
  script_not_loaded: {
    title: "剧本未加载",
    description: "新建会话时会加载剧本目录，请重新创建一个对局。",
  },
  session_not_started: {
    title: "对局还没开始",
    description: "请先在「开局 / 选择角色」里选好角色。",
  },
  chapter_locked: {
    title: "章节未解锁",
    description: "这一章还没推进到，先不剧透。",
  },
  chapter_not_found: {
    title: "章节不存在",
    description: "该章节超出剧本范围。",
  },
  image_not_found: { title: "图片不存在", description: "线索图可能已被移动。" },
  unsupported_image_type: {
    title: "不支持的图片格式",
    description: "仅支持 jpg / jpeg / png / gif。",
  },
  note_not_found: { title: "笔记不存在", description: "它可能已被删除。" },
  invalid_command: {
    title: "指令无效",
    description: "以 / 开头的内容会被当作指令，不会作为发言发给模型。",
  },
  note_revision_conflict: {
    title: "笔记有冲突",
    description: "这份笔记在别处被改过了，请重新载入后再保存。",
  },
  session_limit_reached: {
    title: "会话数已达上限",
    description: "请先删除不再使用的对局，再新建。",
  },
  api_key_missing: {
    title: "还没填 API Key",
    description: "请先在设置里填入 DeepSeek API Key 再拉取模型列表。",
  },
  base_url_missing: {
    title: "还没填 Base URL",
    description: "例如 https://api.deepseek.com。",
  },
  invalid_scope: {
    title: "压缩范围无效",
    description: "当前操作不支持这个上下文范围，请刷新页面后重试。",
  },
  context_compaction_not_found: {
    title: "没有可撤销的压缩",
    description: "选中的角色还没有压缩记录，先执行一次 /compact。",
  },
  context_compression_prompt_missing: {
    title: "压缩提示词未配置",
    description: "后端没有可用的上下文压缩提示词，请联系管理员检查配置。",
  },
  context_compaction_still_exceeds_limit: {
    title: "压缩后仍超过阈值",
    description: "请调高自动压缩阈值，或换用上下文容量更大的模型。",
  },
  agent_not_ready: {
    title: "主持人与 AI 玩家未就绪",
    description:
      "请到「设置」填入可用的 API Key / 模型并保存；保存后已开局的会话会自动就绪，不用重新开局。",
  },
  empty_completion: {
    title: "模型没有返回内容",
    description: "可能是网络抖动或模型超时，直接重发一次即可。",
  },
  empty_discuss_message: {
    title: "没有可发送的内容",
    description: "请输入发言，或至少选择一位 AI 玩家回应。",
  },
  invalid_ai_player: {
    title: "AI 玩家不在场",
    description: "该玩家不属于当前对局，可能剧本已切换，请刷新页面。",
  },
  save_not_found: {
    title: "存档不存在",
    description: "它可能已被删除，刷新列表后再试。",
  },
  authentication_required: {
    title: "登录已失效",
    description: "会话超时或服务重启了，正在跳转到登录页，请重新登录。",
  },
  invalid_credentials: {
    title: "账号或密码错误",
    description: "请检查账号和密码后重试。",
  },
  login_rate_limited: {
    title: "登录尝试过于频繁",
    description: "失败次数过多，请稍等一会儿再试。",
  },
  admin_required: {
    title: "需要管理员权限",
    description: "模型配置只能由管理员修改，请联系管理员。",
  },
  room_not_found: {
    title: "房间不存在",
    description: "这个房间可能已关闭，或者你还没有加入。",
  },
  room_owner_required: {
    title: "只有房主能做这个操作",
    description: "邀请、开局、关闭和上下文压缩由房主负责。",
  },
  room_role_required: {
    title: "先选一个角色",
    description: "选好你要扮演的角色之后才能参与对局。",
  },
  role_required: {
    title: "请先认领角色",
    description: "旁观者没有专属角色线索，认领角色后即可使用 AI 笔记总结。",
  },
  invalid_summary_request: {
    title: "总结参数无效",
    description: "请检查所选章节或提示词后重试。",
  },
  role_already_taken: {
    title: "这个角色已经被选了",
    description: "换个角色吧 —— 房间里每个角色先到先得。",
  },
  room_not_waiting: {
    title: "房间已经开局",
    description: "开局后就不能再改成员和角色了。",
  },
  room_not_active: {
    title: "房间还没开局",
    description: "等房主点「开始对局」之后再发言。",
  },
  room_limit_reached: {
    title: "房间数已达上限",
    description: "请先关闭或退出一些不再使用的房间。",
  },
  invalid_invitation: {
    title: "邀请码无效",
    description: "邀请码可能已经用过，或者被房主撤销了。",
  },
  invitation_expired: {
    title: "邀请码已过期",
    description: "邀请码默认 24 小时有效，请让房主重新生成一个。",
  },
  already_at_max_act: {
    title: "已是最后一章",
    description: "当前剧本已经推进到最后一章，无法继续推进。",
  },
  invalid_api_dialect: {
    title: "供应商兼容模式无效",
    description: "请从自动识别、DeepSeek、OpenAI 或通用兼容中选择一项。",
  },
  model_missing: {
    title: "还没填模型名称",
    description: "请先在「设置」中填写或选择要使用的模型名称。",
  },
  authentication_error: {
    title: "API Key 无效或已失效",
    description: "模型接口鉴权失败，请到「设置」检查并更新 API Key。",
  },
  insufficient_quota: {
    title: "API 余额或额度不足",
    description: "当前模型账号余额或额度已用尽，请充值或更换可用 API Key。",
  },
  rate_limited: {
    title: "模型服务请求过于频繁",
    description: "模型服务正在限流，请稍等片刻后重试。",
  },
  timeout: {
    title: "模型响应超时",
    description: "模型服务响应较慢，请稍后重试。",
  },
  connection_error: {
    title: "无法连接模型服务",
    description: "请检查网络或「设置」中的 Base URL 配置。",
  },
  request_error: {
    title: "模型请求被拒绝",
    description: "请检查「设置」中的模型名称与参数配置。",
  },
  upstream_error: {
    title: "模型服务暂时不可用",
    description: "上游模型服务异常，请稍后重试。",
  },
  internal_error: { title: "后端出错了", description: "请查看后端终端日志。" },
}

/** 把 SSE 流里的 error 事件翻译成界面文案。 */
export function describeTurnError(code: string, message: string): ErrorCopy {
  const copy = API_ERROR_COPY[code]
  const trimmed = (message || "").trim()
  return {
    title: copy?.title ?? "生成失败",
    description: trimmed || copy?.description || "生成失败，请重试。",
    offline: false,
    code,
  }
}
