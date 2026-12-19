"""HTTP and SSE routes for multiplayer rooms."""
from __future__ import annotations

import asyncio
import json
import os
import queue
import threading
import time
from typing import Any, Callable, Dict, List, Optional, TypeVar

from fastapi import APIRouter, Body, Query, Request, status
from fastapi.responses import FileResponse, Response, StreamingResponse
from starlette.concurrency import run_in_threadpool

from ..api_log import classify_error, public_error_message
from ..application.game_service import ContextCompactionError
from ..application.room_service import RoomError, RoomManager
from .auth import AuthUser
from .errors import ApiError
from .image_variants import ImageVariant, image_response, quote_image_name
from .schemas import (
    ChapterDigestRequest,
    ChapterDigestResponse,
    ContextCompactionBatchResponse,
    ContextCompactionRestoreRequest,
    ContextCompactionRestoreResponse,
    ContextCompactionScopeRequest,
    ContextCompactionSettingsUpdateRequest,
    ContextCompactionStatusResponse,
    ManualAdvanceRequest,
    ManualAdvanceResponse,
    NoteAiSummaryRequest,
    NoteAiSummaryResponse,
    NoteCreateRequest,
    NoteDeleteResponse,
    NoteResponse,
    NoteUpdateRequest,
    RelationBoardAiSummaryRequest,
    RelationBoardAiSummaryResponse,
    RelationBoardSuggestionAcceptRequest,
    RelationBoardSuggestionResponse,
    RelationBoardUpdateRequest,
    RoomAiTurnRequest,
    RoomClueChapterResponse,
    RoomClueImageResponse,
    RoomCloseResponse,
    RoomCreateRequest,
    RoomDeleteResponse,
    RoomHostTurnRequest,
    RoomInvitationResponse,
    RoomJoinRequest,
    RoomLeaveResponse,
    RoomMemberUpdateRequest,
    RoomMemberUpdateResponse,
    RoomMessageCreateResponse,
    RoomMessageRequest,
    RoomMessageResponse,
    RoomRelationBoardResponse,
    RoomRelationBoardSuggestionAcceptResponse,
    RoomSaveCreateResponse,
    RoomSaveCreateRequest,
    RoomSaveDeleteResponse,
    RoomSaveListResponse,
    RoomStartRequest,
    RoomStateResponse,
    RoomSummaryResponse,
    RoomTurnCancelResponse,
    RoomTurnResponse,
    SaveSummaryResponse,
)


router = APIRouter(prefix="/api/v1/rooms", tags=["rooms"])
_T = TypeVar("_T")

_SSE_HEADERS = {
    "Cache-Control": "no-cache, no-transform",
    "Connection": "keep-alive",
    "X-Accel-Buffering": "no",
}
_MEDIA_TYPES = {
    ".jpg": "image/jpeg",
    ".jpeg": "image/jpeg",
    ".png": "image/png",
    ".gif": "image/gif",
    ".webp": "image/webp",
}


def _manager(request: Request) -> RoomManager:
    return request.app.state.room_manager


def _auth_user(request: Request) -> Optional[AuthUser]:
    return getattr(request.state, "auth_user", None)


def _username(request: Request) -> str:
    user = _auth_user(request)
    if user is None:
        raise ApiError(
            status_code=401,
            code="authentication_required",
            message="请先登录",
        )
    return user.username


async def _run_room(func: Callable[..., _T], *args: Any, **kwargs: Any) -> _T:
    try:
        return await run_in_threadpool(func, *args, **kwargs)
    except ContextCompactionError as exc:
        raise ApiError(
            status_code=409,
            code=exc.code,
            message=exc.message,
        ) from exc
    except RoomError as exc:
        raise ApiError(
            status_code=exc.status_code,
            code=exc.code,
            message=exc.message,
            details=exc.details,
        ) from exc


def _summary_body(state: Dict[str, Any]) -> Dict[str, Any]:
    return {
        key: state[key]
        for key in (
            "room_id",
            "owner_id",
            "script_root",
            "status",
            "created_at",
            "updated_at",
            "member_count",
            "role_owners",
            "ai_player_ids",
            "primary_human_player_id",
            "max_act",
            "current_act",
            "started",
            "agent_ready",
            "player_names",
        )
    }


