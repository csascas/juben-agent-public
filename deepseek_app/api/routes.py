"""HTTP routes for the FastAPI adapter."""
import asyncio
import contextlib
import json
import os
import re
import threading
import time
from typing import Any, Callable, Dict, List, Optional, TypeVar
from urllib.parse import quote

from fastapi import APIRouter, Body, Query, Request, status
from fastapi.responses import Response, StreamingResponse
from starlette.concurrency import run_in_threadpool

from .auth import AuthUser
from .errors import ApiError
from .image_variants import ImageVariant, image_response, quote_image_name
from .registry import SessionNotFoundError, SessionRecord, SessionRegistry
from .schemas import (
    BootstrapResponse,
    ChapterDigestRequest,
    ChapterDigestResponse,
    ClueChapterResponse,
    ClueImageResponse,
    ConfigDetailResponse,
    ConfigSaveRequest,
    ConfigSaveResponse,
    ConfigStatusResponse,
    ConfigTestResponse,
    ContextCompactionBatchResponse,
    ContextCompactionRestoreRequest,
    ContextCompactionRestoreResponse,
    ContextCompactionScopeRequest,
    ContextCompactionSettingsUpdateRequest,
    ContextCompactionStatusResponse,
    DiscussTurnRequest,
    ModelListResponse,
    HealthResponse,
    HostTurnRequest,
    ManualAdvanceRequest,
    ManualAdvanceResponse,
    NoteAiSummaryRequest,
    NoteAiSummaryResponse,
    NoteCreateRequest,
    NoteDeleteResponse,
    NoteResponse,
    NoteUpdateRequest,
    PlayerPersonaResponse,
    PlayerSpecResponse,
    RelationBoardAiSummaryRequest,
    RelationBoardAiSummaryResponse,
    RelationBoardResponse,
    RelationBoardSuggestionAcceptRequest,
    RelationBoardSuggestionAcceptResponse,
    RelationBoardSuggestionResponse,
    RelationBoardUpdateRequest,
    SaveCreateRequest,
    SaveDeleteResponse,
    SaveListResponse,
    SaveLoadResponse,
    SaveSummaryResponse,
    ScriptSummaryResponse,
    SessionCreateRequest,
    SessionDeleteResponse,
    SessionStartRequest,
    SessionStartResponse,
    SessionStateResponse,
    SessionSummaryResponse,
)
from ..api_log import classify_error, public_error_message, usage_game_scope
from ..llm import (
    clear_provider_health,
    get_provider_health,
    probe_llm_connection,
    record_provider_error,
)
from ..application.relation_board import RelationBoardRevisionConflict
from ..application.game_service import ContextCompactionError
from ..application.slash_commands import (
    INVALID_COMMAND_CODE,
    SUPPORTED_SLASH_COMMANDS,
    invalid_command_message,
    is_slash_statement,
)
from juben_killer.juben_loader import (
    NON_SCRIPT_DIRS as _NON_SCRIPT_DIRS,
    discover_script_dirs,
    is_script_dir as _is_script_dir,
    resolve_script_dir,
)
from juben_killer.prompt_engine import list_player_personas

router = APIRouter(prefix="/api/v1")
_T = TypeVar("_T")


def _registry(request: Request) -> SessionRegistry:
    return request.app.state.session_registry


def _auth_user(request: Request) -> Optional[AuthUser]:
    return getattr(request.state, "auth_user", None)


def _owner_filter(request: Request) -> Optional[str]:
    user = _auth_user(request)
    if user is None or user.role == "admin":
        return None
    return user.username


def _owner_id(request: Request) -> str:
    user = _auth_user(request)
    return user.username if user is not None else ""


def _require_admin(request: Request) -> None:
    user = _auth_user(request)
    auth_enabled = getattr(request.app.state, "auth_manager", None) is not None
    if auth_enabled and user is None:
        raise ApiError(
            status_code=401,
            code="authentication_required",
            message="请先登录",
        )
    if user is not None and user.role != "admin":
        raise ApiError(
            status_code=403,
            code="admin_required",
            message="需要管理员权限",
        )


def _record(request: Request, session_id: str) -> SessionRecord:
    return _registry(request).get(
        session_id,
        touch=True,
        owner_id=_owner_filter(request),
    )


def _note_or_404(record: SessionRecord, note_id: str):
    note = record.service.notes.get(note_id)
    if note is None:
        raise ApiError(
            status_code=404,
            code="note_not_found",
            message=f"笔记 '{note_id}' 不存在",
        )
    return note


async def _run_locked(
    record: SessionRecord,
    func: Callable[..., _T],
    *args: Any,
    **kwargs: Any,
) -> _T:
    """Run a synchronous service call under a session lock in a worker thread."""

    def invoke() -> _T:
        with record.lock:
            try:
                return func(*args, **kwargs)
            except (ApiError, ValueError, KeyError):
                raise
            except ContextCompactionError as exc:
                raise ApiError(
                    status_code=409,
                    code=exc.code,
                    message=exc.message,
                ) from exc
            except Exception as exc:  # noqa: BLE001
                err_code, _status = classify_error(exc)
                record_provider_error(exc, getattr(record.service, "config", None))
                raise ApiError(
                    status_code=502,
                    code=err_code or "upstream_error",
                    message=public_error_message(exc),
                ) from exc

    return await run_in_threadpool(invoke)


async def _run_reads(func: Callable[..., _T], *args: Any, **kwargs: Any) -> _T:
    """Run a read-only service call in a worker thread **without** the session lock.

    只读接口（会话快照 / 角色清单 / 章节正文 / 笔记列表 / 存档列表）不修改对局状态，
    而且 :class:`GameState` 内部已经有自己的锁；如果它们也去抢会话锁，就会被一个
    正在流式生成、要跑几十秒的回合堵住，表现为「生成中一翻页就卡死」。
    """
    return await run_in_threadpool(func, *args, **kwargs)


def _session_summary(record: SessionRecord) -> SessionSummaryResponse:
    state = record.service.session_state()
    return SessionSummaryResponse(
        session_id=record.session_id,
        script_root=state["script_root"],
        created_at=record.created_at,
        last_seen_at=record.last_seen_at,
        current_act=state["current_act"],
        started=state["started"],
        agent_ready=state["agent_ready"],
    )


@router.get("/health", response_model=HealthResponse)
async def health(request: Request) -> HealthResponse:
    registry = _registry(request)
    client = request.app.state.client
    config = request.app.state.config
    upstream = get_provider_health(config, client)
    return HealthResponse(
        status="ok",
        sessions=registry.count(),
        api_configured=bool(client is not None and config.get("model")),
        **upstream,
    )


@router.post(
    "/sessions",
    response_model=SessionSummaryResponse,
    status_code=status.HTTP_201_CREATED,
)
async def create_session(
    payload: SessionCreateRequest,
    request: Request,
) -> SessionSummaryResponse:
    try:
        record = await run_in_threadpool(
            _registry(request).create,
            payload.script_root,
            _owner_id(request),
        )
    except FileNotFoundError as exc:
        raise ApiError(
            status_code=404,
            code="script_not_found",
            message=f"剧本目录不存在：{payload.script_root}",
        ) from exc
    except OSError as exc:
        raise ApiError(
            status_code=400,
            code="invalid_script_root",
            message=f"无法加载剧本目录：{payload.script_root}",
        ) from exc
    return _session_summary(record)


@router.get("/sessions", response_model=List[SessionSummaryResponse])
async def list_sessions(request: Request) -> List[SessionSummaryResponse]:
    summaries = _registry(request).list_summaries(
        owner_id=_owner_filter(request)
    )
    return [
        SessionSummaryResponse(
            session_id=str(item["session_id"]),
            script_root=str(item["script_root"]),
            created_at=float(item["created_at"]),
            last_seen_at=float(item["last_seen_at"]),
            current_act=int(item["current_act"]),
            started=bool(item["started"]),
            agent_ready=bool(item["agent_ready"]),
        )
        for item in summaries
    ]


