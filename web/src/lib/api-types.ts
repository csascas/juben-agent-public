/**
 * 与后端 FastAPI adapter 对齐的类型定义。
 * 对应 deepseek_app/api/schemas.py —— 修改后端 schema 时请同步这里。
 */

export interface ErrorBody {
  code: string
  message: string
  details: Record<string, unknown>
}

export interface ErrorResponse {
  error: ErrorBody
}

export type ApiUpstreamStatus =
  | "unconfigured"
  | "unknown"
  | "ok"
  | "auth_error"
  | "quota_error"
  | "error"

export interface HealthResponse {
  status: string
  sessions: number
  api_configured: boolean
  api_status?: ApiUpstreamStatus
  api_error_code?: string
  api_error_message?: string
  api_checked_at?: number
}

export interface ConfigStatusResponse {
  configured: boolean
  model: string
  base_url: string
  api_status?: ApiUpstreamStatus
  api_error_code?: string
  api_error_message?: string
  api_checked_at?: number
}

export interface SessionSummary {
  session_id: string
  script_root: string
  created_at: number
  last_seen_at: number
  current_act: number
  started: boolean
  agent_ready: boolean
}

export interface ChatMessage {
  id?: string
  role: string
  content: string
  timestamp: number
  /** 消息产生时所处章节号；老存档可能为 -1 或缺失 */
  act?: number
  visibility?: string
}

export interface Note {
  id: string
  title: string
  content: string
  created_at: number
  updated_at: number
  revision: number
}

export interface SessionState extends SessionSummary {
  human_player_id: number | null
  ai_player_ids: number[]
  ai_personas?: Record<string, string>
  hint_level?: number
  /** 后端返回的 Dict[int, str] 经 JSON 序列化后 key 为字符串 */
  player_names: Record<string, string>
  discuss_messages: ChatMessage[]
  notes: Note[]
}

export interface PlayerPersona {
  id: string
  label: string
  summary: string
}

export interface PlayerSpec {
  pid: number
  name: string
}

export interface BootstrapResponse {
  session_id: string
  script_root: string
  players: PlayerSpec[]
  max_act: number
  human_player_id: number | null
  started: boolean
}

export interface SessionStartResponse {
  session_id: string
  human_pid: number
  agent_ready: boolean
  ai_personas?: Record<string, string>
}

export type ContextCompactionScope = "host" | "players" | "all"

export interface ContextCompactionActorStatus {
  actor: string
  active: boolean
  summary_chars: number
  summarized_raw_message_count: number
  recent_start_act: number
  created_at: number
}

export interface ContextCompactionStatus {
  session_id?: string | null
  room_id?: string | null
  auto_compress_token_limit: number
  actors: ContextCompactionActorStatus[]
}

export interface ContextCompactionBatchActor {
  actor: string
  summary_chars: number
  summarized_raw_message_count: number
  recent_start_act: number
  restored: boolean
  replayed_raw_message_count: number
}

export interface ContextCompactionBatchResponse {
  session_id?: string | null
  room_id?: string | null
  action: "compress" | "restore"
  scope: ContextCompactionScope
  count: number
  actors: ContextCompactionBatchActor[]
  skipped_actors: string[]
}

export interface SessionDeleteResponse {
  session_id: string
  deleted: boolean
}

export interface NoteDeleteResponse {
  note_id: string
  deleted: boolean
}

export interface ClueImage {
  name: string
  url: string
}

export interface ClueChapter {
  session_id: string
  act: number
  title: string
  content: string
  images: ClueImage[]
}

export interface SessionCreateRequest {
  script_root?: string
}

export interface SessionStartRequest {
  human_pid: number
  ai_personas?: Record<string, string> | null
}

export interface NoteCreateRequest {
  title: string
  content?: string
}

export interface NoteUpdateRequest {
  title: string
  content: string
  expected_revision?: number | null
}
/* ==================== 回合（主持人 / 讨论区） ==================== */

export interface HostTurnRequest {
  /** 发给主持人的发言；opening=true 或仅请求提示时可留空 */
  message?: string
  /** true 表示触发主持人开场白，不会记录真人发言 */
  opening?: boolean
  /** true 表示主动申请下一级扶车提示（L1→L2→L3，切章归零） */
  request_hint?: boolean
}

export type DiscussMode = "auto" | "all" | "single"