def _event_dict(event: Any) -> Dict[str, Any]:
    return {
        "seq": int(event.seq),
        "type": str(event.type),
        "data": event.data,
        "durable": bool(event.durable),
        "created_at": float(event.created_at),
    }


def _sse(
    event: Dict[str, Any],
    event_id: Optional[int] = None,
) -> str:
    prefix = f"id: {int(event_id)}\n" if event_id is not None else ""
    return f"{prefix}data: {json.dumps(event, ensure_ascii=False)}\n\n"


def _resume_cursor(request: Request, after_seq: Optional[int], fallback: int) -> int:
    if after_seq is not None:
        return after_seq
    header = str(request.headers.get("last-event-id") or "").strip()
    if header.isdigit():
        return int(header)
    return int(fallback)


@router.post(
    "",
    response_model=RoomStateResponse,
    status_code=status.HTTP_201_CREATED,
)
async def create_room(
    payload: RoomCreateRequest,
    request: Request,
) -> RoomStateResponse:
    username = _username(request)
    record = await _run_room(
        _manager(request).create_room,
        username,
        payload.script_root,
    )
    state = await _run_room(
        _manager(request).room_state,
        record.room_id,
        username,
    )
    return RoomStateResponse.model_validate(state)


@router.get("", response_model=List[RoomSummaryResponse])
async def list_rooms(request: Request) -> List[RoomSummaryResponse]:
    username = _username(request)
    summaries = await _run_room(
        _manager(request).list_room_summaries,
        username,
    )
    return [
        RoomSummaryResponse.model_validate(_summary_body(item))
        for item in summaries
    ]


@router.post("/join", response_model=RoomStateResponse)
async def join_room(
    payload: RoomJoinRequest,
    request: Request,
) -> RoomStateResponse:
    username = _username(request)
    record = await _run_room(
        _manager(request).join_room,
        username,
        payload.code,
    )
    state = await _run_room(
        _manager(request).room_state,
        record.room_id,
        username,
    )
    return RoomStateResponse.model_validate(state)


@router.get("/{room_id}", response_model=RoomStateResponse)
async def get_room(room_id: str, request: Request) -> RoomStateResponse:
    state = await _run_room(
        _manager(request).room_state,
        room_id,
        _username(request),
    )
    return RoomStateResponse.model_validate(state)


@router.post(
    "/{room_id}/invitations",
    response_model=RoomInvitationResponse,
    status_code=status.HTTP_201_CREATED,
)
async def create_invitation(
    room_id: str,
    request: Request,
) -> RoomInvitationResponse:
    invitation = await _run_room(
        _manager(request).create_invitation,
        room_id,
        _username(request),
    )
    return RoomInvitationResponse.model_validate(invitation)


@router.patch(
    "/{room_id}/members/me",
    response_model=RoomMemberUpdateResponse,
)
async def update_me(
    room_id: str,
    payload: RoomMemberUpdateRequest,
    request: Request,
) -> RoomMemberUpdateResponse:
    fields = payload.model_fields_set
    result = await _run_room(
        _manager(request).update_me,
        room_id,
        _username(request),
        role=payload.role,
        role_set="role" in fields,
        ready=payload.ready if "ready" in fields else None,
    )
    return RoomMemberUpdateResponse.model_validate(result)


@router.post("/{room_id}/leave", response_model=RoomLeaveResponse)
async def leave_room(
    room_id: str,
    request: Request,
) -> RoomLeaveResponse:
    result = await _run_room(
        _manager(request).leave_room,
        room_id,
        _username(request),
    )
    return RoomLeaveResponse.model_validate(result)


@router.post("/{room_id}/start", response_model=RoomStateResponse)
async def start_room(
    room_id: str,
    request: Request,
    payload: Optional[RoomStartRequest] = None,
) -> RoomStateResponse:
    state = await _run_room(
        _manager(request).start_room,
        room_id,
        _username(request),
        ai_personas=(payload.ai_personas if payload is not None else None),
    )
    return RoomStateResponse.model_validate(state)


@router.post("/{room_id}/close", response_model=RoomCloseResponse)
async def close_room(
    room_id: str,
    request: Request,
) -> RoomCloseResponse:
    result = await _run_room(
        _manager(request).close_room,
        room_id,
        _username(request),
    )
    return RoomCloseResponse.model_validate(result)