@router.get("/sessions/{session_id}", response_model=SessionStateResponse)
async def get_session(session_id: str, request: Request) -> SessionStateResponse:
    record = _record(request, session_id)
    def snapshot() -> SessionStateResponse:
        state = record.service.session_state()
        return SessionStateResponse(
            session_id=record.session_id,
            script_root=state["script_root"],
            created_at=record.created_at,
            last_seen_at=record.last_seen_at,
            current_act=state["current_act"],
            human_player_id=state["human_player_id"],
            ai_player_ids=state["ai_player_ids"],
            ai_personas=state.get("ai_personas", {}),
            hint_level=int(state.get("hint_level", 0) or 0),
            player_names=state["player_names"],
            started=state["started"],
            agent_ready=state["agent_ready"],
            discuss_messages=state["discuss_messages"],
            notes=state["notes"],
        )
    return await _run_reads(snapshot)


@router.delete(
    "/sessions/{session_id}",
    response_model=SessionDeleteResponse,
)
async def delete_session(
    session_id: str,
    request: Request,
) -> SessionDeleteResponse:
    try:
        record = await run_in_threadpool(
            _registry(request).delete,
            session_id,
            _owner_filter(request),
        )
    except SessionNotFoundError:
        raise
    return SessionDeleteResponse(session_id=record.session_id, deleted=True)


@router.post(
    "/sessions/{session_id}/start",
    response_model=SessionStartResponse,
)
async def start_session(
    session_id: str,
    payload: SessionStartRequest,
    request: Request,
) -> SessionStartResponse:
    record = _record(request, session_id)
    def start() -> bool:
        script = record.service.script
        if script is None:
            raise ApiError(
                status_code=409,
                code="script_not_loaded",
                message="剧本尚未加载",
            )
        if payload.human_pid not in script.player_ids:
            raise ApiError(
                status_code=400,
                code="invalid_human_player",
                message=f"角色 {payload.human_pid} 不在当前剧本中",
                details={"player_ids": list(script.player_ids)},
            )
        try:
            ready = record.service.start_game(
                payload.human_pid,
                request.app.state.client,
                request.app.state.config,
                ai_personas=payload.ai_personas,
            )
        except ValueError as exc:
            raise ApiError(
                status_code=400,
                code="invalid_start_config",
                message=str(exc),
            ) from exc
        record.persist()
        return ready
    agent_ready = await _run_locked(record, start)
    return SessionStartResponse(
        session_id=record.session_id,
        human_pid=payload.human_pid,
        agent_ready=agent_ready,
        ai_personas=record.service.state.ai_personas_snapshot(),
    )


@router.get("/personas", response_model=List[PlayerPersonaResponse])
async def list_personas() -> List[PlayerPersonaResponse]:
    """返回开局可选的剧本杀玩家性格标签库。"""
    return [PlayerPersonaResponse(**item) for item in list_player_personas()]


@router.get(
    "/sessions/{session_id}/notes",
    response_model=List[NoteResponse],
)
async def list_notes(
    session_id: str,
    request: Request,
    query: str = Query(default="", description="按标题或正文搜索。"),
) -> List[NoteResponse]:
    record = _record(request, session_id)
    notes = await _run_reads(record.service.notes.list, query)
    return [NoteResponse.model_validate(note) for note in notes]


@router.post(
    "/sessions/{session_id}/notes",
    response_model=NoteResponse,
    status_code=status.HTTP_201_CREATED,
)
async def create_note(
    session_id: str,
    payload: NoteCreateRequest,
    request: Request,
) -> NoteResponse:
    record = _record(request, session_id)
    def create() -> dict:
        note = record.service.notes.create(payload.title, payload.content)
        record.service.notify_notes_changed()
        record.persist()
        return note
    note = await _run_locked(record, create)
    return NoteResponse.model_validate(note)


@router.post(
    "/sessions/{session_id}/notes/ai-summary",
    response_model=NoteAiSummaryResponse,
)
async def ai_summarize_notes(
    session_id: str,
    payload: NoteAiSummaryRequest,
    request: Request,
) -> NoteAiSummaryResponse:
    """以当前玩家视角调用主持人同级模型自动总结笔记（支持全量或指定章节划重点）。"""
    record = _record(request, session_id)

    def summarize() -> Dict[str, Any]:
        _require_agents(record)
        try:
            with usage_game_scope("session", session_id):
                result = record.service.summarize_notes(
                    scope=payload.scope,
                    acts=payload.acts,
                    include_discussion=payload.include_discussion,
                    prompt=payload.prompt,
                    mode=payload.mode,
                    target_note_id=payload.target_note_id,
                )
        except KeyError as exc:
            raise ApiError(404, "note_not_found", str(exc)) from exc
        except ValueError as exc:
            raise ApiError(400, "invalid_summary_request", str(exc)) from exc
        except RuntimeError as exc:
            raise ApiError(400, "agent_not_ready", str(exc)) from exc
        except Exception as exc:  # noqa: BLE001
            err_code, _status = classify_error(exc)
            record_provider_error(exc, record.service.config)
            raise ApiError(
                502,
                err_code or "upstream_error",
                public_error_message(exc),
            ) from exc
        with record.lock:
            record.persist()
        return result

    result = await run_in_threadpool(summarize)
    return NoteAiSummaryResponse(
        note=NoteResponse.model_validate(result["note"]),
        mode=result["mode"],
        scope=result["scope"],
        acts=result["acts"],
        trimmed_messages=int(result.get("trimmed_messages") or 0),
        inspected_images=list(result.get("inspected_images") or []),
    )


@router.get(
    "/sessions/{session_id}/notes/{note_id}",
    response_model=NoteResponse,
)
async def get_note(
    session_id: str,
    note_id: str,
    request: Request,
) -> NoteResponse:
    record = _record(request, session_id)
    note = await _run_reads(_note_or_404, record, note_id)
    return NoteResponse.model_validate(note)


@router.patch(
    "/sessions/{session_id}/notes/{note_id}",
    response_model=NoteResponse,
)
async def update_note(
    session_id: str,
    note_id: str,
    payload: NoteUpdateRequest,
    request: Request,
) -> NoteResponse:
    record = _record(request, session_id)
    def update() -> dict:
        _note_or_404(record, note_id)
        try:
            note = record.service.notes.update(
                note_id,
                payload.title,
                payload.content,
                payload.expected_revision,
            )
        except KeyError as exc:
            raise ApiError(
                status_code=404,
                code="note_not_found",
                message=f"笔记 '{note_id}' 不存在",
            ) from exc
        except ValueError as exc:
            message = str(exc)
            is_conflict = any(
                marker in message.lower()
                for marker in ("revision", "修订", "冲突", "stale")
            )
            raise ApiError(
                status_code=409 if is_conflict else 400,
                code=(
                    "note_revision_conflict"
                    if is_conflict
                    else "invalid_note_update"
                ),
                message=message,
            ) from exc
        record.service.notify_notes_changed()
        record.persist()
        return note
    note = await _run_locked(record, update)
    return NoteResponse.model_validate(note)


@router.delete(
    "/sessions/{session_id}/notes/{note_id}",
    response_model=NoteDeleteResponse,
)
async def delete_note(
    session_id: str,
    note_id: str,
    request: Request,
) -> NoteDeleteResponse:
    record = _record(request, session_id)
    def delete() -> None:
        deleted = record.service.notes.delete(note_id)
        if not deleted:
            raise ApiError(
                status_code=404,
                code="note_not_found",
                message=f"笔记 '{note_id}' 不存在",
            )
        record.service.notify_notes_changed()
        record.persist()
    await _run_locked(record, delete)
    return NoteDeleteResponse(note_id=note_id, deleted=True)


