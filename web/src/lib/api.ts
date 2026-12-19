import type {
  AuthLoginRequest,
  AuthUser,
  BootstrapResponse,
  ClueChapter,
  ConfigDetail,
  ConfigSaveRequest,
  ConfigSaveResponse,
  ConfigStatusResponse,
  ConfigTestResponse,
  ContextCompactionBatchResponse,
  ContextCompactionScope,
  ContextCompactionStatus,
  HealthResponse,
  ManualAdvanceResponse,
  ModelListResponse,
  Note,
  NoteAiSummaryRequest,
  NoteAiSummaryResponse,
  NoteCreateRequest,
  NoteDeleteResponse,
  NoteUpdateRequest,
  PlayerPersona,
  RelationBoardAiSummaryRequest,
  RelationBoardAiSummaryResponse,
  RelationBoardResponse,
  RelationBoardSuggestion,
  RelationBoardSuggestionAcceptRequest,
  RelationBoardSuggestionAcceptResponse,
  RelationBoardUpdateRequest,
  SessionCreateRequest,
  SessionDeleteResponse,
  SessionStartRequest,
  SessionStartResponse,
  SessionState,
  SessionSummary,
  DiscussTurnRequest,
  HostTurnRequest,
  SaveCreateRequest,
  SaveDeleteResponse,
  SaveListResponse,
  SaveLoadResponse,
  RoomEvent,
  RoomInvitation,
  RoomMessageCreateResponse,
  RoomDeleteResponse,
  RoomRelationBoardResponse,
  RoomRelationBoardSuggestionAcceptResponse,
  RoomState,
  RoomSummary,
  RoomTurnCancelResponse,
  RoomTurnResponse,
  ScriptSummary,
  TurnStreamEvent,
  UsageRecordsPage,
  UsageRecordsQuery,
  UsageSummary,
  UsageTimeseries,
  UsageWindow,
} from "./api-types"

export const API_BASE = "/api/v1"

function encodeImagePath(name: string): string {
  return name
    .replace(/\\/g, "/")
    .split("/")
    .map((part) => encodeURIComponent(part))
    .join("/")
}

/** 后端统一错误信封 { error: { code, message, details } } 对应的异常。 */
export class ApiError extends Error {
  readonly status: number
  readonly code: string
  readonly details: Record<string, unknown>

  constructor(
    status: number,
    code: string,
    message: string,
    details: Record<string, unknown> = {},
  ) {
    super(message)
    this.name = "ApiError"
    this.status = status
    this.code = code
    this.details = details
  }
}

/** 网络层失败（后端没起、断网、被中断）。 */
export class NetworkError extends Error {
  constructor(message = "无法连接到本地后端服务") {
    super(message)
    this.name = "NetworkError"
  }
}

/**
 * 会话失效（401 authentication_required）时的全局处理器。
 *
 * 由 `AuthProvider` 注册：登录页是后端静态页，SPA 拿不到它，
 * 所以会话过期后只能整页跳回 `/login?next=...`。
 */
export type UnauthorizedHandler = () => void

let unauthorizedHandler: UnauthorizedHandler | null = null

export function setUnauthorizedHandler(handler: UnauthorizedHandler | null): void {
  unauthorizedHandler = handler
}

function notifyUnauthorized(): void {
  try {
    unauthorizedHandler?.()
  } catch {
    /* 处理器自身抛错不能影响原错误抛出 */
  }
}

async function request<T>(path: string, init?: RequestInit): Promise<T> {
  let response: Response
  try {
    response = await fetch(`${API_BASE}${path}`, {
      ...init,
      // 认证走 juben_session Cookie，同源请求默认就会带上；这里显式写清楚
      credentials: "same-origin",
      headers: {
        Accept: "application/json",
        ...(init?.body ? { "Content-Type": "application/json" } : {}),
        ...init?.headers,
      },
    })
  } catch (cause) {
    throw new NetworkError(
      cause instanceof Error && cause.message
        ? `无法连接到本地后端服务：${cause.message}`
        : undefined,
    )
  }

  await ensureOk(response)


  if (response.status === 204) {
    return undefined as T
  }
  return (await response.json()) as T
}