@router.delete("/{room_id}", response_model=RoomDeleteResponse)
async def delete_room(
    room_id: str,
    request: Request,
) -> RoomDeleteResponse:
    result = await _run_room(
        _manager(request).delete_room,
        room_id,
        _username(request),
    )
    return RoomDeleteResponse.model_validate(result)


@router.get(
    "/{room_id}/events",
    response_class=StreamingResponse,
    responses={
        200: {
            "description": "房间事件 SSE 流",
            "content": {
                "text/event-stream": {
                    "schema": {"type": "string"},
                }
            },
        }
    },
)
async def stream_events(
    room_id: str,
    request: Request,
    after_seq: Optional[int] = Query(default=None, ge=0),
) -> StreamingResponse:
    username = _username(request)
    manager = _manager(request)
    state = await _run_room(manager.room_state, room_id, username)
    cursor = _resume_cursor(request, after_seq, state["last_seq"])
    subscription = await _run_room(
        manager.subscribe_events,
        room_id,
        username,
        cursor,
    )

    async def event_stream():
        try:
            if subscription.resync_required:
                yield _sse(
                    {
                        "type": "sync.required",
                        "last_seq": subscription.last_seq,
                        "first_seq": subscription.first_seq,
                    }
                )
                return
            for event in subscription.replay:
                if subscription.revoked:
                    return
                yield _sse(_event_dict(event), event.seq)

            last_ping = time.monotonic()
            while True:
                if subscription.revoked and subscription.queue.empty():
                    break
                try:
                    event = subscription.queue.get_nowait()
                except queue.Empty:
                    if subscription.revoked:
                        break
                    if time.monotonic() - last_ping >= 15.0:
                        yield ": ping\n\n"
                        last_ping = time.monotonic()
                    await asyncio.sleep(0.25)
                    continue
                if subscription.resync_required:
                    yield _sse(
                        {
                            "type": "sync.required",
                            "last_seq": subscription.last_seq,
                        }
                    )
                    break
                yield _sse(_event_dict(event), event.seq)
                last_ping = time.monotonic()
        finally:
            manager.unsubscribe_events(room_id, subscription)

    return StreamingResponse(
        event_stream(),
        media_type="text/event-stream",
        headers=_SSE_HEADERS,
    )


@router.get(
    "/{room_id}/context/compaction",
    response_model=ContextCompactionStatusResponse,
)
async def get_context_compaction(
    room_id: str,
    request: Request,
) -> ContextCompactionStatusResponse:
    result = await _run_room(
        _manager(request).context_compaction_status,
        room_id,
        _username(request),
    )
    return ContextCompactionStatusResponse(room_id=room_id, **result)


@router.put(
    "/{room_id}/context/compaction",
    response_model=ContextCompactionStatusResponse,
)
async def update_context_compaction(
    room_id: str,
    payload: ContextCompactionSettingsUpdateRequest,
    request: Request,
) -> ContextCompactionStatusResponse:
    result = await _run_room(
        _manager(request).update_context_compaction_settings,
        room_id,
        _username(request),
        payload.auto_compress_token_limit,
    )
    return ContextCompactionStatusResponse(room_id=room_id, **result)


@router.post(
    "/{room_id}/context/compaction/compress",
    response_model=ContextCompactionBatchResponse,
)
async def compress_context_scope(
    room_id: str,
    payload: ContextCompactionScopeRequest,
    request: Request,
) -> ContextCompactionBatchResponse:
    result = await _run_room(
        _manager(request).compress_context_scope,
        room_id,
        _username(request),
        payload.scope,
    )
    return ContextCompactionBatchResponse(room_id=room_id, **result)


@router.post(
    "/{room_id}/context/compaction/undo",
    response_model=ContextCompactionBatchResponse,
)
async def undo_context_compaction_scope(
    room_id: str,
    payload: ContextCompactionScopeRequest,
    request: Request,
) -> ContextCompactionBatchResponse:
    result = await _run_room(
        _manager(request).restore_context_scope,
        room_id,
        _username(request),
        payload.scope,
    )
    return ContextCompactionBatchResponse(room_id=room_id, **result)