# ==================== 私人人物关系板 ====================


@router.get(
    "/sessions/{session_id}/relation-board",
    response_model=RelationBoardResponse,
)
async def get_relation_board(
    session_id: str,
    request: Request,
) -> RelationBoardResponse:
    """返回当前玩家自己维护的人物关系板。"""
    record = _record(request, session_id)
    board = await _run_reads(record.service.relation_board.snapshot)
    return RelationBoardResponse(session_id=session_id, **board)


@router.put(
    "/sessions/{session_id}/relation-board",
    response_model=RelationBoardResponse,
)
async def replace_relation_board(
    session_id: str,
    payload: RelationBoardUpdateRequest,
    request: Request,
) -> RelationBoardResponse:
    """原子替换整张关系板，并用 revision 拒绝过期写入。"""
    record = _record(request, session_id)

    def update() -> dict:
        try:
            board = record.service.relation_board.update(
                payload.expected_revision,
                [node.model_dump() for node in payload.nodes],
                [edge.model_dump() for edge in payload.edges],
            )
        except RelationBoardRevisionConflict as exc:
            raise ApiError(
                status_code=409,
                code="relation_board_revision_conflict",
                message=str(exc),
            ) from exc
        except ValueError as exc:
            raise ApiError(
                status_code=400,
                code="invalid_relation_board",
                message=str(exc),
            ) from exc
        record.persist()
        return board

    board = await _run_locked(record, update)
    return RelationBoardResponse(session_id=session_id, **board)


@router.post(
    "/sessions/{session_id}/relation-board/ai-summary",
    response_model=RelationBoardAiSummaryResponse,
)
async def ai_summarize_relation_board(
    session_id: str,
    payload: RelationBoardAiSummaryRequest,
    request: Request,
) -> RelationBoardAiSummaryResponse:
    """复用主持人热 KV Prefix Cache 生成防剧透个人人物关系板待审核草案。"""
    record = _record(request, session_id)

    def summarize() -> Dict[str, Any]:
        _require_agents(record)
        try:
            with usage_game_scope("session", session_id):
                result = record.service.summarize_relation_board(
                    scope=payload.scope,
                    acts=payload.acts,
                    prompt=payload.prompt,
                    incremental=payload.incremental,
                )
        except ValueError as exc:
            raise ApiError(400, "invalid_summary_request", str(exc)) from exc
        except RuntimeError as exc:
            raise ApiError(400, "agent_not_ready", str(exc)) from exc
        except Exception as exc:  # noqa: BLE001
            err_code, _status = classify_error(exc)
            record_provider_error(exc, record.service.config)
            raise ApiError(
                502,
                err_code or "upstream_error",
                public_error_message(exc),
            ) from exc
        with record.lock:
            record.persist()
        return result

    result = await run_in_threadpool(summarize)
    return RelationBoardAiSummaryResponse(
        suggestion=RelationBoardSuggestionResponse.model_validate(
            result["suggestion"]
        ),
        scope=result["scope"],
        acts=result["acts"],
        used_host_cache=bool(result.get("used_host_cache", True)),
        inspected_images=list(result.get("inspected_images") or []),
    )


@router.get(
    "/sessions/{session_id}/relation-board/suggestions",
    response_model=List[RelationBoardSuggestionResponse],
)
async def list_relation_board_suggestions(
    session_id: str,
    request: Request,
) -> List[RelationBoardSuggestionResponse]:
    record = _record(request, session_id)
    suggestions = await _run_reads(record.service.list_relation_suggestions)
    return [
        RelationBoardSuggestionResponse.model_validate(item)
        for item in suggestions
    ]


@router.post(
    "/sessions/{session_id}/relation-board/suggestions/{suggestion_id}/accept",
    response_model=RelationBoardSuggestionAcceptResponse,
)
async def accept_relation_board_suggestion(
    session_id: str,
    suggestion_id: str,
    request: Request,
    payload: Optional[RelationBoardSuggestionAcceptRequest] = Body(default=None),
) -> RelationBoardSuggestionAcceptResponse:
    record = _record(request, session_id)

    def accept() -> Dict[str, Any]:
        try:
            result = record.service.accept_relation_suggestion(
                suggestion_id,
                node_indices=(payload.node_indices if payload else None),
                edge_indices=(payload.edge_indices if payload else None),
            )
        except KeyError as exc:
            raise ApiError(404, "suggestion_not_found", str(exc)) from exc
        except ValueError as exc:
            raise ApiError(400, "invalid_relation_board", str(exc)) from exc
        record.persist()
        return result

    result = await _run_locked(record, accept)
    return RelationBoardSuggestionAcceptResponse(
        suggestion=RelationBoardSuggestionResponse.model_validate(
            result["suggestion"]
        ),
        board=RelationBoardResponse(session_id=session_id, **result["board"]),
    )


@router.post(
    "/sessions/{session_id}/relation-board/suggestions/{suggestion_id}/dismiss",
    response_model=RelationBoardSuggestionResponse,
)
async def dismiss_relation_board_suggestion(
    session_id: str,
    suggestion_id: str,
    request: Request,
) -> RelationBoardSuggestionResponse:
    record = _record(request, session_id)

    def dismiss() -> Dict[str, Any]:
        try:
            updated = record.service.dismiss_relation_suggestion(suggestion_id)
        except KeyError as exc:
            raise ApiError(404, "suggestion_not_found", str(exc)) from exc
        record.persist()
        return updated

    updated = await _run_locked(record, dismiss)
    return RelationBoardSuggestionResponse.model_validate(updated)


# ==================== 剧本目录、线索与运行时状态 ====================

_MEDIA_TYPES = {
    ".jpg": "image/jpeg",
    ".jpeg": "image/jpeg",
    ".png": "image/png",
    ".gif": "image/gif",
    ".webp": "image/webp",
}


def _chapter_title(content: str, act: int) -> str:
    """取章节里第一个 Markdown 标题作为展示标题。"""
    for line in (content or "").splitlines():
        text = line.strip()
        if not text:
            continue
        if text.startswith("#"):
            text = text.lstrip("#").strip()
            if text:
                return text
            continue
        return text
    return f"第 {act} 章"


def _started_context(record: SessionRecord):
    """校验会话已加载剧本且已开局，返回 (service, bundle, human_pid)。"""
    service = record.service
    bundle = service.script
    if bundle is None:
        raise ApiError(
            status_code=409,
            code="script_not_loaded",
            message="会话尚未加载剧本",
        )
    human_pid = service.state.human_player_id
    if human_pid is None:
        raise ApiError(
            status_code=409,
            code="session_not_started",
            message="请先选择角色开局",
        )
    return service, bundle, human_pid


def _clue_context(record: SessionRecord, act: int):
    """校验章节对真人玩家可见，返回 (service, bundle, human_pid)。"""
    service, bundle, human_pid = _started_context(record)
    if act < 0 or act > int(bundle.max_act):
        raise ApiError(
            status_code=404,
            code="chapter_not_found",
            message=f"第 {act} 章不存在",
        )
    if act > int(service.state.current_act):
        raise ApiError(
            status_code=403,
            code="chapter_locked",
            message=f"第 {act} 章尚未解锁",
        )
    return service, bundle, human_pid


@router.get(
    "/sessions/{session_id}/bootstrap",
    response_model=BootstrapResponse,
)
async def get_session_bootstrap(
    session_id: str,
    request: Request,
) -> BootstrapResponse:
    """返回开局所需的剧本元数据：全部角色与章节总数。"""
    record = _record(request, session_id)

    def read() -> BootstrapResponse:
        service = record.service
        bundle = service.script
        if bundle is None:
            raise ApiError(
                status_code=409,
                code="script_not_loaded",
                message="会话尚未加载剧本",
            )
        return BootstrapResponse(
            session_id=session_id,
            script_root=service.script_root,
            players=[
                PlayerSpecResponse(pid=pid, name=bundle.player_name_hint(pid))
                for pid in bundle.player_ids
            ],
            max_act=int(bundle.max_act),
            human_player_id=service.state.human_player_id,
            started=int(service.state.current_act) >= 0,
        )

    return await _run_reads(read)