export interface DiscussTurnRequest {
  /** 真人玩家的发言，可为空 */
  content?: string
  /** 指定发言的 AI 玩家；留空表示按 mode/ai_replies 调度 */
  player_id?: number | null
  /** 让前 N 个 AI 玩家依次回应；0 表示只要真人发言 */
  ai_replies?: number
  /** 可选讨论调度模式：auto（规则+单次无剧透智能接力）/ all / single */
  mode?: DiscussMode | null
  /** auto 模式下最多选出几位 AI 接话（默认 2） */
  max_speakers?: number
}

/** SSE 流里的 message 事件：后端刚写入讨论记录的一条消息。 */
export interface TurnMessageEvent extends ChatMessage {
  type: "message"
}

export interface TurnBeginEvent {
  type: "begin"
  player_id: number
  name: string
}

export interface TurnTokenEvent {
  type: "token"
  text: string
  /** 只有 AI 玩家发言时才带；主持人回合不带 */
  player_id?: number
}

export interface TurnDoneEvent {
  type: "done"
  /** "host" 或 "discuss" */
  actor: string
  reply: string
  current_act: number
  advanced: boolean
  hint_level?: number
  /** discuss 回合里实际发言的 AI 玩家 */
  players?: number[]
}

export interface TurnActAdvancedEvent {
  type: "act_advanced"
  current_act: number
  hint_level: number
  reason?: string
}

export interface TurnStatusEvent {
  type: "status"
  stage: string
  actor?: string
  saved_tokens?: number
  message?: string
}

export interface TurnRelationSuggestionEvent {
  type: "relation_suggestion"
  suggestion_id: string
  summary?: string
  node_count?: number
  edge_count?: number
}

export interface TurnNotesChangedEvent {
  type: "notes_changed"
}

export interface TurnErrorEvent {
  type: "error"
  code: string
  message: string
  current_act?: number
  hint_level?: number
}

export type TurnStreamEvent =
  | TurnMessageEvent
  | TurnBeginEvent
  | TurnTokenEvent
  | TurnStatusEvent
  | TurnActAdvancedEvent
  | TurnRelationSuggestionEvent
  | TurnNotesChangedEvent
  | TurnDoneEvent
  | TurnErrorEvent

/* ==================== 单人人物关系板 ==================== */

export type RelationEdgeCategory =
  | "family"
  | "romance"
  | "friend"
  | "work"
  | "hostile"
  | "debt"
  | "suspect"
  | "other"

export type RelationEdgeDirection = "forward" | "both" | "none" | "unknown"
export type RelationEdgeCertainty = "confirmed" | "guess" | "rumor"
export type RelationEdgeStatus = "current" | "past" | "unknown"

export interface RelationNode {
  id: string
  player_id: number | null
  label: string
  aliases: string[]
  note: string
  position: {
    x: number
    y: number
  }
}

export interface RelationEdge {
  id: string
  source_id: string
  target_id: string
  label: string
  category: RelationEdgeCategory
  direction: RelationEdgeDirection
  certainty: RelationEdgeCertainty
  status: RelationEdgeStatus
  evidence: string
  note: string
}

export interface RelationBoardData {
  revision: number
  nodes: RelationNode[]
  edges: RelationEdge[]
}

export interface RelationBoardResponse extends RelationBoardData {
  session_id: string
}

export interface RelationBoardUpdateRequest {
  expected_revision: number
  nodes: RelationNode[]
  edges: RelationEdge[]
}

export interface RelationSuggestionNode {
  label: string
  player_id?: number | null
  aliases?: string[]
  note?: string
}

export interface RelationSuggestionEdge {
  source_label: string
  target_label: string
  label: string
  category?: RelationEdgeCategory | string
  direction?: RelationEdgeDirection | string
  certainty?: RelationEdgeCertainty | string
  status?: RelationEdgeStatus | string
  evidence?: string
  note?: string
}

export type RelationSuggestionStatus = "pending" | "accepted" | "dismissed"

export interface RelationBoardSuggestion {
  id: string
  summary: string
  nodes: RelationSuggestionNode[]
  edges: RelationSuggestionEdge[]
  status: RelationSuggestionStatus
  source?: string
  created_at: number
}

export interface RelationBoardSuggestionAcceptRequest {
  node_indices?: number[]
  edge_indices?: number[]
}

export interface RelationBoardSuggestionAcceptResponse {
  suggestion: RelationBoardSuggestion
  board: RelationBoardResponse
}

export interface RoomRelationBoardSuggestionAcceptResponse {
  suggestion: RelationBoardSuggestion
  board: RoomRelationBoardResponse
}

export type SummaryScope = "full" | "chapters"
export type NoteSummaryMode = "new" | "append"