@router.post(
    "/{room_id}/context/compaction/restore",
    response_model=ContextCompactionRestoreResponse,
)
async def restore_context_compaction(
    room_id: str,
    payload: ContextCompactionRestoreRequest,
    request: Request,
) -> ContextCompactionRestoreResponse:
    result = await _run_room(
        _manager(request).restore_context_compaction,
        room_id,
        _username(request),
        payload.actor,
    )
    return ContextCompactionRestoreResponse(room_id=room_id, **result)


@router.post(
    "/{room_id}/context/digests",
    response_model=ChapterDigestResponse,
)
async def generate_chapter_digest(
    room_id: str,
    payload: ChapterDigestRequest,
    request: Request,
) -> ChapterDigestResponse:
    result = await _run_room(
        _manager(request).generate_chapter_digest,
        room_id,
        _username(request),
        payload.actor,
        payload.act,
    )
    return ChapterDigestResponse(room_id=room_id, **result)


@router.post(
    "/{room_id}/messages",
    response_model=RoomMessageCreateResponse,
    status_code=status.HTTP_201_CREATED,
)
async def create_message(
    room_id: str,
    payload: RoomMessageRequest,
    request: Request,
) -> RoomMessageCreateResponse:
    result = await _run_room(
        _manager(request).append_message,
        room_id,
        _username(request),
        payload.message,
        payload.client_message_id,
    )
    return RoomMessageCreateResponse.model_validate(result)


@router.post("/{room_id}/turns/host", response_model=RoomTurnResponse)
async def run_host_turn(
    room_id: str,
    payload: RoomHostTurnRequest,
    request: Request,
) -> RoomTurnResponse:
    result = await _run_room(
        _manager(request).host_turn,
        room_id,
        _username(request),
        message=payload.message,
        opening=payload.opening,
        request_hint=payload.request_hint,
        client_message_id=payload.client_message_id,
    )
    return RoomTurnResponse(
        turn_id=result["turn_id"],
        actor="host",
        reply=result["reply"],
        current_act=result["current_act"],
        advanced=result["advanced"],
        cancelled=bool(result.get("cancelled", False)),
        hint_level=int(result.get("hint_level", 0) or 0),
        human_message=result.get("human_message"),
        message=result.get("message"),
        last_seq=result["last_seq"],
    )


@router.post("/{room_id}/turns/ai", response_model=RoomTurnResponse)
async def run_ai_turn(
    room_id: str,
    payload: RoomAiTurnRequest,
    request: Request,
) -> RoomTurnResponse:
    result = await _run_room(
        _manager(request).ai_turn,
        room_id,
        _username(request),
        player_id=payload.player_id,
        ai_replies=payload.ai_replies,
        mode=payload.mode,
        max_speakers=payload.max_speakers,
        client_message_id=payload.client_message_id,
    )
    return RoomTurnResponse(
        turn_id=result["turn_id"],
        actor="ai",
        messages=result["messages"],
        players=result["players"],
        cancelled=bool(result.get("cancelled", False)),
        director_source=result.get("director_source"),
        director_reason=result.get("director_reason"),
        last_seq=result["last_seq"],
    )


@router.post(
    "/{room_id}/turns/cancel",
    response_model=RoomTurnCancelResponse,
)
async def cancel_room_turn(
    room_id: str,
    request: Request,
) -> RoomTurnCancelResponse:
    result = await _run_room(
        _manager(request).cancel_active_turn,
        room_id,
        _username(request),
    )
    return RoomTurnCancelResponse.model_validate(result)


@router.post(
    "/{room_id}/advance",
    response_model=ManualAdvanceResponse,
)
async def manual_advance_room(
    room_id: str,
    request: Request,
    payload: Optional[ManualAdvanceRequest] = None,
) -> ManualAdvanceResponse:
    """人工应急放行阀（仅房主）：模型卡关时强制推进一章。"""
    result = await _run_room(
        _manager(request).manual_advance,
        room_id,
        _username(request),
        payload.reason if payload is not None else "",
    )
    return ManualAdvanceResponse(room_id=room_id, **result)