@router.get(
    "/sessions/{session_id}/clues/{act}",
    response_model=ClueChapterResponse,
)
async def get_clue_chapter(
    session_id: str,
    act: int,
    request: Request,
) -> ClueChapterResponse:
    """返回真人玩家视角的章节正文与图片清单，只允许已解锁章节。"""
    record = _record(request, session_id)

    def read() -> ClueChapterResponse:
        _service, bundle, human_pid = _clue_context(record, act)
        content = bundle.player_text(human_pid, act)
        images = []
        for name, _path in bundle.player_image_entries(human_pid, act):
            images.append(
                ClueImageResponse(
                    name=name,
                    url=(
                        f"/api/v1/sessions/{session_id}/clues/{act}"
                        f"/images/{quote_image_name(name)}"
                    ),
                )
            )
        return ClueChapterResponse(
            session_id=session_id,
            act=act,
            title=_chapter_title(content, act),
            content=content,
            images=images,
        )

    return await _run_reads(read)


@router.get("/sessions/{session_id}/clues/{act}/images/{name:path}")
async def get_clue_image(
    session_id: str,
    act: int,
    name: str,
    request: Request,
    variant: ImageVariant = Query(default="full"),
) -> Response:
    """按白名单返回章节图片，避免任意路径读取。"""
    record = _record(request, session_id)

    def resolve() -> str:
        _service, bundle, human_pid = _clue_context(record, act)
        for image_name, path in bundle.player_image_entries(human_pid, act):
            if image_name == name:
                return path
        raise ApiError(
            status_code=404,
            code="image_not_found",
            message=f"图片 {name} 不存在",
        )

    path = await _run_reads(resolve)
    suffix = os.path.splitext(path)[1].lower()
    media_type = _MEDIA_TYPES.get(suffix)
    if media_type is None:
        raise ApiError(
            status_code=415,
            code="unsupported_image_type",
            message=f"不支持的图片格式：{suffix}",
        )
    return await run_in_threadpool(image_response, path, variant, media_type)


# ==================== 剧本库 ====================

#: 封面文件约定：放在剧本目录根下（如 juben/猫岛谋杀循环/cover.jpg），任选其一即可。
_COVER_NAMES = ("cover.jpg", "cover.jpeg", "cover.png", "cover.webp", "cover.gif")


def _script_name(script_dir: str, fallback: str) -> str:
    """优先读取剧本资料中的名称，否则沿用主持人标题。"""
    try:
        with open(os.path.join(script_dir, "script.json"), "r", encoding="utf-8") as handle:
            metadata = json.load(handle)
        name = metadata.get("name") if isinstance(metadata, dict) else None
        if isinstance(name, str) and name.strip():
            return name.strip()
    except (OSError, ValueError, UnicodeError):
        pass
    path = os.path.join(script_dir, "0", "0.md")
    if not os.path.isfile(path):
        return fallback
    try:
        with open(path, "r", encoding="utf-8") as handle:
            text = handle.read()
    except OSError:
        return fallback
    for line in text.splitlines():
        stripped = line.strip()
        if not stripped.startswith("#"):
            continue
        title = stripped.lstrip("#").strip()
        if not title:
            continue
        match = re.search(r"《(.+?)》", title)
        return match.group(1) if match else title
    return fallback


def _script_cover(script_dir: str) -> Optional[str]:
    root = os.path.realpath(script_dir)
    for name in _COVER_NAMES:
        candidate = os.path.realpath(os.path.join(root, name))
        if os.path.commonpath([root, candidate]) == root and os.path.isfile(candidate):
            return candidate
    return None


def _script_counts(script_dir: str) -> tuple:
    host_dir = os.path.join(script_dir, "0")
    try:
        chapters = sum(
            1
            for name in os.listdir(host_dir)
            if name.endswith(".md") and name[:-3].isdigit()
        )
    except OSError:
        chapters = 0
    try:
        # 0/ 是主持人目录，玩家是 1..N
        players = sum(
            1
            for name in os.listdir(script_dir)
            if name.isdigit()
            and int(name) > 0
            and os.path.isdir(os.path.join(script_dir, name))
        )
    except OSError:
        players = 0
    return chapters, players


def _resolve_script_dir(project_root: str, script_root: str) -> str:
    """把 script_root 解成一个仍在项目内的绝对路径（支持 juben/<剧本名> 及旧别名）。"""
    try:
        _canonical, candidate = resolve_script_dir(project_root, script_root)
    except ValueError as exc:
        raise ApiError(400, "invalid_script_root", str(exc)) from exc
    return candidate


@router.get("/scripts", response_model=List[ScriptSummaryResponse])
async def list_scripts(request: Request) -> List[ScriptSummaryResponse]:
    """列出剧本库（juben/<剧本名>/）下所有可用剧本，供剧本库页面使用。"""
    root = request.app.state.project_root

    def scan() -> List[ScriptSummaryResponse]:
        items: List[ScriptSummaryResponse] = []
        for script_key, path in discover_script_dirs(root):
            chapters, players = _script_counts(path)
            has_cover = _script_cover(path) is not None
            items.append(
                ScriptSummaryResponse(
                    script_root=script_key,
                    name=_script_name(path, script_key),
                    chapter_count=chapters,
                    player_count=players,
                    cover_url=(
                        f"/api/v1/scripts/{quote(script_key, safe='/')}/cover?variant=preview"
                        if has_cover
                        else None
                    ),
                )
            )
        return items

    return await run_in_threadpool(scan)


@router.get("/scripts/{script_root:path}/cover")
async def get_script_cover(
    script_root: str,
    request: Request,
    variant: ImageVariant = Query(default="full"),
) -> Response:
    """返回剧本封面图；没有封面时 404，前端会退化成占位封面。"""
    root = request.app.state.project_root

    def resolve() -> str:
        script_dir = _resolve_script_dir(root, script_root)
        if not _is_script_dir(script_dir):
            raise ApiError(404, "script_not_found", f"剧本 '{script_root}' 不存在")
        cover = _script_cover(script_dir)
        if cover is None:
            raise ApiError(
                404,
                "cover_not_found",
                f"剧本 '{script_root}' 没有封面图",
            )
        return cover

    path = await run_in_threadpool(resolve)
    media_type = _MEDIA_TYPES.get(os.path.splitext(path)[1].lower())
    if media_type is None:
        raise ApiError(415, "unsupported_image_type", "封面图格式不支持")
    return await run_in_threadpool(image_response, path, variant, media_type)


@router.get("/config/status", response_model=ConfigStatusResponse)
async def get_config_status(request: Request) -> ConfigStatusResponse:
    """只暴露配置是否可用与模型名，绝不返回 API Key。"""
    config = request.app.state.config or {}
    client = request.app.state.client
    model = str(config.get("model") or "")
    upstream = get_provider_health(config, client)
    return ConfigStatusResponse(
        configured=bool(client is not None and model),
        model=model,
        base_url=str(config.get("base_url") or ""),
        **upstream,
    )


