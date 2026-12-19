"""Request and response models for the FastAPI adapter."""
import os
import posixpath
from typing import Any, Dict, List, Literal, Optional

from pydantic import BaseModel, ConfigDict, Field, StrictInt, field_validator


class SessionCreateRequest(BaseModel):
    script_root: str = Field(default="", description="剧本目录名称（位于 juben/ 下，留空使用默认剧本）")

    @field_validator("script_root")
    @classmethod
    def validate_script_root(cls, value: str) -> str:
        value = value.strip()
        if not value:
            return ""
        if os.path.isabs(value):
            raise ValueError("script_root 必须是项目内的相对目录")
        normalized = posixpath.normpath(value.replace("\\", "/"))
        if normalized in {".", ".."} or normalized.startswith("../") or "/../" in normalized:
            raise ValueError("script_root 不能越过项目目录")
        return normalized


class SessionStartRequest(BaseModel):
    human_pid: int = Field(gt=0, description="真人玩家选择的剧本角色编号")
    ai_personas: Optional[Dict[int, str]] = Field(
        default=None,
        description="可选。开局为各 AI 角色指定性格标签（传 'auto' 或省略表示自动分配，传 'none' 表示不加标签）。",
    )


class PlayerPersonaResponse(BaseModel):
    id: str
    label: str
    summary: str


class NoteCreateRequest(BaseModel):
    title: str = Field(description="笔记标题")
    content: str = Field(default="", description="Markdown 笔记正文")

    @field_validator("title")
    @classmethod
    def validate_title(cls, value: str) -> str:
        value = value.strip()
        if not value:
            raise ValueError("笔记标题不能为空")
        return value


class NoteUpdateRequest(BaseModel):
    title: str = Field(description="笔记标题")
    content: str = Field(description="Markdown 笔记正文")
    expected_revision: Optional[int] = Field(
        default=None,
        ge=1,
        description="可选。用于检测并发编辑冲突的笔记版本号",
    )

    @field_validator("title")
    @classmethod
    def validate_title(cls, value: str) -> str:
        value = value.strip()
        if not value:
            raise ValueError("笔记标题不能为空")
        return value


class HealthResponse(BaseModel):
    status: str
    sessions: int
    api_configured: bool
    api_status: str = "unconfigured"
    api_error_code: str = ""
    api_error_message: str = ""
    api_checked_at: float = 0.0


class SessionSummaryResponse(BaseModel):
    session_id: str
    script_root: str
    created_at: float
    last_seen_at: float
    current_act: int
    started: bool
    agent_ready: bool


class ChatMessageResponse(BaseModel):
    id: str = ""
    role: str
    content: str
    timestamp: float
    act: int = -1
    visibility: Optional[str] = None


class NoteResponse(BaseModel):
    id: str
    title: str
    content: str
    created_at: float
    updated_at: float
    revision: int


class SessionStateResponse(SessionSummaryResponse):
    human_player_id: Optional[int] = None
    ai_player_ids: List[int] = Field(default_factory=list)
    ai_personas: Dict[int, str] = Field(default_factory=dict)
    hint_level: int = 0
    player_names: Dict[int, str] = Field(default_factory=dict)
    discuss_messages: List[ChatMessageResponse] = Field(default_factory=list)
    notes: List[NoteResponse] = Field(default_factory=list)


class SessionStartResponse(BaseModel):
    session_id: str
    human_pid: int
    agent_ready: bool
    ai_personas: Dict[int, str] = Field(default_factory=dict)


class SessionDeleteResponse(BaseModel):
    session_id: str
    deleted: bool


class ContextCompactionSettingsUpdateRequest(BaseModel):
    auto_compress_token_limit: int = Field(
        ge=0,
        description="上下文预计 token 超过该值时自动压缩；0 表示关闭。",
    )


ContextCompactionScope = Literal["host", "players", "all"]


class ContextCompactionScopeRequest(BaseModel):
    scope: ContextCompactionScope = Field(
        description="手动压缩范围：host、players 或 all。",
    )


class ContextCompactionActorResponse(BaseModel):
    actor: str
    active: bool
    summary_chars: int = 0
    summarized_raw_message_count: int = 0
    recent_start_act: int = -1
    created_at: float = 0.0


class ContextCompactionStatusResponse(BaseModel):
    session_id: Optional[str] = None
    room_id: Optional[str] = None
    auto_compress_token_limit: int = 0
    actors: List[ContextCompactionActorResponse] = Field(default_factory=list)