export interface NoteAiSummaryRequest {
  scope?: SummaryScope
  acts?: number[] | null
  include_discussion?: boolean
  prompt?: string
  mode?: NoteSummaryMode
  target_note_id?: string | null
}

export interface NoteAiSummaryResponse {
  note: Note
  mode: NoteSummaryMode
  scope: SummaryScope
  acts: number[]
  trimmed_messages: number
  inspected_images: string[]
}

export interface RelationBoardAiSummaryRequest {
  scope?: SummaryScope
  acts?: number[] | null
  prompt?: string
  incremental?: boolean
}

export interface RelationBoardAiSummaryResponse {
  suggestion: RelationBoardSuggestion
  scope: SummaryScope
  acts: number[]
  used_host_cache: boolean
  inspected_images: string[]
}

/* ==================== 存档 ==================== */

export interface SaveSummary {
  save_id: string
  name: string
  saved_at: number
  script_root: string
  current_act: number
}

export interface SaveListResponse {
  session_id: string
  saves: SaveSummary[]
}

export interface SaveCreateRequest {
  name?: string | null
}

export interface SaveDeleteResponse {
  session_id: string
  save_id: string
  deleted: boolean
}

export interface SaveLoadResponse {
  session_id: string
  save_id: string
  name: string
  current_act: number
  human_player_id: number | null
  ai_player_ids: number[]
  player_names: Record<string, string>
  discuss_messages: ChatMessage[]
}
/* ==================== 配置（config.ini 读写） ==================== */

export interface ManualAdvanceResponse {
  session_id?: string | null
  room_id?: string | null
  previous_act: number
  current_act: number
  max_act: number
  hint_level: number
  reason: string
}

export interface RoomTurnCancelResponse {
  room_id: string
  cancelled: boolean
}

export interface ConfigDetail {
  configured: boolean
  /** 后端是否已存有 API Key（真实 Key 永不回传） */
  api_key_set: boolean
  model: string
  base_url: string
  beta_base_url: string
  api_dialect?: string
  thinking: string
  reasoning_effort: string
  temperature: number
  max_tokens: number
  top_p: number
  system_prompt: string
  player_model?: string
  player_base_url?: string
  player_api_key_set?: boolean
  player_api_dialect?: string
  player_thinking?: string
  player_reasoning_effort?: string
  utility_model?: string
  utility_base_url?: string
  utility_api_key_set?: boolean
  utility_api_dialect?: string
}

export interface ConfigSaveRequest {
  /** 留空 / null 表示保持原有 Key 不变 */
  api_key?: string | null
  model?: string | null
  base_url?: string | null
  beta_base_url?: string | null
  api_dialect?: string | null
  thinking?: string | null
  reasoning_effort?: string | null
  temperature?: number | null
  max_tokens?: number | null
  top_p?: number | null
  system_prompt?: string | null
  player_model?: string | null
  player_base_url?: string | null
  player_api_key?: string | null
  player_api_dialect?: string | null
  player_thinking?: string | null
  player_reasoning_effort?: string | null
  utility_model?: string | null
  utility_base_url?: string | null
  utility_api_key?: string | null
  utility_api_dialect?: string | null
}

export interface ConfigSaveResponse {
  saved: boolean
  configured: boolean
  api_key_set: boolean
  model: string
  base_url: string
  config_path: string
}

export interface ModelListResponse {
  models: string[]
  error: string
}

export interface ConfigTestResponse {
  ok: boolean
  api_status: ApiUpstreamStatus
  error_code: string
  message: string
  model: string
  latency_ms: number
}

/* ==================== API 用量统计 ==================== */

export type UsageWindow = "all" | "24h" | "7d"

export interface UsageSummaryDelta {
  total_tokens_pct: number | null
  requests_pct: number | null
  avg_latency_pct: number | null
  cache_hit_rate_points: number | null
}

export interface UsageTierBreakdown {
  tier: string
  requests: number
  input_tokens: number
  output_tokens: number
  cache_input_tokens: number
  total_tokens: number
  cache_hit_rate: number
  token_share: number
  estimated_cost_cny: number
}

export interface UsageScopeBreakdown {
  scope_id: string
  requests: number
  total_tokens: number
  cache_hit_rate: number
  compaction_saved_tokens: number
  estimated_cost_cny: number
}

export interface UsageSummary {
  window: UsageWindow
  from: number | null
  to: number
  requests: number
  successful_requests: number
  failed_requests: number
  legacy_requests: number
  input_tokens: number
  output_tokens: number
  cache_input_tokens: number
  total_tokens: number
  compaction_saved_tokens?: number
  estimated_cost_cny?: number
  cache_hit_rate: number
  avg_latency_ms: number
  p95_latency_ms: number
  delta: UsageSummaryDelta
  by_tier?: UsageTierBreakdown[]
  by_scope?: UsageScopeBreakdown[]
  /** 管理员筛选用户时可用；普通用户只会返回自己 */
  available_users: string[]
}