async def _turn_stream(
    request: Request,
    room_id: str,
    operation: Callable[[Callable[[str], None], threading.Event], Dict[str, Any]],
    after_seq: Optional[int],
) -> StreamingResponse:
    username = _username(request)
    manager = _manager(request)
    state = await _run_room(manager.room_state, room_id, username)
    cursor = _resume_cursor(request, after_seq, state["last_seq"])
    subscription = await _run_room(
        manager.subscribe_events,
        room_id,
        username,
        cursor,
    )
    result_holder: Dict[str, Any] = {}
    cancel_event = threading.Event()

    def consume(_token: str) -> None:
        return None

    async def event_stream():
        if subscription.resync_required:
            manager.unsubscribe_events(room_id, subscription)
            yield _sse(
                {
                    "type": "sync.required",
                    "last_seq": subscription.last_seq,
                    "first_seq": subscription.first_seq,
                }
            )
            return

        worker = asyncio.create_task(
            asyncio.to_thread(operation, consume, cancel_event)
        )
        try:
            for event in subscription.replay:
                if subscription.revoked:
                    return
                yield _sse(_event_dict(event), event.seq)

            last_ping = time.monotonic()
            while True:
                if subscription.revoked and subscription.queue.empty():
                    break
                try:
                    event = subscription.queue.get_nowait()
                except queue.Empty:
                    if subscription.revoked:
                        break
                    if worker.done() and subscription.queue.empty():
                        break
                    if time.monotonic() - last_ping >= 15.0:
                        yield ": ping\n\n"
                        last_ping = time.monotonic()
                    await asyncio.sleep(0.05)
                    continue
                if subscription.resync_required:
                    yield _sse(
                        {
                            "type": "sync.required",
                            "last_seq": subscription.last_seq,
                        }
                    )
                    break
                yield _sse(_event_dict(event), event.seq)
                last_ping = time.monotonic()

            try:
                result_holder["result"] = await worker
            except RoomError as exc:
                yield _sse(
                    {
                        "type": "error",
                        "code": exc.code,
                        "message": exc.message,
                        "details": exc.details,
                    }
                )
                return
            except ContextCompactionError as exc:
                yield _sse(
                    {
                        "type": "error",
                        "code": exc.code,
                        "message": exc.message,
                    }
                )
                return
            except Exception as exc:  # noqa: BLE001
                err_code, _status = classify_error(exc)
                yield _sse(
                    {
                        "type": "error",
                        "code": err_code or "internal_error",
                        "message": public_error_message(exc),
                    }
                )
                return
            yield _sse(
                {
                    "type": "done",
                    **result_holder["result"],
                }
            )
        finally:
            cancel_event.set()
            manager.unsubscribe_events(room_id, subscription)

    return StreamingResponse(
        event_stream(),
        media_type="text/event-stream",
        headers=_SSE_HEADERS,
    )


@router.post(
    "/{room_id}/turns/host/stream",
    response_class=StreamingResponse,
    responses={
        200: {
            "description": "主持人回合 SSE 流",
            "content": {
                "text/event-stream": {
                    "schema": {"type": "string"},
                }
            },
        }
    },
)
async def stream_host_turn(
    room_id: str,
    payload: RoomHostTurnRequest,
    request: Request,
    after_seq: Optional[int] = Query(default=None, ge=0),
) -> StreamingResponse:
    manager = _manager(request)
    username = _username(request)

    def operation(
        on_token: Callable[[str], None],
        cancel_event: threading.Event,
    ) -> Dict[str, Any]:
        return manager.host_turn(
            room_id,
            username,
            message=payload.message,
            opening=payload.opening,
            request_hint=payload.request_hint,
            client_message_id=payload.client_message_id,
            on_token=on_token,
            cancel_event=cancel_event,
        )

    return await _turn_stream(request, room_id, operation, after_seq)


@router.post(
    "/{room_id}/turns/ai/stream",
    response_class=StreamingResponse,
    responses={
        200: {
            "description": "AI 回合 SSE 流",
            "content": {
                "text/event-stream": {
                    "schema": {"type": "string"},
                }
            },
        }
    },
)
async def stream_ai_turn(
    room_id: str,
    payload: RoomAiTurnRequest,
    request: Request,
    after_seq: Optional[int] = Query(default=None, ge=0),
) -> StreamingResponse:
    manager = _manager(request)
    username = _username(request)

    def operation(
        on_token: Callable[[str], None],
        cancel_event: threading.Event,
    ) -> Dict[str, Any]:
        return manager.ai_turn(
            room_id,
            username,
            player_id=payload.player_id,
            ai_replies=payload.ai_replies,
            mode=payload.mode,
            max_speakers=payload.max_speakers,
            client_message_id=payload.client_message_id,
            on_token=on_token,
            cancel_event=cancel_event,
        )

    return await _turn_stream(request, room_id, operation, after_seq)