class ContextCompactionRestoreRequest(BaseModel):
    actor: str = Field(min_length=1, max_length=32)

    @field_validator("actor")
    @classmethod
    def _strip_actor(cls, value: str) -> str:
        value = value.strip()
        if not value:
            raise ValueError("actor 不能为空")
        return value


class ContextCompactionRestoreResponse(BaseModel):
    session_id: Optional[str] = None
    room_id: Optional[str] = None
    actor: str
    restored: bool
    replayed_raw_message_count: int = 0


class ContextCompactionBatchActorResponse(BaseModel):
    actor: str
    summary_chars: int = 0
    summarized_raw_message_count: int = 0
    recent_start_act: int = -1
    restored: bool = False
    replayed_raw_message_count: int = 0


class ContextCompactionBatchResponse(BaseModel):
    session_id: Optional[str] = None
    room_id: Optional[str] = None
    action: Literal["compress", "restore"]
    scope: ContextCompactionScope
    count: int = 0
    actors: List[ContextCompactionBatchActorResponse] = Field(default_factory=list)
    skipped_actors: List[str] = Field(default_factory=list)


class ChapterDigestRequest(BaseModel):
    actor: str = Field(min_length=1, max_length=32)
    act: int = Field(ge=0)


class ChapterDigestResponse(BaseModel):
    session_id: Optional[str] = None
    room_id: Optional[str] = None
    actor: str
    act: int
    digest: str
    cached: bool = False


class NoteDeleteResponse(BaseModel):
    note_id: str
    deleted: bool


class ErrorBody(BaseModel):
    code: str
    message: str
    details: Dict[str, Any] = Field(default_factory=dict)


class ErrorResponse(BaseModel):
    error: ErrorBody


class PlayerSpecResponse(BaseModel):
    pid: int
    name: str


class BootstrapResponse(BaseModel):
    session_id: str
    script_root: str
    players: List[PlayerSpecResponse] = Field(default_factory=list)
    max_act: int
    human_player_id: Optional[int] = None
    started: bool


class ClueImageResponse(BaseModel):
    name: str
    url: str


class ClueChapterResponse(BaseModel):
    session_id: str
    act: int
    title: str
    content: str
    images: List[ClueImageResponse] = Field(default_factory=list)


# ==================== 私人人物关系板 ====================


class RelationPosition(BaseModel):
    model_config = ConfigDict(extra="forbid")

    x: float
    y: float


class RelationNodeResponse(BaseModel):
    model_config = ConfigDict(extra="forbid")

    id: str = Field(min_length=1, max_length=64)
    player_id: Optional[StrictInt] = None
    label: str = Field(max_length=80)
    aliases: List[str] = Field(default_factory=list, max_length=8)
    note: str = Field(default="", max_length=2000)
    position: RelationPosition

    @field_validator("aliases")
    @classmethod
    def validate_aliases(cls, value: List[str]) -> List[str]:
        if any(len(alias) > 32 for alias in value):
            raise ValueError("每个 alias 不能超过 32 个字符")
        return value


RelationCategory = Literal[
    "family",
    "romance",
    "friend",
    "work",
    "hostile",
    "debt",
    "suspect",
    "other",
]
RelationDirection = Literal["forward", "both", "none", "unknown"]
RelationCertainty = Literal["confirmed", "guess", "rumor"]
RelationStatus = Literal["current", "past", "unknown"]


class RelationEdgeResponse(BaseModel):
    model_config = ConfigDict(extra="forbid")

    id: str = Field(min_length=1, max_length=64)
    source_id: str = Field(min_length=1, max_length=64)
    target_id: str = Field(min_length=1, max_length=64)
    label: str = Field(max_length=80)
    category: RelationCategory
    direction: RelationDirection
    certainty: RelationCertainty
    status: RelationStatus
    evidence: str = Field(default="", max_length=1000)
    note: str = Field(default="", max_length=2000)


class RelationBoardResponse(BaseModel):
    model_config = ConfigDict(extra="forbid")

    session_id: str
    revision: int = Field(ge=0)
    nodes: List[RelationNodeResponse] = Field(default_factory=list)
    edges: List[RelationEdgeResponse] = Field(default_factory=list)


class RoomRelationBoardResponse(BaseModel):
    model_config = ConfigDict(extra="forbid")

    room_id: str
    revision: int = Field(ge=0)
    nodes: List[RelationNodeResponse] = Field(default_factory=list)
    edges: List[RelationEdgeResponse] = Field(default_factory=list)


class RelationBoardUpdateRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    expected_revision: StrictInt = Field(ge=0)
    nodes: List[RelationNodeResponse] = Field(max_length=50)
    edges: List[RelationEdgeResponse] = Field(max_length=100)


class RelationBoardSuggestionResponse(BaseModel):
    id: str
    summary: str
    nodes: List[Dict[str, Any]] = Field(default_factory=list)
    edges: List[Dict[str, Any]] = Field(default_factory=list)
    status: Literal["pending", "accepted", "dismissed"] = "pending"
    source: str = "host"
    created_at: float = 0.0


class RelationBoardSuggestionAcceptRequest(BaseModel):
    """可选：仅采纳草案中被玩家勾选的人物节点与关系边索引；留空表示全部采纳。"""

    node_indices: Optional[List[int]] = None
    edge_indices: Optional[List[int]] = None


class RelationBoardSuggestionAcceptResponse(BaseModel):
    suggestion: RelationBoardSuggestionResponse
    board: RelationBoardResponse


class RoomRelationBoardSuggestionAcceptResponse(BaseModel):
    suggestion: RelationBoardSuggestionResponse
    board: RoomRelationBoardResponse


SummaryScope = Literal["full", "chapters"]
NoteSummaryMode = Literal["new", "append"]


class NoteAiSummaryRequest(BaseModel):
    """玩家视角 AI 总结笔记请求（使用主持人同级推理模型）。"""

    model_config = ConfigDict(extra="forbid")

    scope: SummaryScope = "full"
    acts: Optional[List[StrictInt]] = None
    include_discussion: bool = False
    prompt: str = Field(default="", max_length=2000)
    mode: NoteSummaryMode = "new"
    target_note_id: Optional[str] = Field(default=None, max_length=64)


class NoteAiSummaryResponse(BaseModel):
    note: NoteResponse
    mode: NoteSummaryMode = "new"
    scope: SummaryScope = "full"
    acts: List[int] = Field(default_factory=list)
    trimmed_messages: int = 0
    inspected_images: List[str] = Field(default_factory=list)


class RelationBoardAiSummaryRequest(BaseModel):
    """AI 整理人物关系草案请求（复用主持人热 KV Prefix Cache 并强制防剧透）。"""

    model_config = ConfigDict(extra="forbid")

    scope: SummaryScope = "full"
    acts: Optional[List[StrictInt]] = None
    prompt: str = Field(default="", max_length=2000)
    incremental: bool = True


class RelationBoardAiSummaryResponse(BaseModel):
    suggestion: RelationBoardSuggestionResponse
    scope: SummaryScope = "full"
    acts: List[int] = Field(default_factory=list)
    used_host_cache: bool = True
    inspected_images: List[str] = Field(default_factory=list)


class ConfigStatusResponse(BaseModel):
    configured: bool
    model: str
    base_url: str
    api_status: str = "unconfigured"
    api_error_code: str = ""
    api_error_message: str = ""
    api_checked_at: float = 0.0


# ==================== 回合 / 讨论 / 存档 ====================


class HostTurnRequest(BaseModel):
    """真人玩家发给主持人的一条发言，或一次开场白/扶车提示触发。"""

    message: str = Field(default="", description="发给主持人的发言；开局或仅求提示时可留空")
    opening: bool = Field(
        default=False,
        description="True 表示这是开局触发的主持人开场白，不会记录真人发言",
    )
    request_hint: bool = Field(
        default=False,
        description="True 表示主动申请下一级扶车提示（L1→L2→L3，切章自动归零）",
    )

    @field_validator("message")
    @classmethod
    def _strip_message(cls, value: str) -> str:
        return value.strip()


DiscussMode = Literal["auto", "all", "single"]


class DiscussTurnRequest(BaseModel):
    """讨论区发言：可只发真人消息、只让 AI 发言，或两者一起。"""

    content: str = Field(default="", description="真人玩家的发言，可为空")
    player_id: Optional[int] = Field(
        default=None,
        gt=0,
        description="指定发言的 AI 玩家编号；留空表示按 mode/ai_replies 调度",
    )
    ai_replies: int = Field(
        default=0,
        ge=0,
        le=8,
        description="让前 N 个 AI 玩家依次回应；0 表示只要真人发言（当 mode 为空时生效）",
    )
    mode: Optional[DiscussMode] = Field(
        default=None,
        description="可选讨论调度模式：auto（规则+单次无剧透智能接力）、all（全体依次）、single（指定单人）",
    )
    max_speakers: int = Field(
        default=2,
        ge=1,
        le=8,
        description="auto 模式下最多选出几位 AI 玩家接话（默认 2）",
    )

    @field_validator("content")
    @classmethod
    def _strip_content(cls, value: str) -> str:
        return value.strip()