def _config_detail(config: Dict[str, Any], client: Any) -> ConfigDetailResponse:
    from ..config import DEFAULT_CONFIG

    merged = {**DEFAULT_CONFIG, **(config or {})}
    model = str(merged.get("model") or "")
    return ConfigDetailResponse(
        configured=bool(client is not None and model),
        api_key_set=bool(str(merged.get("api_key") or "").strip()),
        model=model,
        base_url=str(merged.get("base_url") or ""),
        beta_base_url=str(merged.get("beta_base_url") or ""),
        api_dialect=str(merged.get("api_dialect") or "auto"),
        thinking=str(merged.get("thinking") or "enabled"),
        reasoning_effort=str(merged.get("reasoning_effort") or "high"),
        temperature=float(merged.get("temperature", 0.7)),
        max_tokens=int(merged.get("max_tokens", 2048)),
        top_p=float(merged.get("top_p", 1.0)),
        system_prompt=str(merged.get("system_prompt") or ""),
        player_model=str(merged.get("player_model") or ""),
        player_base_url=str(merged.get("player_base_url") or ""),
        player_api_key_set=bool(str(merged.get("player_api_key") or "").strip()),
        player_api_dialect=str(merged.get("player_api_dialect") or ""),
        player_thinking=str(merged.get("player_thinking") or ""),
        player_reasoning_effort=str(merged.get("player_reasoning_effort") or "low"),
        utility_model=str(merged.get("utility_model") or ""),
        utility_base_url=str(merged.get("utility_base_url") or ""),
        utility_api_key_set=bool(str(merged.get("utility_api_key") or "").strip()),
        utility_api_dialect=str(merged.get("utility_api_dialect") or ""),
    )


@router.get("/config", response_model=ConfigDetailResponse)
async def get_config(request: Request) -> ConfigDetailResponse:
    """配置编辑表单的初值。API Key 只回 ``api_key_set`` 布尔值。"""
    _require_admin(request)
    return _config_detail(request.app.state.config, request.app.state.client)


@router.post("/config", response_model=ConfigSaveResponse)
async def save_config(
    payload: ConfigSaveRequest,
    request: Request,
) -> ConfigSaveResponse:
    """写入项目根目录的 ``config.ini`` 并热更新运行时客户端。"""
    _require_admin(request)
    from ..config import (
        DEFAULT_CONFIG,
        VALID_API_DIALECTS,
        ConfigManager,
        validate_base_url,
    )
    from ..llm import build_llm_client, clear_provider_capability_cache

    root = request.app.state.project_root
    current = {**DEFAULT_CONFIG, **(request.app.state.config or {})}

    patch = payload.model_dump(exclude_unset=True, exclude_none=True)
    # 各类 api_key 提交空串 = 保持原 Key，避免前端表单占位把 Key 清掉
    for secret_key in ("api_key", "player_api_key", "utility_api_key"):
        if secret_key in patch and not str(patch[secret_key]).strip():
            patch.pop(secret_key)

    current.update(patch)
    for key in (
        "base_url",
        "beta_base_url",
        "model",
        "api_dialect",
        "thinking",
        "reasoning_effort",
        "player_model",
        "player_base_url",
        "player_api_dialect",
        "player_thinking",
        "player_reasoning_effort",
        "utility_model",
        "utility_base_url",
        "utility_api_dialect",
    ):
        if key in current and current[key] is not None:
            current[key] = str(current[key]).strip()

    main_dialect = str(current.get("api_dialect") or "auto").lower()
    if main_dialect not in VALID_API_DIALECTS:
        raise ApiError(
            status_code=400,
            code="invalid_api_dialect",
            message=f"不支持的供应商方言：{main_dialect}",
        )
    current["api_dialect"] = main_dialect

    for tier_dialect_key in ("player_api_dialect", "utility_api_dialect"):
        val = str(current.get(tier_dialect_key) or "").lower()
        if val and val not in VALID_API_DIALECTS:
            raise ApiError(
                status_code=400,
                code="invalid_api_dialect",
                message=f"不支持的供应商方言：{val}",
            )
        current[tier_dialect_key] = val

    for url_key in (
        "base_url",
        "beta_base_url",
        "player_base_url",
        "utility_base_url",
    ):
        if current.get(url_key):
            try:
                current[url_key] = validate_base_url(current[url_key])
            except ValueError as exc:
                raise ApiError(
                    status_code=400,
                    code="invalid_base_url",
                    message=str(exc),
                ) from exc

    manager = ConfigManager(root)
    manager.save(current, "config.ini")
    clear_provider_capability_cache()
    clear_provider_health()

    client = build_llm_client(current)
    request.app.state.config = current
    request.app.state.client = client
    await run_in_threadpool(
        request.app.state.session_registry.update_runtime,
        client,
        current,
    )
    await run_in_threadpool(
        request.app.state.room_manager.update_runtime,
        client,
        current,
    )

    return ConfigSaveResponse(
        saved=True,
        configured=client is not None,
        api_key_set=bool(str(current.get("api_key") or "").strip()),
        model=str(current.get("model") or ""),
        base_url=str(current.get("base_url") or ""),
        config_path=manager.resolve("config.ini"),
    )


@router.post("/config/models", response_model=ModelListResponse)
async def list_models(
    payload: ConfigSaveRequest,
    request: Request,
) -> ModelListResponse:
    """用给定（或已保存）的 Key 拉取可用模型列表，供前端下拉选择。"""
    _require_admin(request)
    from ..config import ConfigManager, same_endpoint_origin, validate_base_url

    current = request.app.state.config or {}
    saved_base_url = str(current.get("base_url") or "").strip()
    saved_api_key = str(current.get("api_key") or "").strip()
    requested_base_url = str(payload.base_url or "").strip()
    requested_api_key = str(payload.api_key or "").strip()

    base_url = requested_base_url or saved_base_url
    if not base_url:
        raise ApiError(400, "base_url_missing", "请先填写 Base URL")
    try:
        base_url = validate_base_url(base_url)
    except ValueError as exc:
        raise ApiError(400, "invalid_base_url", str(exc)) from exc

    if requested_api_key:
        api_key = requested_api_key
    elif saved_api_key and (
        not requested_base_url
        or not saved_base_url
        or same_endpoint_origin(base_url, saved_base_url)
    ):
        api_key = saved_api_key
    elif saved_api_key:
        raise ApiError(
            400,
            "api_key_required_for_new_endpoint",
            "更换 Base URL 时必须重新填写 API Key，不能复用已保存密钥",
        )
    else:
        raise ApiError(400, "api_key_missing", "请先填写 API Key")

    models, error = await run_in_threadpool(
        ConfigManager.fetch_models,
        api_key,
        base_url,
        8.0,
    )
    if error and (
        not requested_api_key
        or requested_api_key == saved_api_key
    ) and (
        not requested_base_url
        or same_endpoint_origin(base_url, saved_base_url)
    ):
        err_text = str(error)
        if "HTTP 401" in err_text or "HTTP 403" in err_text:
            record_provider_error(RuntimeError(f"invalid_api_key: {err_text}"), current)
        elif "HTTP 402" in err_text or "insufficient" in err_text.lower() or "quota" in err_text.lower():
            record_provider_error(RuntimeError(f"insufficient_quota: {err_text}"), current)
    return ModelListResponse(models=list(models), error=str(error or ""))