const json = (body: unknown) => JSON.stringify(body)

function queryString(
  params: Record<string, string | number | null | undefined>,
): string {
  const search = new URLSearchParams()
  for (const [key, value] of Object.entries(params)) {
    if (value === undefined || value === null || value === "") continue
    search.set(key, String(value))
  }
  const value = search.toString()
  return value ? `?${value}` : ""
}

export const api = {
  /* ==================== 认证 ==================== */

  authMe: () => request<AuthUser>("/auth/me"),

  authLogin: (payload: AuthLoginRequest) =>
    request<AuthUser>("/auth/login", { method: "POST", body: json(payload) }),

  // 必须带 JSON body：后端按 Content-Type 区分「表单 / JSON」两种分支，
  // 表单分支会 303 跳转（拿不到 204），JSON 分支才返回 204。
  authLogout: () =>
    request<void>("/auth/logout", { method: "POST", body: json({}) }),

  health: () => request<HealthResponse>("/health"),

  /* ==================== 剧本库 ==================== */

  listScripts: () => request<ScriptSummary[]>("/scripts"),

  configStatus: () => request<ConfigStatusResponse>("/config/status"),

  getConfig: () => request<ConfigDetail>("/config"),

  saveConfig: (payload: ConfigSaveRequest) =>
    request<ConfigSaveResponse>("/config", {
      method: "POST",
      body: json(payload),
    }),

  listModels: (payload: ConfigSaveRequest = {}) =>
    request<ModelListResponse>("/config/models", {
      method: "POST",
      body: json(payload),
    }),

  testConfig: (payload: ConfigSaveRequest = {}) =>
    request<ConfigTestResponse>("/config/test", {
      method: "POST",
      body: json(payload),
    }),

  usageSummary: (window: UsageWindow = "all", username = "") =>
    request<UsageSummary>(
      `/usage/summary${queryString({ window, username })}`,
    ),

  usageTimeseries: (window: UsageWindow = "24h", username = "") =>
    request<UsageTimeseries>(
      `/usage/timeseries${queryString({ window, username })}`,
    ),

  usageRecords: (params: UsageRecordsQuery = {}) =>
    request<UsageRecordsPage>(
      `/usage/records${queryString({
        window: params.window ?? "all",
        username: params.username,
        page: params.page ?? 1,
        size: params.size ?? 30,
        status: params.status,
        model: params.model,
        actor: params.actor,
        kind: params.kind,
        sort: params.sort ?? "timestamp",
        order: params.order ?? "desc",
      })}`,
    ),

  listSessions: () => request<SessionSummary[]>("/sessions"),

  createSession: (payload: SessionCreateRequest = {}) =>
    request<SessionSummary>("/sessions", {
      method: "POST",
      body: json(payload),
    }),

  getSession: (sid: string) => request<SessionState>(`/sessions/${sid}`),

  getRelationBoard: (sid: string, signal?: AbortSignal) =>
    request<RelationBoardResponse>(
      `/sessions/${encodeURIComponent(sid)}/relation-board`,
      { signal },
    ),

  updateRelationBoard: (
    sid: string,
    payload: RelationBoardUpdateRequest,
  ) =>
    request<RelationBoardResponse>(
      `/sessions/${encodeURIComponent(sid)}/relation-board`,
      { method: "PUT", body: json(payload) },
    ),

  listRelationSuggestions: (sid: string, signal?: AbortSignal) =>
    request<RelationBoardSuggestion[]>(
      `/sessions/${encodeURIComponent(sid)}/relation-board/suggestions`,
      { signal },
    ),

  acceptRelationSuggestion: (
    sid: string,
    suggestionId: string,
    payload?: RelationBoardSuggestionAcceptRequest,
  ) =>
    request<RelationBoardSuggestionAcceptResponse>(
      `/sessions/${encodeURIComponent(sid)}/relation-board/suggestions/${encodeURIComponent(suggestionId)}/accept`,
      payload ? { method: "POST", body: json(payload) } : { method: "POST" },
    ),

  dismissRelationSuggestion: (sid: string, suggestionId: string) =>
    request<RelationBoardSuggestion>(
      `/sessions/${encodeURIComponent(sid)}/relation-board/suggestions/${encodeURIComponent(suggestionId)}/dismiss`,
      { method: "POST" },
    ),

  aiSummarizeRelationBoard: (
    sid: string,
    payload: RelationBoardAiSummaryRequest = {},
  ) =>
    request<RelationBoardAiSummaryResponse>(
      `/sessions/${encodeURIComponent(sid)}/relation-board/ai-summary`,
      { method: "POST", body: json(payload) },
    ),

  deleteSession: (sid: string) =>
    request<SessionDeleteResponse>(`/sessions/${sid}`, { method: "DELETE" }),

  bootstrap: (sid: string) =>
    request<BootstrapResponse>(`/sessions/${sid}/bootstrap`),

  startSession: (sid: string, payload: SessionStartRequest) =>
    request<SessionStartResponse>(`/sessions/${sid}/start`, {
      method: "POST",
      body: json(payload),
    }),

  listPersonas: () => request<PlayerPersona[]>("/personas"),

  getClueChapter: (sid: string, act: number, signal?: AbortSignal) =>
    request<ClueChapter>(`/sessions/${sid}/clues/${act}`, { signal }),

  clueImageUrl: (
    sid: string,
    act: number,
    name: string,
    variant: "full" | "preview" = "full",
  ) =>
    `${API_BASE}/sessions/${sid}/clues/${act}/images/${encodeImagePath(name)}${
      variant === "preview" ? "?variant=preview" : ""
    }`,

  listNotes: (sid: string, query = "") =>
    request<Note[]>(
      `/sessions/${sid}/notes${query ? `?query=${encodeURIComponent(query)}` : ""}`,
    ),

  getNote: (sid: string, noteId: string) =>
    request<Note>(`/sessions/${sid}/notes/${noteId}`),

  createNote: (sid: string, payload: NoteCreateRequest) =>
    request<Note>(`/sessions/${sid}/notes`, {
      method: "POST",
      body: json(payload),
    }),

  updateNote: (sid: string, noteId: string, payload: NoteUpdateRequest) =>
    request<Note>(`/sessions/${sid}/notes/${noteId}`, {
      method: "PATCH",
      body: json(payload),
    }),

  deleteNote: (sid: string, noteId: string) =>
    request<NoteDeleteResponse>(`/sessions/${sid}/notes/${noteId}`, {
      method: "DELETE",
    }),

  aiSummarizeNotes: (sid: string, payload: NoteAiSummaryRequest = {}) =>
    request<NoteAiSummaryResponse>(
      `/sessions/${encodeURIComponent(sid)}/notes/ai-summary`,
      { method: "POST", body: json(payload) },
    ),

  /* ==================== 回合（主持人 / 讨论区） ==================== */

  hostTurn: (sid: string, payload: HostTurnRequest = {}) =>
    request<Record<string, unknown>>(`/sessions/${sid}/turns/host`, {
      method: "POST",
      body: json({ message: "", opening: false, ...payload }),
    }),

  discussTurn: (sid: string, payload: DiscussTurnRequest) =>
    request<Record<string, unknown>>(`/sessions/${sid}/turns/discuss`, {
      method: "POST",
      body: json({ content: "", player_id: null, ai_replies: 0, ...payload }),
    }),

  manualAdvanceSession: (sid: string, reason = "") =>
    request<ManualAdvanceResponse>(`/sessions/${encodeURIComponent(sid)}/advance`, {
      method: "POST",
      body: json({ reason }),
    }),

  /* ==================== 上下文压缩 ==================== */

  getSessionContextCompaction: (sid: string) =>
    request<ContextCompactionStatus>(
      `/sessions/${encodeURIComponent(sid)}/context/compaction`,
    ),

  updateSessionContextCompaction: (sid: string, limit: number) =>
    request<ContextCompactionStatus>(
      `/sessions/${encodeURIComponent(sid)}/context/compaction`,
      {
        method: "PUT",
        body: json({ auto_compress_token_limit: limit }),
      },
    ),

  compressSessionContext: (
    sid: string,
    scope: ContextCompactionScope,
  ) =>
    request<ContextCompactionBatchResponse>(
      `/sessions/${encodeURIComponent(sid)}/context/compaction/compress`,
      { method: "POST", body: json({ scope }) },
    ),

  undoSessionContext: (sid: string, scope: ContextCompactionScope) =>
    request<ContextCompactionBatchResponse>(
      `/sessions/${encodeURIComponent(sid)}/context/compaction/undo`,
      { method: "POST", body: json({ scope }) },
    ),

  /* ==================== 存档 ==================== */

  listSaves: (sid: string, signal?: AbortSignal) =>
    request<SaveListResponse>(`/sessions/${sid}/saves`, { signal }),

  createSave: (sid: string, payload: SaveCreateRequest = {}) =>
    request<SaveListResponse>(`/sessions/${sid}/saves`, {
      method: "POST",
      body: json({ name: null, ...payload }),
    }),

  loadSave: (sid: string, saveId: string) =>
    request<SaveLoadResponse>(
      `/sessions/${sid}/saves/${encodeURIComponent(saveId)}/load`,
      { method: "POST" },
    ),

  deleteSave: (sid: string, saveId: string) =>
    request<SaveDeleteResponse>(
      `/sessions/${sid}/saves/${encodeURIComponent(saveId)}`,
      { method: "DELETE" },
    ),

  /* ==================== 联机房间 ==================== */

  listRooms: () => request<RoomSummary[]>("/rooms"),

  createRoom: (payload: SessionCreateRequest = {}) =>
    request<RoomState>("/rooms", {
      method: "POST",
      body: json(payload),
    }),

  getRoom: (roomId: string, signal?: AbortSignal) =>
    request<RoomState>(`/rooms/${encodeURIComponent(roomId)}`, { signal }),

  joinRoom: (code: string) =>
    request<RoomState>("/rooms/join", {
      method: "POST",
      body: json({ code }),
    }),

  createRoomInvitation: (roomId: string) =>
    request<RoomInvitation>(
      `/rooms/${encodeURIComponent(roomId)}/invitations`,
      { method: "POST" },
    ),

  updateRoomMember: (
    roomId: string,
    payload: { role?: number | null; ready?: boolean },
  ) =>
    request<{
      room_id: string
      username: string
      role: number | null
      ready: boolean
    }>(`/rooms/${encodeURIComponent(roomId)}/members/me`, {
      method: "PATCH",
      body: json(payload),
    }),

  leaveRoom: (roomId: string) =>
    request<{ room_id: string; left: boolean }>(
      `/rooms/${encodeURIComponent(roomId)}/leave`,
      { method: "POST" },
    ),

  startRoom: (roomId: string, aiPersonas?: Record<string, string> | null) =>
    request<RoomState>(`/rooms/${encodeURIComponent(roomId)}/start`, {
      method: "POST",
      ...(aiPersonas ? { body: json({ ai_personas: aiPersonas }) } : {}),
    }),

  closeRoom: (roomId: string) =>
    request<{ room_id: string; status: string }>(
      `/rooms/${encodeURIComponent(roomId)}/close`,
      { method: "POST" },
    ),

  deleteRoom: (roomId: string) =>
    request<RoomDeleteResponse>(
      `/rooms/${encodeURIComponent(roomId)}`,
      { method: "DELETE" },
    ),

  sendRoomMessage: (
    roomId: string,
    payload: { message: string; client_message_id?: string },
  ) =>
    request<RoomMessageCreateResponse>(
      `/rooms/${encodeURIComponent(roomId)}/messages`,
      { method: "POST", body: json(payload) },
    ),

  // 回合用普通 POST 触发；逐字 token 会通过房间事件流广播给所有成员
  roomHostTurn: (
    roomId: string,
    payload: {
      message?: string
      opening?: boolean
      request_hint?: boolean
      client_message_id?: string
    } = {},
  ) =>
    request<RoomTurnResponse>(
      `/rooms/${encodeURIComponent(roomId)}/turns/host`,
      { method: "POST", body: json(payload) },
    ),

  roomAiTurn: (
    roomId: string,
    payload: {
      player_id?: number | null
      ai_replies?: number
      mode?: "auto" | "all" | "single" | null
      max_speakers?: number
      client_message_id?: string
    } = {},
  ) =>
    request<RoomTurnResponse>(
      `/rooms/${encodeURIComponent(roomId)}/turns/ai`,
      { method: "POST", body: json(payload) },
    ),

  getRoomContextCompaction: (roomId: string) =>
    request<ContextCompactionStatus>(
      `/rooms/${encodeURIComponent(roomId)}/context/compaction`,
    ),

  updateRoomContextCompaction: (roomId: string, limit: number) =>
    request<ContextCompactionStatus>(
      `/rooms/${encodeURIComponent(roomId)}/context/compaction`,
      {
        method: "PUT",
        body: json({ auto_compress_token_limit: limit }),
      },
    ),

  compressRoomContext: (
    roomId: string,
    scope: ContextCompactionScope,
  ) =>
    request<ContextCompactionBatchResponse>(
      `/rooms/${encodeURIComponent(roomId)}/context/compaction/compress`,
      { method: "POST", body: json({ scope }) },
    ),

  undoRoomContext: (roomId: string, scope: ContextCompactionScope) =>
    request<ContextCompactionBatchResponse>(
      `/rooms/${encodeURIComponent(roomId)}/context/compaction/undo`,
      { method: "POST", body: json({ scope }) },
    ),

  roomClueChapter: (roomId: string, act: number, signal?: AbortSignal) =>
    request<ClueChapter>(
      `/rooms/${encodeURIComponent(roomId)}/clues/${act}`,
      { signal },
    ),

  roomClueImageUrl: (
    roomId: string,
    act: number,
    name: string,
    variant: "full" | "preview" = "full",
  ) =>
    `${API_BASE}/rooms/${encodeURIComponent(roomId)}/clues/${act}/images/${encodeImagePath(name)}${
      variant === "preview" ? "?variant=preview" : ""
    }`,

  getRoomRelationBoard: (roomId: string, signal?: AbortSignal) =>
    request<RoomRelationBoardResponse>(
      `/rooms/${encodeURIComponent(roomId)}/relation-board`,
      { signal },
    ),

  updateRoomRelationBoard: (
    roomId: string,
    payload: RelationBoardUpdateRequest,
  ) =>
    request<RoomRelationBoardResponse>(
      `/rooms/${encodeURIComponent(roomId)}/relation-board`,
      { method: "PUT", body: json(payload) },
    ),

  listRoomRelationSuggestions: (roomId: string, signal?: AbortSignal) =>
    request<RelationBoardSuggestion[]>(
      `/rooms/${encodeURIComponent(roomId)}/relation-board/suggestions`,
      { signal },
    ),

  acceptRoomRelationSuggestion: (
    roomId: string,
    suggestionId: string,
    payload?: RelationBoardSuggestionAcceptRequest,
  ) =>
    request<RoomRelationBoardSuggestionAcceptResponse>(
      `/rooms/${encodeURIComponent(roomId)}/relation-board/suggestions/${encodeURIComponent(suggestionId)}/accept`,
      payload ? { method: "POST", body: json(payload) } : { method: "POST" },
    ),

  dismissRoomRelationSuggestion: (roomId: string, suggestionId: string) =>
    request<RelationBoardSuggestion>(
      `/rooms/${encodeURIComponent(roomId)}/relation-board/suggestions/${encodeURIComponent(suggestionId)}/dismiss`,
      { method: "POST" },
    ),

  aiSummarizeRoomRelationBoard: (
    roomId: string,
    payload: RelationBoardAiSummaryRequest = {},
  ) =>
    request<RelationBoardAiSummaryResponse>(
      `/rooms/${encodeURIComponent(roomId)}/relation-board/ai-summary`,
      { method: "POST", body: json(payload) },
    ),

  listRoomNotes: (roomId: string) =>
    request<Note[]>(`/rooms/${encodeURIComponent(roomId)}/notes`),

  createRoomNote: (roomId: string, payload: NoteCreateRequest) =>
    request<Note>(`/rooms/${encodeURIComponent(roomId)}/notes`, {
      method: "POST",
      body: json(payload),
    }),

  getRoomNote: (roomId: string, noteId: string) =>
    request<Note>(
      `/rooms/${encodeURIComponent(roomId)}/notes/${encodeURIComponent(noteId)}`,
    ),

  updateRoomNote: (roomId: string, noteId: string, payload: NoteUpdateRequest) =>
    request<Note>(
      `/rooms/${encodeURIComponent(roomId)}/notes/${encodeURIComponent(noteId)}`,
      { method: "PATCH", body: json(payload) },
    ),

  deleteRoomNote: (roomId: string, noteId: string) =>
    request<NoteDeleteResponse>(
      `/rooms/${encodeURIComponent(roomId)}/notes/${encodeURIComponent(noteId)}`,
      { method: "DELETE" },
    ),

  aiSummarizeRoomNotes: (
    roomId: string,
    payload: NoteAiSummaryRequest = {},
  ) =>
    request<NoteAiSummaryResponse>(
      `/rooms/${encodeURIComponent(roomId)}/notes/ai-summary`,
      { method: "POST", body: json(payload) },
    ),

  listRoomSaves: (roomId: string) =>
    request<SaveListResponse>(`/rooms/${encodeURIComponent(roomId)}/saves`),

  createRoomSave: (roomId: string, payload: SaveCreateRequest = {}) =>
    request<{ room_id: string; save_id: string; name: string; saves: SaveListResponse["saves"] }>(
      `/rooms/${encodeURIComponent(roomId)}/saves`,
      { method: "POST", body: json({ name: null, ...payload }) },
    ),

  loadRoomSave: (roomId: string, saveId: string) =>
    request<SaveLoadResponse>(
      `/rooms/${encodeURIComponent(roomId)}/saves/${encodeURIComponent(saveId)}/load`,
      { method: "POST" },
    ),

  deleteRoomSave: (roomId: string, saveId: string) =>
    request<SaveDeleteResponse>(
      `/rooms/${encodeURIComponent(roomId)}/saves/${encodeURIComponent(saveId)}`,
      { method: "DELETE" },
    ),

  manualAdvanceRoom: (roomId: string, reason = "") =>
    request<ManualAdvanceResponse>(
      `/rooms/${encodeURIComponent(roomId)}/advance`,
      { method: "POST", body: json({ reason }) },
    ),

  cancelRoomTurn: (roomId: string) =>
    request<RoomTurnCancelResponse>(
      `/rooms/${encodeURIComponent(roomId)}/turns/cancel`,
      { method: "POST" },
    ),
}