class SaveSummaryResponse(BaseModel):
    save_id: str
    name: str
    saved_at: float
    script_root: str = ""
    current_act: int = -1


class SaveListResponse(BaseModel):
    session_id: str
    saves: List[SaveSummaryResponse] = Field(default_factory=list)


class SaveCreateRequest(BaseModel):
    name: Optional[str] = Field(default=None, description="存档名称，留空自动命名")


class SaveDeleteResponse(BaseModel):
    session_id: str
    save_id: str
    deleted: bool


class SaveLoadResponse(BaseModel):
    session_id: str
    save_id: str
    name: str
    current_act: int
    human_player_id: Optional[int] = None
    ai_player_ids: List[int] = Field(default_factory=list)
    player_names: Dict[int, str] = Field(default_factory=dict)
    discuss_messages: List[ChatMessageResponse] = Field(default_factory=list)
class ManualAdvanceRequest(BaseModel):
    """人工应急手动推进章节请求（仅在极端卡关时使用）。"""

    reason: str = Field(default="", max_length=200)


class ManualAdvanceResponse(BaseModel):
    session_id: Optional[str] = None
    room_id: Optional[str] = None
    previous_act: int
    current_act: int
    max_act: int
    hint_level: int = 0
    reason: str = ""


class RoomTurnCancelResponse(BaseModel):
    room_id: str
    cancelled: bool = False


class ConfigDetailResponse(BaseModel):
    """配置编辑表单的初始值；永远不会回传真实 API Key。"""

    configured: bool = False
    api_key_set: bool = False
    model: str = ""
    base_url: str = ""
    beta_base_url: str = ""
    api_dialect: str = "auto"
    thinking: str = "enabled"
    reasoning_effort: str = "high"
    temperature: float = 0.7
    max_tokens: int = 2048
    top_p: float = 1.0
    system_prompt: str = ""
    # 可选分层模型路由（留空即继承主配置）
    player_model: str = ""
    player_base_url: str = ""
    player_api_key_set: bool = False
    player_api_dialect: str = ""
    player_thinking: str = ""
    player_reasoning_effort: str = ""
    utility_model: str = ""
    utility_base_url: str = ""
    utility_api_key_set: bool = False
    utility_api_dialect: str = ""


class ConfigSaveRequest(BaseModel):
    """只提交要修改的字段；``api_key`` 留空表示保持原有 Key 不变。"""

    api_key: Optional[str] = None
    model: Optional[str] = None
    base_url: Optional[str] = None
    beta_base_url: Optional[str] = None
    api_dialect: Optional[str] = None
    thinking: Optional[str] = None
    reasoning_effort: Optional[str] = None
    temperature: Optional[float] = None
    max_tokens: Optional[int] = None
    top_p: Optional[float] = None
    system_prompt: Optional[str] = None
    # 可选分层模型路由覆盖项
    player_model: Optional[str] = None
    player_base_url: Optional[str] = None
    player_api_key: Optional[str] = None
    player_api_dialect: Optional[str] = None
    player_thinking: Optional[str] = None
    player_reasoning_effort: Optional[str] = None
    utility_model: Optional[str] = None
    utility_base_url: Optional[str] = None
    utility_api_key: Optional[str] = None
    utility_api_dialect: Optional[str] = None


class ConfigSaveResponse(BaseModel):
    saved: bool = True
    configured: bool = False
    api_key_set: bool = False
    model: str = ""
    base_url: str = ""
    config_path: str = ""


class ModelListResponse(BaseModel):
    models: List[str] = Field(default_factory=list)
    error: str = ""


class ConfigTestResponse(BaseModel):
    ok: bool = False
    api_status: str = "error"
    error_code: str = ""
    message: str = ""
    model: str = ""
    latency_ms: int = 0


# ==================== API 用量统计 ====================

UsageWindow = Literal["all", "24h", "7d"]


class UsageSummaryDeltaResponse(BaseModel):
    total_tokens_pct: Optional[float] = None
    requests_pct: Optional[float] = None
    avg_latency_pct: Optional[float] = None
    cache_hit_rate_points: Optional[float] = None