@router.post("/config/test", response_model=ConfigTestResponse)
async def test_config(
    request: Request,
    payload: Optional[ConfigSaveRequest] = None,
) -> ConfigTestResponse:
    """用极小 1-token 请求主动验证 API Key、余额/额度与模型是否真实可用。"""
    _require_admin(request)
    from ..config import DEFAULT_CONFIG, same_endpoint_origin, validate_base_url

    current = {**DEFAULT_CONFIG, **(request.app.state.config or {})}
    saved_base_url = str(current.get("base_url") or "").strip()
    saved_api_key = str(current.get("api_key") or "").strip()

    requested_base_url = str((payload.base_url if payload else None) or "").strip()
    requested_api_key = str((payload.api_key if payload else None) or "").strip()
    requested_model = str((payload.model if payload else None) or "").strip()
    requested_dialect = str((payload.api_dialect if payload else None) or "").strip()

    base_url = requested_base_url or saved_base_url
    if not base_url:
        raise ApiError(400, "base_url_missing", "请先填写 Base URL")
    try:
        base_url = validate_base_url(base_url)
    except ValueError as exc:
        raise ApiError(400, "invalid_base_url", str(exc)) from exc

    if requested_api_key:
        api_key = requested_api_key
    elif saved_api_key and (
        not requested_base_url
        or not saved_base_url
        or same_endpoint_origin(base_url, saved_base_url)
    ):
        api_key = saved_api_key
    elif saved_api_key:
        raise ApiError(
            400,
            "api_key_required_for_new_endpoint",
            "更换 Base URL 时必须重新填写 API Key，不能复用已保存密钥",
        )
    else:
        raise ApiError(400, "api_key_missing", "请先填写 API Key")

    model = requested_model or str(current.get("model") or "").strip()
    if not model:
        raise ApiError(400, "model_missing", "请先填写模型名称")

    test_cfg = dict(current)
    test_cfg["base_url"] = base_url
    test_cfg["api_key"] = api_key
    test_cfg["model"] = model
    if requested_dialect:
        test_cfg["api_dialect"] = requested_dialect

    result = await run_in_threadpool(probe_llm_connection, test_cfg, timeout=10.0)
    return ConfigTestResponse(**result)


# ==================== 回合：真人 ↔ 主持人 / AI 玩家 ====================


@router.get(
    "/sessions/{session_id}/context/compaction",
    response_model=ContextCompactionStatusResponse,
)
async def get_context_compaction(
    session_id: str,
    request: Request,
) -> ContextCompactionStatusResponse:
    record = _record(request, session_id)

    def status() -> ContextCompactionStatusResponse:
        payload = record.service.context_compaction_status()
        return ContextCompactionStatusResponse(
            session_id=session_id,
            **payload,
        )

    return await _run_reads(status)


@router.put(
    "/sessions/{session_id}/context/compaction",
    response_model=ContextCompactionStatusResponse,
)
async def update_context_compaction(
    session_id: str,
    payload: ContextCompactionSettingsUpdateRequest,
    request: Request,
) -> ContextCompactionStatusResponse:
    record = _record(request, session_id)

    def update() -> ContextCompactionStatusResponse:
        record.service.set_context_compaction_token_limit(
            payload.auto_compress_token_limit
        )
        record.persist()
        return ContextCompactionStatusResponse(
            session_id=session_id,
            **record.service.context_compaction_status(),
        )

    return await _run_locked(record, update)


@router.post(
    "/sessions/{session_id}/context/compaction/compress",
    response_model=ContextCompactionBatchResponse,
)
async def compress_context_scope(
    session_id: str,
    payload: ContextCompactionScopeRequest,
    request: Request,
) -> ContextCompactionBatchResponse:
    record = _record(request, session_id)

    def compress() -> ContextCompactionBatchResponse:
        with usage_game_scope("session", session_id):
            result = record.service.compress_context_scope(payload.scope)
        record.persist()
        return ContextCompactionBatchResponse(
            session_id=session_id,
            **result,
        )

    return await _run_locked(record, compress)


@router.post(
    "/sessions/{session_id}/context/compaction/undo",
    response_model=ContextCompactionBatchResponse,
)
async def undo_context_compaction_scope(
    session_id: str,
    payload: ContextCompactionScopeRequest,
    request: Request,
) -> ContextCompactionBatchResponse:
    record = _record(request, session_id)

    def undo() -> ContextCompactionBatchResponse:
        result = record.service.restore_context_scope(payload.scope)
        record.persist()
        return ContextCompactionBatchResponse(
            session_id=session_id,
            **result,
        )

    return await _run_locked(record, undo)


@router.post(
    "/sessions/{session_id}/context/compaction/restore",
    response_model=ContextCompactionRestoreResponse,
)
async def restore_context_compaction(
    session_id: str,
    payload: ContextCompactionRestoreRequest,
    request: Request,
) -> ContextCompactionRestoreResponse:
    record = _record(request, session_id)

    def restore() -> ContextCompactionRestoreResponse:
        result = record.service.restore_context_compaction(payload.actor)
        record.persist()
        return ContextCompactionRestoreResponse(
            session_id=session_id,
            **result,
        )

    return await _run_locked(record, restore)


@router.post(
    "/sessions/{session_id}/context/digests",
    response_model=ChapterDigestResponse,
)
async def generate_chapter_digest(
    session_id: str,
    payload: ChapterDigestRequest,
    request: Request,
) -> ChapterDigestResponse:
    record = _record(request, session_id)

    def generate() -> ChapterDigestResponse:
        with usage_game_scope("session", session_id):
            result = record.service.generate_chapter_digest(
                payload.actor, payload.act
            )
        record.persist()
        return ChapterDigestResponse(session_id=session_id, **result)

    return await _run_locked(record, generate)


@router.post(
    "/sessions/{session_id}/advance",
    response_model=ManualAdvanceResponse,
)
async def manual_advance_session(
    session_id: str,
    request: Request,
    payload: Optional[ManualAdvanceRequest] = None,
) -> ManualAdvanceResponse:
    """人工应急放行阀：仅在模型固执不推进导致卡关时，由真人确认手动推进一章。"""
    record = _record(request, session_id)

    def advance() -> ManualAdvanceResponse:
        _require_started(record)
        try:
            result = record.service.manual_advance(
                payload.reason if payload is not None else ""
            )
        except ValueError as exc:
            raise ApiError(409, "already_at_max_act", str(exc)) from exc
        record.persist()
        return ManualAdvanceResponse(session_id=session_id, **result)

    return await _run_locked(record, advance)

_SSE_HEADERS = {
    "Cache-Control": "no-cache, no-transform",
    "Connection": "keep-alive",
    "X-Accel-Buffering": "no",
}


def _ignore_event(_event: Dict[str, Any]) -> None:
    return None


def _message_payload(message: Any) -> Dict[str, Any]:
    payload: Dict[str, Any] = {
        "id": str(getattr(message, "message_id", "") or ""),
        "role": message.role,
        "content": message.content,
        "timestamp": message.timestamp,
        "act": int(getattr(message, "act", -1)),
    }
    visibility = str(getattr(message, "visibility", "public") or "public")
    if visibility != "public":
        payload["visibility"] = visibility
    return payload


def _emit_latest_message(
    record: SessionRecord,
    emit: Callable[[Dict[str, Any]], None],
    fallback_role: str,
    fallback_content: str,
) -> None:
    messages = record.service.state.discuss_messages_snapshot()
    if messages:
        emit({"type": "message", **_message_payload(messages[-1])})
    else:
        emit(
            {
                "type": "message",
                "id": "",
                "role": fallback_role,
                "content": fallback_content,
                "timestamp": time.time(),
                "act": int(record.service.state.current_act),
            }
        )


def _require_started(record: SessionRecord):
    service = record.service
    if service.script is None:
        raise ApiError(409, "script_not_loaded", "会话尚未加载剧本")
    if service.state.human_player_id is None or int(service.state.current_act) < 0:
        raise ApiError(409, "session_not_started", "请先在「开局 / 选择角色」里选择角色")
    return service


def _require_agents(record: SessionRecord):
    service = _require_started(record)
    if service.host_agent is None:
        raise ApiError(
            409,
            "agent_not_ready",
            "主持人与 AI 玩家尚未就绪：请确认「设置」里的 API Key / 模型可用，然后重新开局。",
        )
    return service


def _reject_slash_statement(value: str) -> None:
    """以 ``/`` 开头的发言是指令，不允许当普通消息提交给模型。"""
    if not is_slash_statement(value):
        return
    raise ApiError(
        400,
        INVALID_COMMAND_CODE,
        invalid_command_message(value),
        {"supported_commands": [f"/{name}" for name in SUPPORTED_SLASH_COMMANDS]},
    )