export interface UsageTimeseriesPoint {
  start: number
  requests: number
  input_tokens: number
  output_tokens: number
  cache_input_tokens: number
  total_tokens: number
  cache_hit_rate?: number
  avg_latency_ms: number
}

export interface UsageTimeseries {
  window: UsageWindow
  bucket: string
  from: number
  to: number
  points: UsageTimeseriesPoint[]
}

export interface UsageRecord {
  timestamp: number | null
  started_at: number | null
  call_id: string
  endpoint: string
  username: string
  scope_id?: string
  provider_tier?: string
  actor: string
  kind: string
  model: string
  status: "success" | "error"
  error_code: string
  http_status: number | null
  latency_ms: number | null
  usage_available: boolean
  compaction_saved_tokens?: number
  legacy: boolean
  input_tokens: number
  output_tokens: number
  cache_input_tokens: number
  total_tokens: number
}

export interface UsageRecordsQuery {
  window?: UsageWindow
  username?: string
  page?: number
  size?: number
  status?: "" | "success" | "error"
  model?: string
  actor?: string
  kind?: string
  sort?: "timestamp" | "total_tokens" | "latency_ms"
  order?: "asc" | "desc"
}

export interface UsageRecordsPage {
  page: number
  size: number
  total: number
  items: UsageRecord[]
}

/* ==================== 认证（Cookie 会话） ==================== */

export interface AuthUser {
  username: string
  /** "admin" 或普通用户 */
  role: string
  /** 会话绝对过期时间（Unix 秒） */
  expires_at: number
  /** 回环地址且无账号配置时，自动进入本地模式。 */
  local_mode?: boolean
}

export interface AuthLoginRequest {
  username: string
  password: string
  /** 登录成功后的站内跳转目标，后端会做安全校验 */
  next?: string
}

/* ==================== 剧本库 ==================== */

export interface ScriptSummary {
  script_root: string
  name: string
  chapter_count: number
  player_count: number
  /** 没有封面时为 null，前端退化成占位封面 */
  cover_url: string | null
}

/* ==================== 联机房间 ==================== */

/** 房间状态：waiting 等人/选角色，active 进行中，closed 已关闭。 */
export type RoomStatus = "waiting" | "active" | "closed"

export interface RoomMember {
  username: string
  joined_at: number
  ready: boolean
  role: number | null
  is_owner: boolean
}

export interface RoomMessage {
  id: string
  /** host / player{pid} / system */
  role: string
  content: string
  timestamp: number
  act?: number
  sender_username: string
  visibility?: string
}

export interface RoomSummary {
  room_id: string
  owner_id: string
  script_root: string
  status: string
  created_at: number
  updated_at: number
  member_count: number
  /** {角色编号: 账号名}；JSON 键为字符串 */
  role_owners: Record<string, string>
  ai_player_ids: number[]
  ai_personas?: Record<string, string>
  hint_level?: number
  primary_human_player_id: number | null
  max_act: number
  current_act: number
  started: boolean
  agent_ready: boolean
  player_names: Record<string, string>
}

export interface RoomState extends RoomSummary {
  members: RoomMember[]
  messages: RoomMessage[]
  /** 服务端事件序号：拉快照后从 last_seq 接着订阅 */
  last_seq: number
  first_seq: number
}

export interface RoomInvitation {
  room_id: string
  code: string
  created_by: string
  created_at: number
  expires_at: number
}

export interface RoomMessageCreateResponse {
  message: RoomMessage
  duplicate: boolean
  last_seq: number
}

export interface RoomDeleteResponse {
  room_id: string
  deleted: boolean
}

export interface RoomRelationBoardResponse extends RelationBoardData {
  room_id: string
}

export interface RoomTurnResponse {
  turn_id: string
  actor: string
  reply: string
  current_act: number
  advanced: boolean
  hint_level?: number
  director_source?: string | null
  director_reason?: string | null
  human_message: RoomMessage | null
  message: RoomMessage | null
  messages: RoomMessage[]
  players: number[]
  last_seq: number
}

/** `/rooms/{id}/events` 推来的事件；`seq` 单调递增。 */
export interface RoomEvent {
  seq: number
  type: string
  data: unknown
  durable: boolean
  created_at: number
}