class UsageTierBreakdownResponse(BaseModel):
    tier: str
    requests: int = 0
    input_tokens: int = 0
    output_tokens: int = 0
    cache_input_tokens: int = 0
    total_tokens: int = 0
    cache_hit_rate: float = 0.0
    token_share: float = 0.0
    estimated_cost_cny: float = 0.0


class UsageScopeBreakdownResponse(BaseModel):
    scope_id: str
    requests: int = 0
    total_tokens: int = 0
    cache_hit_rate: float = 0.0
    compaction_saved_tokens: int = 0
    estimated_cost_cny: float = 0.0


class UsageSummaryResponse(BaseModel):
    window: UsageWindow
    from_: Optional[float] = Field(default=None, alias="from")
    to: float
    requests: int
    successful_requests: int
    failed_requests: int
    legacy_requests: int
    input_tokens: int
    output_tokens: int
    cache_input_tokens: int
    total_tokens: int
    compaction_saved_tokens: int = 0
    estimated_cost_cny: float = 0.0
    cache_hit_rate: float
    avg_latency_ms: float
    p95_latency_ms: int
    delta: UsageSummaryDeltaResponse
    by_tier: List[UsageTierBreakdownResponse] = Field(default_factory=list)
    by_scope: List[UsageScopeBreakdownResponse] = Field(default_factory=list)
    available_users: List[str] = Field(default_factory=list)


class UsageTimeseriesPointResponse(BaseModel):
    start: float
    requests: int
    input_tokens: int
    output_tokens: int
    cache_input_tokens: int
    total_tokens: int
    cache_hit_rate: float = 0.0
    avg_latency_ms: float


class UsageTimeseriesResponse(BaseModel):
    window: UsageWindow
    bucket: str
    from_: float = Field(alias="from")
    to: float
    points: List[UsageTimeseriesPointResponse] = Field(default_factory=list)


class UsageRecordResponse(BaseModel):
    timestamp: Optional[float] = None
    started_at: Optional[float] = None
    call_id: str
    endpoint: str
    username: str = ""
    scope_id: str = ""
    provider_tier: str = "host"
    actor: str
    kind: str
    model: str
    status: str
    error_code: str
    http_status: Optional[int] = None
    latency_ms: Optional[int] = None
    usage_available: bool
    compaction_saved_tokens: int = 0
    legacy: bool
    input_tokens: int
    output_tokens: int
    cache_input_tokens: int
    total_tokens: int


class UsageRecordsResponse(BaseModel):
    page: int
    size: int
    total: int
    items: List[UsageRecordResponse] = Field(default_factory=list)



# ==================== 联机房间 ====================


class RoomCreateRequest(SessionCreateRequest):
    """创建房间；默认使用与单人会话相同的剧本目录。"""


class RoomJoinRequest(BaseModel):
    code: str = Field(min_length=1, max_length=128, description="房间邀请码")

    @field_validator("code")
    @classmethod
    def _strip_code(cls, value: str) -> str:
        return value.strip()


class RoomMemberUpdateRequest(BaseModel):
    role: Optional[int] = Field(
        default=None,
        gt=0,
        description="选择角色；显式传 null 表示释放当前角色",
    )
    ready: Optional[bool] = Field(
        default=None,
        description="准备状态",
    )


class RoomInvitationResponse(BaseModel):
    room_id: str
    code: str
    created_by: str
    created_at: float
    expires_at: float


class RoomMemberResponse(BaseModel):
    username: str
    joined_at: float
    ready: bool
    role: Optional[int] = None
    is_owner: bool = False


class RoomMessageResponse(BaseModel):
    id: str
    role: str
    content: str
    timestamp: float
    act: int = -1
    sender_username: str = ""
    visibility: Optional[str] = None


class RoomStartRequest(BaseModel):
    ai_personas: Optional[Dict[int, str]] = Field(
        default=None,
        description="可选。房主开局时为未选角色的 AI 玩家指定性格标签。",
    )


class RoomSummaryResponse(BaseModel):
    room_id: str
    owner_id: str
    script_root: str
    status: str
    created_at: float
    updated_at: float
    member_count: int
    role_owners: Dict[int, str] = Field(default_factory=dict)
    ai_player_ids: List[int] = Field(default_factory=list)
    ai_personas: Dict[int, str] = Field(default_factory=dict)
    hint_level: int = 0
    primary_human_player_id: Optional[int] = None
    max_act: int = -1
    current_act: int = -1
    started: bool = False
    agent_ready: bool = False
    player_names: Dict[int, str] = Field(default_factory=dict)