def _host_turn_job(
    record: SessionRecord,
    payload: HostTurnRequest,
    emit: Callable[[Dict[str, Any]], None],
    cancel_event: Optional[threading.Event] = None,
) -> Dict[str, Any]:
    """主持人回合：可选写入真人发言 → 流式生成 → 写回讨论记录。"""
    _reject_slash_statement(payload.message)
    service = _require_agents(record)
    state = service.state
    human_pid = state.human_player_id
    message = (payload.message or "").strip()
    before_act = int(state.current_act)

    if message and not payload.opening:
        role = f"player{human_pid}"
        service.append_discuss(role, message)
        _emit_latest_message(record, emit, role, message)

    emit({"type": "begin", "actor": "host"})
    collected: List[str] = []

    def on_token(token: str) -> None:
        collected.append(token)
        emit({"type": "token", "text": token})

    with usage_game_scope("session", record.session_id):
        result = service.run_host_turn(
            user_message=message,
            is_opening=bool(payload.opening),
            on_token=on_token,
            cancel_event=cancel_event,
            request_hint=bool(payload.request_hint),
            on_status=emit,
            on_ai_event=emit,
        )
    if cancel_event is not None and cancel_event.is_set():
        record.persist()
        return {
            "type": "cancelled",
            "actor": "host",
            "current_act": int(state.current_act),
            "hint_level": int(state.hint_level),
        }
    reply = str(result.get("reply") or "".join(collected)).strip()
    if not reply:
        raise ApiError(502, "empty_completion", "主持人没有返回内容，请重试一次。")

    service.append_discuss("host", reply)
    _emit_latest_message(record, emit, "host", reply)
    after_act = int(state.current_act)
    record.persist()
    return {
        "type": "done",
        "actor": "host",
        "reply": reply,
        "current_act": after_act,
        "advanced": after_act > before_act,
        "hint_level": int(state.hint_level),
    }


def _discuss_turn_job(
    record: SessionRecord,
    payload: DiscussTurnRequest,
    emit: Callable[[Dict[str, Any]], None],
    cancel_event: Optional[threading.Event] = None,
) -> Dict[str, Any]:
    """讨论区回合：写入真人发言，并按指定/智能调度/全体模式让 AI 玩家依次回应。"""
    _reject_slash_statement(payload.content)
    service = _require_agents(record)
    state = service.state
    human_pid = state.human_player_id
    content = (payload.content or "").strip()
    before_act = int(state.current_act)

    if (
        not content
        and payload.player_id is None
        and payload.ai_replies <= 0
        and payload.mode is None
    ):
        raise ApiError(400, "empty_discuss_message", "请先输入要发送的内容。")

    if content:
        role = f"player{human_pid}"
        service.append_discuss(role, content)
        _emit_latest_message(record, emit, role, content)

    ai_player_ids = list(state.ai_player_ids)
    director_source: Optional[str] = None
    director_reason: Optional[str] = None
    if payload.player_id is not None:
        wanted = [int(payload.player_id)]
    elif payload.mode == "auto":
        with usage_game_scope("session", record.session_id):
            plan = service.plan_auto_speakers(
                latest_message=content,
                max_speakers=payload.max_speakers,
            )
        wanted = list(plan.speakers)
        director_source = plan.source
        director_reason = plan.reason
        emit(
            {
                "type": "director",
                "players": wanted,
                "source": director_source,
                "reason": director_reason,
            }
        )
    elif payload.mode == "all":
        wanted = ai_player_ids[:8]
    else:
        wanted = ai_player_ids[: int(payload.ai_replies)]

    consecutive_transport_errors = 0
    for idx, pid in enumerate(wanted):
        if cancel_event is not None and cancel_event.is_set():
            break
        agent = service.ai_player_agents.get(pid)
        if agent is None:
            raise ApiError(
                400,
                "invalid_ai_player",
                f"AI 玩家 {pid} 不在当前对局中",
                {"ai_player_ids": ai_player_ids},
            )
        name = state.player_names.get(pid) or f"玩家{pid}"
        emit({"type": "begin", "player_id": pid, "name": name})

        def on_token(token: str, _pid: int = pid) -> None:
            emit({"type": "token", "player_id": _pid, "text": token})

        failed_notice: Optional[str] = None
        transport_error = False
        try:
            with usage_game_scope("session", record.session_id):
                reply = str(
                    service.run_ai_turn(
                        pid=pid,
                        name=name,
                        on_token=on_token,
                        cancel_event=cancel_event,
                        on_status=emit,
                    )
                    or ""
                ).strip()
        except Exception as exc:  # noqa: BLE001 - 单个 AI 失败不应打断整轮；鉴权/额度失效立即终止，连续超时熔断
            reply = ""
            err_code, _status = classify_error(exc)
            record_provider_error(exc, getattr(service, "config", None))
            if err_code in ("authentication_error", "insufficient_quota"):
                record.persist()
                raise ApiError(502, err_code, public_error_message(exc)) from exc
            if err_code in ("timeout", "connection_error"):
                transport_error = True
            failed_notice = f"{name} 发言失败：{public_error_message(exc)}"
        if cancel_event is not None and cancel_event.is_set():
            break
        if not reply:
            yield_reason = getattr(agent, "last_yield_reason", None)
            if yield_reason:
                consecutive_transport_errors = 0
                notice = f"「{name}」暂不补充发言（{yield_reason}）。"
            else:
                notice = failed_notice or f"{name} 发言失败：模型没有返回内容，请重试。"
            # 跳过/失败提示写入 system 角色，只用于前端展示，避免污染各 Actor 上下文
            service.append_system_notice(notice)
            _emit_latest_message(record, emit, "system", notice)
            if transport_error:
                consecutive_transport_errors += 1
                remaining = len(wanted) - idx - 1
                if consecutive_transport_errors >= 2 and remaining > 0:
                    breaker_notice = (
                        f"上游模型连续超时/连接异常，已自动中止本轮剩余 {remaining} 位 AI 玩家发言以避免长时间阻塞，请稍后重试。"
                    )
                    service.append_system_notice(breaker_notice)
                    _emit_latest_message(record, emit, "system", breaker_notice)
                    break
            elif failed_notice is not None:
                consecutive_transport_errors = 0
            continue
        consecutive_transport_errors = 0
        service.append_discuss(f"player{pid}", reply)
        _emit_latest_message(record, emit, f"player{pid}", reply)

    after_act = int(state.current_act)
    record.persist()
    done_payload: Dict[str, Any] = {
        "type": "done",
        "actor": "discuss",
        "reply": "",
        "current_act": after_act,
        "advanced": after_act > before_act,
        "players": wanted,
    }
    if director_source:
        done_payload["director_source"] = director_source
        done_payload["director_reason"] = director_reason or ""
    return done_payload