# ==================== private relation boards and notes ====================


@router.get(
    "/{room_id}/relation-board",
    response_model=RoomRelationBoardResponse,
)
async def get_relation_board(
    room_id: str,
    request: Request,
) -> RoomRelationBoardResponse:
    board = await _run_room(
        _manager(request).get_relation_board,
        room_id,
        _username(request),
    )
    return RoomRelationBoardResponse.model_validate(board)


@router.post(
    "/{room_id}/relation-board/ai-summary",
    response_model=RelationBoardAiSummaryResponse,
)
async def ai_summarize_relation_board(
    room_id: str,
    payload: RelationBoardAiSummaryRequest,
    request: Request,
) -> RelationBoardAiSummaryResponse:
    """复用主持人热缓存为当前联机成员生成个人私有防剧透人物关系板草案。"""
    result = await _run_room(
        _manager(request).summarize_relation_board,
        room_id,
        _username(request),
        scope=payload.scope,
        acts=payload.acts,
        prompt=payload.prompt,
        incremental=payload.incremental,
    )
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
    "/{room_id}/relation-board/suggestions",
    response_model=List[RelationBoardSuggestionResponse],
)
async def list_relation_board_suggestions(
    room_id: str,
    request: Request,
) -> List[RelationBoardSuggestionResponse]:
    suggestions = await _run_room(
        _manager(request).list_relation_suggestions,
        room_id,
        _username(request),
    )
    return [
        RelationBoardSuggestionResponse.model_validate(item)
        for item in suggestions
    ]


@router.post(
    "/{room_id}/relation-board/suggestions/{suggestion_id}/accept",
    response_model=RoomRelationBoardSuggestionAcceptResponse,
)
async def accept_relation_board_suggestion(
    room_id: str,
    suggestion_id: str,
    request: Request,
    payload: Optional[RelationBoardSuggestionAcceptRequest] = Body(default=None),
) -> RoomRelationBoardSuggestionAcceptResponse:
    result = await _run_room(
        _manager(request).accept_relation_suggestion,
        room_id,
        _username(request),
        suggestion_id,
        payload.node_indices if payload else None,
        payload.edge_indices if payload else None,
    )
    return RoomRelationBoardSuggestionAcceptResponse(
        suggestion=RelationBoardSuggestionResponse.model_validate(
            result["suggestion"]
        ),
        board=RoomRelationBoardResponse.model_validate(result["board"]),
    )


@router.post(
    "/{room_id}/relation-board/suggestions/{suggestion_id}/dismiss",
    response_model=RelationBoardSuggestionResponse,
)
async def dismiss_relation_board_suggestion(
    room_id: str,
    suggestion_id: str,
    request: Request,
) -> RelationBoardSuggestionResponse:
    updated = await _run_room(
        _manager(request).dismiss_relation_suggestion,
        room_id,
        _username(request),
        suggestion_id,
    )
    return RelationBoardSuggestionResponse.model_validate(updated)


@router.put(
    "/{room_id}/relation-board",
    response_model=RoomRelationBoardResponse,
)
async def update_relation_board(
    room_id: str,
    payload: RelationBoardUpdateRequest,
    request: Request,
) -> RoomRelationBoardResponse:
    board = await _run_room(
        _manager(request).update_relation_board,
        room_id,
        _username(request),
        payload.expected_revision,
        [node.model_dump(mode="json") for node in payload.nodes],
        [edge.model_dump(mode="json") for edge in payload.edges],
    )
    return RoomRelationBoardResponse.model_validate(board)