/** 把非 2xx 响应翻译成 ApiError（与 request() 共用同一套解析）。 */
async function ensureOk(response: Response): Promise<void> {
  if (response.ok) return

  let code = `http_${response.status}`
  let message = response.statusText || "请求失败"
  let details: Record<string, unknown> = {}
  try {
    const body = (await response.json()) as {
      error?: { code?: string; message?: string; details?: Record<string, unknown> }
      detail?: unknown
    }
    if (body?.error) {
      code = body.error.code ?? code
      message = body.error.message ?? message
      details = body.error.details ?? {}
    } else if (typeof body?.detail === "string") {
      message = body.detail
      code = "validation_error"
    } else if (Array.isArray(body?.detail)) {
      code = "validation_error"
      message = "请求参数校验失败"
      details = { issues: body.detail }
    }
  } catch {
    /* 响应体不是 JSON，保留默认信息 */
  }
  if (response.status === 401 && code === "authentication_required") {
    notifyUnauthorized()
  }
  throw new ApiError(response.status, code, message, details)
}

export interface StreamTurnOptions {
  signal?: AbortSignal
  onEvent: (event: TurnStreamEvent) => void
}

/**
 * 用 fetch + ReadableStream 消费 SSE。
 *
 * 后端是「POST + JSON body」的 SSE，浏览器原生 EventSource 只支持 GET 且不能带 body，
 * 所以这里手写解析：按空行切分事件块，取 `data:` 行拼回 JSON。
 */