def _stream_response(
    job: Callable[[Callable[[Dict[str, Any]], None], threading.Event], Any],
    *,
    config: Optional[Dict[str, Any]] = None,
    state_provider: Optional[Callable[[], Dict[str, Any]]] = None,
) -> StreamingResponse:
    """把阻塞的 LLM 任务放进线程，用 SSE 逐块推给浏览器，断连时通知后端中止流。"""
    loop = asyncio.get_running_loop()
    queue: "asyncio.Queue[Any]" = asyncio.Queue()
    cancel_event = threading.Event()
    sentinel = object()

    def emit(event: Dict[str, Any]) -> None:
        try:
            loop.call_soon_threadsafe(queue.put_nowait, event)
        except RuntimeError:  # 事件循环已关闭（客户端早就断开）
            pass

    def _error_event(code: str, message: str) -> Dict[str, Any]:
        payload: Dict[str, Any] = {
            "type": "error",
            "code": code,
            "message": message,
        }
        if state_provider is not None:
            with contextlib.suppress(Exception):
                extra = state_provider()
                if isinstance(extra, dict):
                    payload.update(extra)
        return payload

    def runner() -> None:
        try:
            outcome = job(emit, cancel_event)
            if isinstance(outcome, dict) and outcome.get("type"):
                emit(outcome)
        except ApiError as exc:
            emit(_error_event(exc.code, exc.message))
        except ContextCompactionError as exc:
            emit(_error_event(exc.code, exc.message))
        except Exception as exc:  # noqa: BLE001
            err_code, _status = classify_error(exc)
            record_provider_error(exc, config)
            emit(
                _error_event(
                    err_code or "internal_error",
                    public_error_message(exc),
                )
            )
        finally:
            try:
                loop.call_soon_threadsafe(queue.put_nowait, sentinel)
            except RuntimeError:
                pass

    def silence(task: "asyncio.Task[Any]") -> None:
        with contextlib.suppress(BaseException):
            task.exception()

    async def event_stream():
        worker = asyncio.create_task(asyncio.to_thread(runner))
        try:
            while True:
                try:
                    item = await asyncio.wait_for(queue.get(), timeout=15.0)
                except asyncio.TimeoutError:
                    yield ": ping\n\n"
                    continue
                if item is sentinel:
                    break
                yield f"data: {json.dumps(item, ensure_ascii=False)}\n\n"
        finally:
            cancel_event.set()
            if not worker.done():
                worker.cancel()
            worker.add_done_callback(silence)

    return StreamingResponse(
        event_stream(),
        media_type="text/event-stream",
        headers=_SSE_HEADERS,
    )


@router.post("/sessions/{session_id}/turns/host")
async def run_host_turn(
    session_id: str,
    payload: HostTurnRequest,
    request: Request,
) -> Dict[str, Any]:
    """同步版主持人回合；流式请用 ``/turns/host/stream``。"""
    record = _record(request, session_id)
    return await _run_locked(record, _host_turn_job, record, payload, _ignore_event)


@router.post("/sessions/{session_id}/turns/host/stream")
async def stream_host_turn(
    session_id: str,
    payload: HostTurnRequest,
    request: Request,
) -> StreamingResponse:
    record = _record(request, session_id)

    def job(
        emit: Callable[[Dict[str, Any]], None],
        cancel_event: threading.Event,
    ) -> Dict[str, Any]:
        with record.lock:
            before_act = int(record.service.state.current_act)
            try:
                return _host_turn_job(record, payload, emit, cancel_event=cancel_event)
            except Exception:
                # 若工具阶段已推进章节但后续流失败，立即持久化避免内存与 SQLite 漂移
                if int(record.service.state.current_act) != before_act:
                    with contextlib.suppress(Exception):
                        record.persist()
                raise

    return _stream_response(
        job,
        config=getattr(record.service, "config", None),
        state_provider=lambda: {
            "current_act": int(record.service.state.current_act),
            "hint_level": int(record.service.state.hint_level),
        },
    )


@router.post("/sessions/{session_id}/turns/discuss")
async def run_discuss_turn(
    session_id: str,
    payload: DiscussTurnRequest,
    request: Request,
) -> Dict[str, Any]:
    """同步版讨论回合；流式请用 ``/turns/discuss/stream``。"""
    record = _record(request, session_id)
    return await _run_locked(
        record, _discuss_turn_job, record, payload, _ignore_event
    )


@router.post("/sessions/{session_id}/turns/discuss/stream")
async def stream_discuss_turn(
    session_id: str,
    payload: DiscussTurnRequest,
    request: Request,
) -> StreamingResponse:
    record = _record(request, session_id)

    def job(
        emit: Callable[[Dict[str, Any]], None],
        cancel_event: threading.Event,
    ) -> Dict[str, Any]:
        with record.lock:
            return _discuss_turn_job(record, payload, emit, cancel_event=cancel_event)

    return _stream_response(
        job,
        config=getattr(record.service, "config", None),
        state_provider=lambda: {
            "current_act": int(record.service.state.current_act),
            "hint_level": int(record.service.state.hint_level),
        },
    )


# ==================== 对局存档 ====================


def _save_summary(
    record: SessionRecord,
    save_id: str,
    name: str,
    saved_at: float,
) -> SaveSummaryResponse:
    script_root = ""
    current_act = -1
    try:
        snapshot = record.service.load_snapshot(save_id)
    except Exception:  # noqa: BLE001 - 列表里跳过损坏存档
        snapshot = None
    if isinstance(snapshot, dict):
        script_root = str(snapshot.get("script_root") or "")
        current_act = int(snapshot.get("current_act", -1) or -1)
    return SaveSummaryResponse(
        save_id=save_id,
        name=name,
        saved_at=float(saved_at or 0.0),
        script_root=script_root,
        current_act=current_act,
    )


def _save_list(record: SessionRecord, session_id: str) -> SaveListResponse:
    saves = [
        _save_summary(record, save_id, name, saved_at)
        for save_id, name, saved_at in record.service.list_saves()
    ]
    return SaveListResponse(session_id=session_id, saves=saves)


@router.get("/sessions/{session_id}/saves", response_model=SaveListResponse)
async def list_saves(session_id: str, request: Request) -> SaveListResponse:
    record = _record(request, session_id)
    return await _run_reads(_save_list, record, session_id)


@router.post(
    "/sessions/{session_id}/saves",
    response_model=SaveListResponse,
    status_code=status.HTTP_201_CREATED,
)
async def create_save(
    session_id: str,
    payload: SaveCreateRequest,
    request: Request,
) -> SaveListResponse:
    record = _record(request, session_id)

    def write() -> SaveListResponse:
        service = record.service
        if service.state.human_player_id is None or int(service.state.current_act) < 0:
            raise ApiError(409, "session_not_started", "对局尚未开始，暂时无法存档")
        service.save_snapshot(
            script_root=service.script_root,
            name=(payload.name or "").strip() or None,
        )
        return _save_list(record, session_id)

    return await _run_locked(record, write)


@router.post(
    "/sessions/{session_id}/saves/{save_id}/load",
    response_model=SaveLoadResponse,
)
async def load_save(
    session_id: str,
    save_id: str,
    request: Request,
) -> SaveLoadResponse:
    record = _record(request, session_id)

    def load() -> SaveLoadResponse:
        service = record.service
        if service.script is None:
            raise ApiError(409, "script_not_loaded", "会话尚未加载剧本")
        try:
            snapshot = service.load_snapshot(save_id)
        except KeyError as exc:
            raise ApiError(
                404,
                "save_not_found",
                f"存档 '{save_id}' 不存在",
            ) from exc
        service.restore_game(
            snapshot=snapshot,
            script=service.script,
            client=request.app.state.client,
            config=request.app.state.config,
        )
        record.persist()
        state = service.session_state()
        return SaveLoadResponse(
            session_id=session_id,
            save_id=save_id,
            name=str(snapshot.get("name") or ""),
            current_act=int(state["current_act"]),
            human_player_id=state["human_player_id"],
            ai_player_ids=list(state["ai_player_ids"]),
            player_names=dict(state["player_names"]),
            discuss_messages=state["discuss_messages"],
        )

    return await _run_locked(record, load)


@router.delete(
    "/sessions/{session_id}/saves/{save_id}",
    response_model=SaveDeleteResponse,
)
async def delete_save(
    session_id: str,
    save_id: str,
    request: Request,
) -> SaveDeleteResponse:
    record = _record(request, session_id)

    def remove() -> None:
        try:
            record.service.delete_save(save_id)
        except KeyError as exc:
            raise ApiError(
                404,
                "save_not_found",
                f"存档 '{save_id}' 不存在",
            ) from exc

    await _run_locked(record, remove)
    return SaveDeleteResponse(session_id=session_id, save_id=save_id, deleted=True)