@router.post(
    "/{room_id}/notes/ai-summary",
    response_model=NoteAiSummaryResponse,
)
async def ai_summarize_notes(
    room_id: str,
    payload: NoteAiSummaryRequest,
    request: Request,
) -> NoteAiSummaryResponse:
    """以当前联机成员认领角色的视角生成个人 AI 总结笔记。"""
    result = await _run_room(
        _manager(request).summarize_notes,
        room_id,
        _username(request),
        scope=payload.scope,
        acts=payload.acts,
        include_discussion=payload.include_discussion,
        prompt=payload.prompt,
        mode=payload.mode,
        target_note_id=payload.target_note_id,
    )
    return NoteAiSummaryResponse(
        note=NoteResponse.model_validate(result["note"]),
        mode=result["mode"],
        scope=result["scope"],
        acts=result["acts"],
        trimmed_messages=int(result.get("trimmed_messages") or 0),
        inspected_images=list(result.get("inspected_images") or []),
    )


@router.get("/{room_id}/notes", response_model=List[NoteResponse])
async def list_notes(
    room_id: str,
    request: Request,
    query: str = Query(default=""),
) -> List[NoteResponse]:
    notes = await _run_room(
        _manager(request).list_notes,
        room_id,
        _username(request),
        query,
    )
    return [NoteResponse.model_validate(note) for note in notes]


@router.post(
    "/{room_id}/notes",
    response_model=NoteResponse,
    status_code=status.HTTP_201_CREATED,
)
async def create_note(
    room_id: str,
    payload: NoteCreateRequest,
    request: Request,
) -> NoteResponse:
    note = await _run_room(
        _manager(request).create_note,
        room_id,
        _username(request),
        payload.title,
        payload.content,
    )
    return NoteResponse.model_validate(note)


@router.get("/{room_id}/notes/{note_id}", response_model=NoteResponse)
async def get_note(
    room_id: str,
    note_id: str,
    request: Request,
) -> NoteResponse:
    note = await _run_room(
        _manager(request).get_note,
        room_id,
        _username(request),
        note_id,
    )
    return NoteResponse.model_validate(note)


@router.patch("/{room_id}/notes/{note_id}", response_model=NoteResponse)
async def update_note(
    room_id: str,
    note_id: str,
    payload: NoteUpdateRequest,
    request: Request,
) -> NoteResponse:
    note = await _run_room(
        _manager(request).update_note,
        room_id,
        _username(request),
        note_id,
        payload.title,
        payload.content,
        payload.expected_revision,
    )
    return NoteResponse.model_validate(note)


@router.delete(
    "/{room_id}/notes/{note_id}",
    response_model=NoteDeleteResponse,
)
async def delete_note(
    room_id: str,
    note_id: str,
    request: Request,
) -> NoteDeleteResponse:
    result = await _run_room(
        _manager(request).delete_note,
        room_id,
        _username(request),
        note_id,
    )
    return NoteDeleteResponse.model_validate(result)


# ==================== room public whiteboard notes ====================


@router.get("/{room_id}/public-notes", response_model=List[NoteResponse])
async def list_public_notes(
    room_id: str,
    request: Request,
    query: str = Query(default=""),
) -> List[NoteResponse]:
    notes = await _run_room(
        _manager(request).list_public_notes,
        room_id,
        _username(request),
        query,
    )
    return [NoteResponse.model_validate(note) for note in notes]


@router.post(
    "/{room_id}/public-notes",
    response_model=NoteResponse,
    status_code=status.HTTP_201_CREATED,
)
async def create_public_note(
    room_id: str,
    payload: NoteCreateRequest,
    request: Request,
) -> NoteResponse:
    note = await _run_room(
        _manager(request).create_public_note,
        room_id,
        _username(request),
        payload.title,
        payload.content,
    )
    return NoteResponse.model_validate(note)


@router.get(
    "/{room_id}/public-notes/{note_id}",
    response_model=NoteResponse,
)
async def get_public_note(
    room_id: str,
    note_id: str,
    request: Request,
) -> NoteResponse:
    note = await _run_room(
        _manager(request).get_public_note,
        room_id,
        _username(request),
        note_id,
    )
    return NoteResponse.model_validate(note)


@router.patch(
    "/{room_id}/public-notes/{note_id}",
    response_model=NoteResponse,
)
async def update_public_note(
    room_id: str,
    note_id: str,
    payload: NoteUpdateRequest,
    request: Request,
) -> NoteResponse:
    note = await _run_room(
        _manager(request).update_public_note,
        room_id,
        _username(request),
        note_id,
        payload.title,
        payload.content,
        payload.expected_revision,
    )
    return NoteResponse.model_validate(note)