class RoomStateResponse(RoomSummaryResponse):
    members: List[RoomMemberResponse] = Field(default_factory=list)
    messages: List[RoomMessageResponse] = Field(default_factory=list)
    last_seq: int = 0
    first_seq: int = 0


class RoomMemberUpdateResponse(BaseModel):
    room_id: str
    username: str
    role: Optional[int] = None
    ready: bool


class RoomLeaveResponse(BaseModel):
    room_id: str
    left: bool


class RoomCloseResponse(BaseModel):
    room_id: str
    status: str


class RoomDeleteResponse(BaseModel):
    room_id: str
    deleted: bool


class RoomMessageCreateResponse(BaseModel):
    message: RoomMessageResponse
    duplicate: bool = False
    last_seq: int = 0


class RoomHostTurnRequest(BaseModel):
    message: str = Field(default="", description="发给主持人的发言")
    opening: bool = Field(default=False, description="是否为开局触发")
    request_hint: bool = Field(
        default=False,
        description="True 表示主动申请下一级扶车提示（L1→L2→L3，切章自动归零）",
    )
    client_message_id: str = Field(
        default="",
        max_length=128,
        description="客户端消息 ID，用于断线重试去重",
    )

    @field_validator("message", "client_message_id")
    @classmethod
    def _strip_text(cls, value: str) -> str:
        return value.strip()


class RoomMessageRequest(BaseModel):
    message: str = Field(min_length=1, description="房间讨论区发言")
    client_message_id: str = Field(
        default="",
        max_length=128,
        description="客户端消息 ID，用于断线重试去重",
    )

    @field_validator("message", "client_message_id")
    @classmethod
    def _strip_text(cls, value: str) -> str:
        return value.strip()


class RoomAiTurnRequest(BaseModel):
    player_id: Optional[int] = Field(default=None, gt=0)
    ai_replies: int = Field(default=0, ge=0, le=8)
    mode: Optional[DiscussMode] = Field(
        default=None,
        description="可选调度模式：auto（规则+单次无剧透智能接力）、all（全体依次）、single（指定单人）",
    )
    max_speakers: int = Field(default=2, ge=1, le=8)
    client_message_id: str = Field(
        default="",
        max_length=128,
        description="客户端回合 ID，用于断线重试去重",
    )

    @field_validator("client_message_id")
    @classmethod
    def _strip_client_message_id(cls, value: str) -> str:
        return value.strip()


class RoomTurnResponse(BaseModel):
    turn_id: str
    actor: str
    reply: str = ""
    current_act: int = -1
    advanced: bool = False
    cancelled: bool = False
    hint_level: int = 0
    director_source: Optional[str] = None
    director_reason: Optional[str] = None
    human_message: Optional[RoomMessageResponse] = None
    message: Optional[RoomMessageResponse] = None
    messages: List[RoomMessageResponse] = Field(default_factory=list)
    players: List[int] = Field(default_factory=list)
    last_seq: int = 0


class RoomEventResponse(BaseModel):
    seq: int
    type: str
    data: Any = None
    durable: bool = True
    created_at: float


class RoomClueImageResponse(BaseModel):
    name: str
    url: str


class RoomClueChapterResponse(BaseModel):
    room_id: str
    act: int
    role: int
    title: str
    content: str
    images: List[RoomClueImageResponse] = Field(default_factory=list)


class RoomSaveListResponse(BaseModel):
    room_id: str
    saves: List[SaveSummaryResponse] = Field(default_factory=list)


class RoomSaveCreateRequest(BaseModel):
    name: Optional[str] = Field(default=None, max_length=200)


class RoomSaveCreateResponse(BaseModel):
    room_id: str
    save_id: str
    name: str
    saves: List[SaveSummaryResponse] = Field(default_factory=list)


class RoomSaveDeleteResponse(BaseModel):
    room_id: str
    save_id: str
    deleted: bool

class ScriptSummaryResponse(BaseModel):
    """剧本库（项目根目录下的剧本目录）里的一项。"""

    script_root: str
    name: str
    chapter_count: int = 0
    player_count: int = 0
    #: 有封面时才给；前端拿不到就退化成占位封面
    cover_url: Optional[str] = None