export async function streamTurn(
  path: string,
  body: unknown,
  { signal, onEvent }: StreamTurnOptions,
): Promise<void> {
  let response: Response
  try {
    response = await fetch(`${API_BASE}${path}`, {
      method: "POST",
      credentials: "same-origin",
      headers: {
        Accept: "text/event-stream",
        "Content-Type": "application/json",
      },
      body: JSON.stringify(body),
      signal,
    })
  } catch (cause) {
    if (signal?.aborted) throw cause
    throw new NetworkError(
      cause instanceof Error && cause.message
        ? `无法连接到本地后端服务：${cause.message}`
        : undefined,
    )
  }

  await ensureOk(response)
  await readSse(response, (payload) => onEvent(payload as TurnStreamEvent))
}

/**
 * 通用 SSE 读取：按空行切块，取 `data:` 行拼回 JSON。
 * `: ping` 之类的注释心跳块没有 data 行，直接跳过。
 */
async function readSse(
  response: Response,
  onPayload: (payload: unknown) => void,
): Promise<void> {
  if (!response.body) {
    throw new NetworkError("后端没有返回流式响应体")
  }

  const flush = (chunk: string) => {
    const payload = chunk
      .split("\n")
      .filter((line) => line.startsWith("data:"))
      .map((line) => line.slice(5).replace(/^ /, ""))
      .join("\n")
      .trim()
    if (!payload) return
    try {
      onPayload(JSON.parse(payload))
    } catch {
      /* 半截 JSON 或未知事件：忽略，继续消费后续块 */
    }
  }

  const reader = response.body.getReader()
  const decoder = new TextDecoder()
  let buffer = ""
  try {
    for (;;) {
      const { done, value } = await reader.read()
      if (done) break
      buffer += decoder.decode(value, { stream: true })
      let separator = buffer.indexOf("\n\n")
      while (separator >= 0) {
        flush(buffer.slice(0, separator))
        buffer = buffer.slice(separator + 2)
        separator = buffer.indexOf("\n\n")
      }
    }
    // 流末尾可能还剩一个没有以空行收尾的事件块
    buffer += decoder.decode()
    if (buffer.trim()) flush(buffer)
  } finally {
    reader.releaseLock()
  }
}

/**
 * 订阅房间事件流（GET SSE，可带 `after_seq` 续传）。
 *
 * 房间的所有事件都走这一条流：成员变化、消息、回合的 begin/token/completed。
 * 函数在流结束时 resolve；用 `signal` 中断。
 */
export async function streamRoomEvents(
  roomId: string,
  afterSeq: number,
  {
    signal,
    onEvent,
    onOpen,
  }: {
    signal?: AbortSignal
    onEvent: (event: RoomEvent) => void
    onOpen?: () => void
  },
): Promise<void> {
  let response: Response
  try {
    response = await fetch(
      `${API_BASE}/rooms/${encodeURIComponent(roomId)}/events?after_seq=${afterSeq}`,
      {
        headers: { Accept: "text/event-stream" },
        credentials: "same-origin",
        signal,
      },
    )
  } catch (cause) {
    if (signal?.aborted) throw cause
    throw new NetworkError(
      cause instanceof Error && cause.message
        ? `无法连接到本地后端服务：${cause.message}`
        : undefined,
    )
  }

  await ensureOk(response)
  onOpen?.()
  await readSse(response, (payload) => onEvent(payload as RoomEvent))
}