@router.delete(
    "/{room_id}/public-notes/{note_id}",
    response_model=NoteDeleteResponse,
)
async def delete_public_note(
    room_id: str,
    note_id: str,
    request: Request,
) -> NoteDeleteResponse:
    result = await _run_room(
        _manager(request).delete_public_note,
        room_id,
        _username(request),
        note_id,
    )
    return NoteDeleteResponse.model_validate(result)


# ==================== role-private clues ====================


@router.get(
    "/{room_id}/clues/{act}",
    response_model=RoomClueChapterResponse,
)
async def get_clue_chapter(
    room_id: str,
    act: int,
    request: Request,
) -> RoomClueChapterResponse:
    chapter = await _run_room(
        _manager(request).clue_chapter,
        room_id,
        _username(request),
        act,
    )
    images = [
        RoomClueImageResponse(
            name=name,
            url=(
                f"/api/v1/rooms/{room_id}/clues/{act}"
                f"/images/{quote_image_name(name)}"
            ),
        )
        for name, _path in chapter["image_entries"]
    ]
    return RoomClueChapterResponse(
        room_id=room_id,
        act=act,
        role=int(chapter["role"]),
        title=str(chapter["title"]),
        content=str(chapter["content"]),
        images=images,
    )


@router.get("/{room_id}/clues/{act}/images/{name:path}")
async def get_clue_image(
    room_id: str,
    act: int,
    name: str,
    request: Request,
    variant: ImageVariant = Query(default="full"),
) -> Response:
    path = await _run_room(
        _manager(request).clue_image_path,
        room_id,
        _username(request),
        act,
        name,
    )
    suffix = os.path.splitext(path)[1].lower()
    media_type = _MEDIA_TYPES.get(suffix)
    if media_type is None:
        raise ApiError(
            status_code=415,
            code="unsupported_image_type",
            message=f"不支持的图片格式：{suffix}",
        )
    return await run_in_threadpool(image_response, path, variant, media_type)


# ==================== shared room saves ====================


@router.get("/{room_id}/saves", response_model=RoomSaveListResponse)
async def list_saves(
    room_id: str,
    request: Request,
) -> RoomSaveListResponse:
    saves = await _run_room(
        _manager(request).list_saves,
        room_id,
        _username(request),
    )
    return RoomSaveListResponse(
        room_id=room_id,
        saves=[SaveSummaryResponse.model_validate(item) for item in saves],
    )


@router.post(
    "/{room_id}/saves",
    response_model=RoomSaveCreateResponse,
    status_code=status.HTTP_201_CREATED,
)
async def create_save(
    room_id: str,
    request: Request,
    payload: Optional[RoomSaveCreateRequest] = None,
) -> RoomSaveCreateResponse:
    result = await _run_room(
        _manager(request).save_room,
        room_id,
        _username(request),
        payload.name if payload is not None else None,
    )
    return RoomSaveCreateResponse(
        room_id=room_id,
        save_id=result["save_id"],
        name=result["name"],
        saves=[
            SaveSummaryResponse.model_validate(item)
            for item in result["saves"]
        ],
    )


@router.post(
    "/{room_id}/saves/{save_id}/load",
    response_model=RoomStateResponse,
)
async def load_save(
    room_id: str,
    save_id: str,
    request: Request,
) -> RoomStateResponse:
    state = await _run_room(
        _manager(request).load_save,
        room_id,
        _username(request),
        save_id,
    )
    return RoomStateResponse.model_validate(state)


@router.delete(
    "/{room_id}/saves/{save_id}",
    response_model=RoomSaveDeleteResponse,
)
async def delete_save(
    room_id: str,
    save_id: str,
    request: Request,
) -> RoomSaveDeleteResponse:
    result = await _run_room(
        _manager(request).delete_save,
        room_id,
        _username(request),
        save_id,
    )
    return RoomSaveDeleteResponse(
        room_id=room_id,
        save_id=result["save_id"],
        deleted=bool(result["deleted"]),
    )


__all__ = ["router"]
