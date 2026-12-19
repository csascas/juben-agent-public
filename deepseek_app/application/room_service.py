"""Application service for account-based multiplayer rooms."""
from __future__ import annotations

from collections import OrderedDict
import copy
import os
import queue
import secrets
import threading
import time
import uuid
from dataclasses import dataclass, field
from typing import Any, Dict, List, Mapping, Optional, Sequence, Tuple

from juben_killer.game_save import GameSaveStore
from juben_killer.juben_loader import is_script_dir, resolve_script_dir

from ..api_log import classify_error, public_error_message, usage_game_scope
from ..llm import record_provider_error
from ..storage import (
    DEFAULT_DB_NAME,
    SQLiteRoomStore,
    SQLiteSaveStore,
    SQLiteStateDB,
)
from .events import HostAdvanced, NotesChanged, RelationSuggestionCreated
from .game_service import GameService
from .history import is_message_visible_to_actor
from .player_assistant import (
    summarize_player_notes,
    summarize_relation_board_draft,
)
from .relation_board import (
    RelationBoardService,
    merge_relation_suggestion_into_board,
)
from .room_events import RoomEvent, RoomEventHub
from .room_events import RoomSubscription
from .room_store import RoomStore, is_valid_room_id
from .session import GameSessionFactory
from .slash_commands import (
    INVALID_COMMAND_CODE,
    SUPPORTED_SLASH_COMMANDS,
    invalid_command_message,
    is_slash_statement,
)


ROOM_VERSION = 1
DEFAULT_INVITATION_SECONDS = 24 * 60 * 60
DEFAULT_ROOM_LIMIT = 32


class RoomError(RuntimeError):
    """An expected room operation failure."""

    def __init__(
        self,
        status_code: int,
        code: str,
        message: str,
        details: Optional[Dict[str, Any]] = None,
    ) -> None:
        super().__init__(message)
        self.status_code = int(status_code)
        self.code = str(code)
        self.message = str(message)
        self.details = details or {}


@dataclass
class RoomMember:
    username: str
    joined_at: float = field(default_factory=time.time)
    ready: bool = False
    role: Optional[int] = None

    def to_dict(self) -> Dict[str, Any]:
        return {
            "username": self.username,
            "joined_at": self.joined_at,
            "ready": bool(self.ready),
            "role": self.role,
        }


@dataclass
class RoomInvitation:
    code: str
    created_by: str
    created_at: float = field(default_factory=time.time)
    expires_at: float = 0.0

    def to_dict(self) -> Dict[str, Any]:
        return {
            "code": self.code,
            "created_by": self.created_by,
            "created_at": self.created_at,
            "expires_at": self.expires_at,
        }


@dataclass
class RoomRecord:
    room_id: str
    owner_id: str
    script_root: str
    service: GameService
    save_store: GameSaveStore
    created_at: float
    updated_at: float
    status: str = "waiting"
    members: Dict[str, RoomMember] = field(default_factory=dict)
    invitations: Dict[str, RoomInvitation] = field(default_factory=dict)
    role_owners: Dict[int, str] = field(default_factory=dict)
    notes: Dict[str, List[Dict[str, Any]]] = field(default_factory=dict)
    relation_boards: Dict[str, Dict[str, Any]] = field(default_factory=dict)
    relation_suggestion_states: Dict[str, Dict[str, str]] = field(default_factory=dict)
    personal_relation_suggestions: Dict[str, List[Dict[str, Any]]] = field(default_factory=dict)
    message_ids: Dict[str, str] = field(default_factory=dict)
    turn_results: Dict[str, Dict[str, Any]] = field(default_factory=dict)
    events: RoomEventHub = field(
        default_factory=lambda: RoomEventHub(
            history_limit=1000,
            subscriber_queue_size=256,
        )
    )
    lock: threading.RLock = field(default_factory=threading.RLock)
    turn_lock: threading.RLock = field(default_factory=threading.RLock)
    active_cancel_event: Optional[threading.Event] = field(default=None, repr=False)
    active_turn_owner: str = field(default="", repr=False)


class _RoomEventSink:
    """Translate channel-neutral application events into room events."""

    def __init__(self, record: RoomRecord) -> None:
        self._record = record

    def publish(self, event: Any) -> None:
        if isinstance(event, HostAdvanced):
            self._record.events.append(
                "act.advanced",
                {
                    "act": int(event.next_act),
                    "reason": str(event.reason or ""),
                },
                durable=True,
            )
        elif isinstance(event, NotesChanged):
            self._record.events.append(
                "public_notes.updated",
                {"count": len(self._record.service.notes.snapshot())},
                durable=False,
            )
        elif isinstance(event, RelationSuggestionCreated):
            self._record.events.append(
                "relation_suggestion.created",
                {
                    "suggestion_id": str(event.suggestion_id),
                    "summary": str(event.summary or ""),
                    "node_count": int(event.node_count),
                    "edge_count": int(event.edge_count),
                },
                durable=False,
            )


class _AtomicRoomSaveStore(GameSaveStore):
    """兼容别名：GameSaveStore 已升级为原子写入的 JSON 存档存储。"""


class RoomManager:
    """Owns in-process rooms and their durable JSON manifests."""

    def __init__(
        self,
        project_root: str,
        session_factory: GameSessionFactory,
        *,
        storage_root: Optional[str] = None,
        client: Any = None,
        config: Optional[Dict[str, Any]] = None,
        max_rooms: Optional[int] = None,
        max_hot_rooms: int = DEFAULT_ROOM_LIMIT,
        room_store: Optional[RoomStore] = None,
        invitation_seconds: int = DEFAULT_INVITATION_SECONDS,
    ) -> None:
        if max_rooms is not None and int(max_rooms) < 1:
            raise ValueError("max_rooms 必须大于 0")
        if int(max_hot_rooms) < 1:
            raise ValueError("max_hot_rooms 必须大于 0")
        self._project_root = os.path.abspath(project_root)
        self._storage_root = os.path.abspath(storage_root or project_root)
        self._session_factory = session_factory
        self._client = client
        self._config = dict(config or {})
        self._max_rooms: Optional[int] = (
            int(max_rooms) if max_rooms is not None else None
        )
        self._max_hot_rooms: int = (
            min(int(max_hot_rooms), self._max_rooms)
            if self._max_rooms is not None
            else int(max_hot_rooms)
        )
        self._state_db = (
            room_store.db
            if isinstance(room_store, SQLiteRoomStore)
            else SQLiteStateDB(os.path.join(self._storage_root, DEFAULT_DB_NAME))
        )
        self._store = room_store or SQLiteRoomStore(
            self._storage_root,
            db=self._state_db,
        )
        self._invitation_seconds = max(1, int(invitation_seconds))
        self._rooms: "OrderedDict[str, RoomRecord]" = OrderedDict()
        self._index: Dict[str, Dict[str, Any]] = {}
        self._subscriptions: Dict[RoomSubscription, Tuple[str, str]] = {}
        self._lock = threading.RLock()
        self._restore()

    def _new_save_store(self, room_id: str) -> Any:
        if isinstance(self._store, SQLiteRoomStore):
            return SQLiteSaveStore(
                self._storage_root,
                scope="room",
                scope_id=room_id,
                db=self._state_db,
                legacy_file_name=os.path.join("api_room_saves", f"{room_id}.bin"),
            )
        return _AtomicRoomSaveStore(
            self._storage_root,
            file_name=os.path.join("api_room_saves", f"{room_id}.bin"),
        )

    # ==================== room lookup and persistence ====================

    @property
    def max_rooms(self) -> int:
        return self._max_rooms if self._max_rooms is not None else self._max_hot_rooms

    @property
    def max_hot_rooms(self) -> int:
        return self._max_hot_rooms

    def hot_count(self) -> int:
        with self._lock:
            return len(self._rooms)

    @property
    def client(self) -> Any:
        return self._client

    @property
    def config(self) -> Dict[str, Any]:
        return dict(self._config)

    @property
    def _scripts_root(self) -> str:
        factory_root = getattr(self._session_factory, "project_root", "")
        return str(factory_root or self._project_root)

    def _resolve_script_root(self, script_root: str) -> str:
        try:
            canonical, candidate = resolve_script_dir(self._scripts_root, script_root)
        except ValueError as exc:
            raise RoomError(
                400,
                "invalid_script_root",
                str(exc),
            ) from exc
        if not os.path.isdir(candidate) or not is_script_dir(candidate):
            raise RoomError(
                404,
                "script_not_found",
                f"剧本目录不存在：{script_root or canonical}",
            )
        return canonical

    def _new_room(self, owner_id: str, script_root: str) -> RoomRecord:
        resolved_script = self._resolve_script_root(script_root)
        room_id = uuid.uuid4().hex
        save_store = self._new_save_store(room_id)
        service = self._session_factory.create(
            script_root=resolved_script,
            save_store=save_store,
            client=self._client,
            config=self._config,
            load_script_now=True,
        )
        if service.script is None or int(service.script.max_act) < 0:
            raise RoomError(
                404,
                "script_not_found",
                f"剧本目录没有可用章节：{resolved_script}",
            )
        now = time.time()
        record = RoomRecord(
            room_id=room_id,
            owner_id=owner_id,
            script_root=resolved_script,
            service=service,
            save_store=save_store,
            created_at=now,
            updated_at=now,
            members={
                owner_id: RoomMember(username=owner_id, joined_at=now),
            },
        )
        service.set_event_sink(_RoomEventSink(record))
        return record

    def _sync_index_from_record(self, record: RoomRecord) -> None:
        service = record.service
        script = service.script
        meta = {
            "room_id": record.room_id,
            "owner_id": record.owner_id,
            "script_root": record.script_root,
            "status": record.status,
            "created_at": float(record.created_at),
            "updated_at": float(record.updated_at),
            "members": sorted(record.members.keys()),
            "member_count": len(record.members),
            "invitation_codes": list(record.invitations.keys()),
            "role_owners": {
                int(pid): str(owner)
                for pid, owner in sorted(record.role_owners.items())
            },
            "ai_player_ids": list(service.state.ai_player_ids),
            "ai_personas": service.state.ai_personas_snapshot(),
            "hint_level": int(getattr(service.state, "hint_level", 0) or 0),
            "primary_human_player_id": service.state.human_player_id,
            "max_act": int(script.max_act) if script is not None else -1,
            "current_act": int(service.state.current_act),
            "started": int(service.state.current_act) >= 0,
            "agent_ready": service.host_agent is not None,
            "player_names": _player_names_for(service, script),
        }
        with self._lock:
            self._index[record.room_id] = meta

    def _sync_index_from_manifest(self, manifest: Mapping[str, Any]) -> None:
        room_id = str(manifest.get("room_id") or "")
        if not is_valid_room_id(room_id):
            return
        owner_id = str(manifest.get("owner_id") or "")
        members = [
            str(item.get("username") or "")
            for item in (manifest.get("members") or [])
            if isinstance(item, Mapping) and str(item.get("username") or "")
        ]
        if owner_id and owner_id not in members:
            members.append(owner_id)
        invitations = [
            str(item.get("code") or "")
            for item in (manifest.get("invitations") or [])
            if isinstance(item, Mapping) and str(item.get("code") or "")
        ]
        snapshot = manifest.get("game_snapshot")
        snap = snapshot if isinstance(snapshot, Mapping) else {}
        current_act = int(snap.get("current_act", -1) or -1)
        role_owners = {
            int(pid): str(owner)
            for pid, owner in (manifest.get("role_owners") or {}).items()
            if str(pid).isdigit()
        }
        raw_names = snap.get("player_names") or {}
        player_names = {
            int(pid): str(name)
            for pid, name in raw_names.items()
            if str(pid).isdigit()
        } if isinstance(raw_names, Mapping) else {}
        ai_ids = [
            int(pid)
            for pid in (snap.get("ai_player_ids") or [])
            if isinstance(pid, int) and not isinstance(pid, bool)
        ]
        raw_personas = snap.get("ai_personas") or {}
        ai_personas = {
            int(pid): str(tag)
            for pid, tag in raw_personas.items()
            if str(pid).isdigit()
        } if isinstance(raw_personas, Mapping) else {}
        raw_script_root = str(manifest.get("script_root") or "")
        try:
            resolved_script_root = self._resolve_script_root(raw_script_root)
        except RoomError:
            resolved_script_root = raw_script_root or "juben"
        with self._lock:
            self._index[room_id] = {
                "room_id": room_id,
                "owner_id": owner_id,
                "script_root": resolved_script_root,
                "status": str(manifest.get("status") or "waiting"),
                "created_at": float(manifest.get("created_at") or time.time()),
                "updated_at": float(manifest.get("updated_at") or time.time()),
                "members": sorted(set(members)),
                "member_count": len(set(members)),
                "invitation_codes": invitations,
                "role_owners": role_owners,
                "ai_player_ids": ai_ids,
                "ai_personas": ai_personas,
                "hint_level": int(snap.get("hint_level", 0) or 0),
                "primary_human_player_id": snap.get("human_player_id"),
                "max_act": -1,
                "current_act": current_act,
                "started": current_act >= 0,
                "agent_ready": False,
                "player_names": player_names,
            }

    def _evict_if_needed_locked(self, *, keep_id: Optional[str] = None) -> None:
        """Evict least-recently-used idle hot rooms when over ``_max_hot_rooms``."""
        while len(self._rooms) > self._max_hot_rooms:
            active_sub_rooms = {
                rid for rid, _user in self._subscriptions.values()
            }
            evicted_id: Optional[str] = None
            for candidate_id, candidate in list(self._rooms.items()):
                if candidate_id == keep_id or candidate_id in active_sub_rooms:
                    continue
                if candidate.active_cancel_event is not None:
                    continue
                if not candidate.turn_lock.acquire(blocking=False):
                    continue
                try:
                    if not candidate.lock.acquire(blocking=False):
                        continue
                    try:
                        self._persist(candidate)
                        candidate.service.host_agent = None
                        candidate.service.ai_player_agents.clear()
                    finally:
                        candidate.lock.release()
                finally:
                    candidate.turn_lock.release()
                evicted_id = candidate_id
                break
            if evicted_id is None:
                break
            self._rooms.pop(evicted_id, None)

    def _persist(self, record: RoomRecord) -> None:
        record.updated_at = time.time()
        self._store.save(
            record.room_id,
            {
                "version": ROOM_VERSION,
                "room_id": record.room_id,
                "owner_id": record.owner_id,
                "script_root": record.script_root,
                "status": record.status,
                "created_at": record.created_at,
                "updated_at": record.updated_at,
                "members": [
                    member.to_dict()
                    for member in record.members.values()
                ],
                "invitations": [
                    invitation.to_dict()
                    for invitation in record.invitations.values()
                ],
                "role_owners": {
                    str(pid): username
                    for pid, username in record.role_owners.items()
                },
                "notes": record.notes,
                "relation_boards": record.relation_boards,
                "relation_suggestion_states": record.relation_suggestion_states,
                "personal_relation_suggestions": record.personal_relation_suggestions,
                "message_ids": record.message_ids,
                "turn_results": record.turn_results,
                "game_snapshot": record.service.build_snapshot(
                    name=f"联机房间 {record.room_id}",
                ),
                "events": [
                    {
                        "seq": event.seq,
                        "type": event.type,
                        "data": event.data,
                        "durable": event.durable,
                        "created_at": event.created_at,
                    }
                    for event in record.events.durable_events()
                ],
                "last_seq": record.events.last_seq,
            },
        )
        self._sync_index_from_record(record)

    def _restore(self) -> None:
        manifests = self._store.load_all()
        valid: List[Dict[str, Any]] = []
        for manifest in manifests:
            room_id = str(manifest.get("room_id") or "")
            if not is_valid_room_id(room_id):
                continue
            self._sync_index_from_manifest(manifest)
            valid.append(manifest)

        # 仅热加载最近活跃的 max_hot_rooms 个房间，其余冷房间按需懒加载恢复
        by_recent = sorted(
            valid,
            key=lambda item: float(item.get("updated_at") or item.get("created_at") or 0.0),
        )
        for manifest in by_recent[-self._max_hot_rooms:]:
            try:
                self._restore_one(manifest)
            except Exception:  # noqa: BLE001 - 单个损坏房间不应阻止启动
                rid = str(manifest.get("room_id") or "")
                self._index.pop(rid, None)
                continue

    def _restore_one(self, manifest: Mapping[str, Any]) -> None:
        room_id = str(manifest.get("room_id") or "")
        owner_id = str(manifest.get("owner_id") or "")
        if not owner_id:
            raise ValueError("房间缺少 owner_id")
        script_root = self._resolve_script_root(
            str(manifest.get("script_root") or "juben")
        )
        save_store = self._new_save_store(room_id)
        service = self._session_factory.create(
            script_root=script_root,
            save_store=save_store,
            client=self._client,
            config=self._config,
            load_script_now=True,
        )
        # 联机房间玩家私密笔记存放在 RoomRecord.notes，GameState._notes 承担“房间公共白板笔记”
        service._enable_host_notes_tool = True
        snapshot = manifest.get("game_snapshot")
        if isinstance(snapshot, dict):
            service.restore_game(
                snapshot=snapshot,
                script=service.script,
                client=self._client,
                config=self._config,
            )
            service.set_script(service.script, script_root=script_root)

        members: Dict[str, RoomMember] = {}
        raw_members = manifest.get("members")
        if isinstance(raw_members, list):
            for raw in raw_members:
                if not isinstance(raw, dict):
                    continue
                username = str(raw.get("username") or "")
                if not username:
                    continue
                role = raw.get("role")
                members[username] = RoomMember(
                    username=username,
                    joined_at=float(raw.get("joined_at") or time.time()),
                    ready=bool(raw.get("ready")),
                    role=(int(role) if role is not None else None),
                )
        members.setdefault(
            owner_id,
            RoomMember(username=owner_id),
        )

        invitations: Dict[str, RoomInvitation] = {}
        raw_invitations = manifest.get("invitations")
        if isinstance(raw_invitations, list):
            for raw in raw_invitations:
                if not isinstance(raw, dict):
                    continue
                code = str(raw.get("code") or "")
                if not code:
                    continue
                invitations[code] = RoomInvitation(
                    code=code,
                    created_by=str(raw.get("created_by") or owner_id),
                    created_at=float(raw.get("created_at") or time.time()),
                    expires_at=float(raw.get("expires_at") or 0.0),
                )

        role_owners = {
            int(pid): str(username)
            for pid, username in (manifest.get("role_owners") or {}).items()
        }
        notes = {
            str(username): [
                dict(note)
                for note in notes_list
                if isinstance(note, dict)
            ]
            for username, notes_list in (manifest.get("notes") or {}).items()
            if isinstance(notes_list, list)
        }
        relation_boards: Dict[str, Dict[str, Any]] = {}
        raw_relation_boards = manifest.get("relation_boards")
        if isinstance(raw_relation_boards, Mapping):
            for username, board in raw_relation_boards.items():
                if isinstance(board, Mapping):
                    relation_boards[str(username)] = copy.deepcopy(dict(board))
        relation_suggestion_states: Dict[str, Dict[str, str]] = {}
        raw_rel_states = manifest.get("relation_suggestion_states")
        if isinstance(raw_rel_states, Mapping):
            for username, mapping in raw_rel_states.items():
                if isinstance(mapping, Mapping):
                    relation_suggestion_states[str(username)] = {
                        str(sid): str(st)
                        for sid, st in mapping.items()
                        if str(st) in {"pending", "accepted", "dismissed"}
                    }
        personal_relation_suggestions: Dict[str, List[Dict[str, Any]]] = {}
        raw_personal_suggs = manifest.get("personal_relation_suggestions")
        if isinstance(raw_personal_suggs, Mapping):
            for username, items in raw_personal_suggs.items():
                if isinstance(items, list):
                    personal_relation_suggestions[str(username)] = [
                        copy.deepcopy(dict(item))
                        for item in items
                        if isinstance(item, Mapping)
                        and str(item.get("id") or "").strip()
                    ]
        message_ids = {
            str(key): str(value)
            for key, value in (manifest.get("message_ids") or {}).items()
        }
        turn_results = {
            str(key): dict(value)
            for key, value in (manifest.get("turn_results") or {}).items()
            if isinstance(value, dict)
        }

        saved_events: List[RoomEvent] = []
        for raw in manifest.get("events") or []:
            if not isinstance(raw, dict):
                continue
            try:
                saved_events.append(
                    RoomEvent(
                        seq=int(raw["seq"]),
                        type=str(raw["type"]),
                        data=raw.get("data"),
                        durable=bool(raw.get("durable", True)),
                        created_at=float(raw.get("created_at") or time.time()),
                    )
                )
            except (KeyError, TypeError, ValueError):
                continue

        record = RoomRecord(
            room_id=room_id,
            owner_id=owner_id,
            script_root=script_root,
            service=service,
            save_store=save_store,
            created_at=float(manifest.get("created_at") or time.time()),
            updated_at=float(manifest.get("updated_at") or time.time()),
            status=str(manifest.get("status") or "waiting"),
            members=members,
            invitations=invitations,
            role_owners=role_owners,
            notes=notes,
            relation_boards=relation_boards,
            relation_suggestion_states=relation_suggestion_states,
            personal_relation_suggestions=personal_relation_suggestions,
            message_ids=message_ids,
            turn_results=turn_results,
            events=RoomEventHub(
                history_limit=1000,
                subscriber_queue_size=256,
                events=saved_events,
                last_seq=int(manifest.get("last_seq") or 0),
            ),
        )
        service.set_event_sink(_RoomEventSink(record))
        self._rooms[room_id] = record
        self._rooms.move_to_end(room_id)
        self._sync_index_from_record(record)
        return record

    def _load_cold_locked(self, room_id: str) -> Optional[RoomRecord]:
        if not is_valid_room_id(room_id):
            return None
        try:
            manifest = self._store.load(room_id)
        except (FileNotFoundError, ValueError, OSError):
            self._index.pop(room_id, None)
            return None
        try:
            record = self._restore_one(manifest)
        except Exception:
            self._index.pop(room_id, None)
            return None
        self._evict_if_needed_locked(keep_id=room_id)
        return record

    def _room(self, room_id: str, username: str) -> RoomRecord:
        with self._lock:
            record = self._rooms.get(room_id)
            if record is None:
                meta = self._index.get(room_id)
                if meta is not None and username not in (meta.get("members") or []):
                    raise RoomError(404, "room_not_found", "房间不存在")
                record = self._load_cold_locked(room_id)
            if record is not None:
                self._rooms.move_to_end(room_id)
        if record is None:
            raise RoomError(404, "room_not_found", "房间不存在")
        with record.lock:
            if username not in record.members:
                raise RoomError(404, "room_not_found", "房间不存在")
        return record

    @staticmethod
    def _require_owner(record: RoomRecord, username: str) -> None:
        if record.owner_id != username:
            raise RoomError(403, "room_owner_required", "只有房主可以执行此操作")

    @staticmethod
    def _require_member(record: RoomRecord, username: str) -> None:
        if username not in record.members:
            raise RoomError(404, "room_not_found", "房间不存在")

    @staticmethod
    def _require_waiting(record: RoomRecord) -> None:
        if record.status != "waiting":
            raise RoomError(
                409,
                "room_not_waiting",
                "房间已经开局或关闭，不能再修改成员与角色",
            )

    @staticmethod
    def _require_active(record: RoomRecord) -> None:
        if record.status != "active":
            raise RoomError(
                409,
                "room_not_active",
                "房间尚未开局或已经关闭",
            )

    @staticmethod
    def _role_for(record: RoomRecord, username: str) -> int:
        for pid, owner in record.role_owners.items():
            if owner == username:
                return int(pid)
        raise RoomError(
            403,
            "room_role_required",
            "请先选择一个角色再加入对局",
        )

    # ==================== room/member operations ====================

    def create_room(
        self,
        owner_id: str,
        script_root: str = "",
    ) -> RoomRecord:
        owner = str(owner_id or "").strip()
        if not owner:
            raise RoomError(401, "authentication_required", "请先登录")
        with self._lock:
            total = len(set(self._index.keys()) | set(self._rooms.keys()))
            if self._max_rooms is not None and total >= self._max_rooms:
                raise RoomError(
                    429,
                    "room_limit_reached",
                    f"房间数量已达到上限 {self._max_rooms}",
                    {"max_rooms": self._max_rooms},
                )
            record = self._new_room(owner, script_root)
            with record.lock:
                record.events.append(
                    "room.created",
                    {
                        "owner_id": owner,
                        "script_root": record.script_root,
                    },
                )
                self._persist(record)
            self._rooms[record.room_id] = record
            self._rooms.move_to_end(record.room_id)
            self._evict_if_needed_locked(keep_id=record.room_id)
        return record

    def list_rooms(self, username: str) -> List[RoomRecord]:
        with self._lock:
            hot_records = list(self._rooms.values())
            cold_ids = [
                rid
                for rid, meta in self._index.items()
                if rid not in self._rooms and username in (meta.get("members") or [])
            ]
        result: List[RoomRecord] = []
        seen = set()
        for record in hot_records:
            with record.lock:
                if username in record.members:
                    result.append(record)
                    seen.add(record.room_id)
        for rid in cold_ids:
            if rid in seen:
                continue
            try:
                record = self._room(rid, username)
                result.append(record)
                seen.add(rid)
            except RoomError:
                continue
        result.sort(key=lambda item: item.created_at)
        return result

    def list_room_summaries(self, username: str) -> List[Dict[str, Any]]:
        """List room summaries (hot + cold) without forcing cold rooms into memory."""
        with self._lock:
            hot_ids = list(self._rooms.keys())
            cold_items = [
                dict(meta)
                for rid, meta in self._index.items()
                if rid not in self._rooms and username in (meta.get("members") or [])
            ]
        summaries: List[Dict[str, Any]] = []
        for rid in hot_ids:
            try:
                state = self.room_state(rid, username)
            except RoomError:
                continue
            summaries.append(state)
        summaries.extend(cold_items)
        summaries.sort(key=lambda item: float(item.get("created_at") or 0.0))
        return summaries

    def room_state(self, room_id: str, username: str) -> Dict[str, Any]:
        record = self._room(room_id, username)
        with record.lock:
            service = record.service
            script = service.script
            player_names = _player_names_for(service, script)
            members = [
                {
                    "username": member.username,
                    "joined_at": member.joined_at,
                    "ready": bool(member.ready),
                    "role": member.role,
                    "is_owner": member.username == record.owner_id,
                }
                for member in sorted(
                    record.members.values(),
                    key=lambda item: item.joined_at,
                )
            ]
            viewer_role = record.members[username].role
            viewer_actor = f"player{viewer_role}" if viewer_role is not None else None
            messages = _messages_snapshot(service, viewer_actor=viewer_actor)
            return {
                "room_id": record.room_id,
                "owner_id": record.owner_id,
                "script_root": record.script_root,
                "status": record.status,
                "created_at": record.created_at,
                "updated_at": record.updated_at,
                "members": members,
                "member_count": len(members),
                "role_owners": {
                    pid: owner
                    for pid, owner in sorted(record.role_owners.items())
                },
                "ai_player_ids": list(service.state.ai_player_ids),
                "ai_personas": service.state.ai_personas_snapshot(),
                "hint_level": int(getattr(service.state, "hint_level", 0) or 0),
                "primary_human_player_id": service.state.human_player_id,
                "max_act": int(script.max_act) if script is not None else -1,
                "current_act": int(service.state.current_act),
                "started": int(service.state.current_act) >= 0,
                "agent_ready": service.host_agent is not None,
                "player_names": player_names,
                "messages": messages,
                "last_seq": record.events.last_seq,
                "first_seq": record.events.first_seq,
            }

    def get_relation_board(
        self,
        room_id: str,
        username: str,
    ) -> Dict[str, Any]:
        record = self._room(room_id, username)
        with record.lock:
            self._require_member(record, username)
            return _relation_board_snapshot(record, username)

    def update_relation_board(
        self,
        room_id: str,
        username: str,
        expected_revision: int,
        nodes: List[Dict[str, Any]],
        edges: List[Dict[str, Any]],
    ) -> Dict[str, Any]:
        record = self._room(room_id, username)
        with record.lock:
            self._require_member(record, username)
            try:
                normalized = RelationBoardService.normalize_update(
                    expected_revision,
                    nodes,
                    edges,
                )
            except ValueError as exc:
                raise RoomError(
                    400,
                    "invalid_relation_board",
                    str(exc),
                ) from exc

            current = _relation_board_snapshot(record, username)
            if current["revision"] != expected_revision:
                raise RoomError(
                    409,
                    "relation_board_revision_conflict",
                    "人物关系板已被其他请求修改，请刷新后重试",
                    {"current_revision": current["revision"]},
                )

            record.relation_boards[username] = {
                "revision": current["revision"] + 1,
                "nodes": normalized["nodes"],
                "edges": normalized["edges"],
            }
            self._persist(record)
            return _relation_board_snapshot(record, username)

    def list_relation_suggestions(
        self,
        room_id: str,
        username: str,
    ) -> List[Dict[str, Any]]:
        record = self._room(room_id, username)
        with record.lock:
            self._require_member(record, username)
            member_states = record.relation_suggestion_states.get(username, {})
            result: List[Dict[str, Any]] = []
            for item in record.service.list_relation_suggestions():
                copied = copy.deepcopy(item)
                sid = str(copied.get("id") or "")
                copied["status"] = member_states.get(sid, "pending")
                copied.setdefault("source", "host")
                result.append(copied)
            for item in record.personal_relation_suggestions.get(username, []):
                copied = copy.deepcopy(item)
                sid = str(copied.get("id") or "")
                copied["status"] = member_states.get(
                    sid, str(copied.get("status") or "pending")
                )
                copied.setdefault("source", "ai_summary")
                result.append(copied)
            result.sort(
                key=lambda x: float(x.get("created_at") or 0.0), reverse=True
            )
            return result

    @staticmethod
    def _find_member_relation_suggestion(
        record: RoomRecord,
        username: str,
        suggestion_id: str,
    ) -> Optional[Dict[str, Any]]:
        for item in record.personal_relation_suggestions.get(username, []):
            if str(item.get("id") or "") == suggestion_id:
                return copy.deepcopy(item)
        for item in record.service.list_relation_suggestions():
            if str(item.get("id") or "") == suggestion_id:
                return copy.deepcopy(item)
        return None

    def accept_relation_suggestion(
        self,
        room_id: str,
        username: str,
        suggestion_id: str,
        node_indices: Optional[List[int]] = None,
        edge_indices: Optional[List[int]] = None,
    ) -> Dict[str, Any]:
        """Merge a shared Host or personal AI relation suggestion into this member's board."""
        record = self._room(room_id, username)
        with record.lock:
            self._require_member(record, username)
            suggestion = self._find_member_relation_suggestion(
                record, username, suggestion_id
            )
            if suggestion is None:
                raise RoomError(404, "suggestion_not_found", "关系板建议不存在")

            current = _relation_board_snapshot(record, username)
            merged_nodes, merged_edges = merge_relation_suggestion_into_board(
                list(current["nodes"]),
                list(current["edges"]),
                suggestion,
                node_indices=node_indices,
                edge_indices=edge_indices,
            )

            try:
                normalized = RelationBoardService.normalize_update(
                    current["revision"],
                    merged_nodes,
                    merged_edges,
                )
            except ValueError as exc:
                raise RoomError(400, "invalid_relation_board", str(exc)) from exc

            record.relation_boards[username] = {
                "revision": current["revision"] + 1,
                "nodes": normalized["nodes"],
                "edges": normalized["edges"],
            }
            record.relation_suggestion_states.setdefault(username, {})[
                suggestion_id
            ] = "accepted"
            updated = copy.deepcopy(suggestion)
            updated["status"] = "accepted"
            self._persist(record)
            return {
                "suggestion": updated,
                "board": _relation_board_snapshot(record, username),
            }

    def dismiss_relation_suggestion(
        self,
        room_id: str,
        username: str,
        suggestion_id: str,
    ) -> Dict[str, Any]:
        record = self._room(room_id, username)
        with record.lock:
            self._require_member(record, username)
            suggestion = self._find_member_relation_suggestion(
                record, username, suggestion_id
            )
            if suggestion is None:
                raise RoomError(404, "suggestion_not_found", "关系板建议不存在")
            record.relation_suggestion_states.setdefault(username, {})[
                suggestion_id
            ] = "dismissed"
            updated = copy.deepcopy(suggestion)
            updated["status"] = "dismissed"
            self._persist(record)
            return updated

    def summarize_notes(
        self,
        room_id: str,
        username: str,
        *,
        scope: str = "full",
        acts: Optional[Sequence[int]] = None,
        include_discussion: bool = False,
        prompt: str = "",
        mode: str = "new",
        target_note_id: Optional[str] = None,
    ) -> Dict[str, Any]:
        """以当前联机成员认领角色的视角生成个人 AI 总结笔记（仅写入该成员私有笔记）。"""
        record = self._room(room_id, username)
        clean_mode = str(mode or "new").strip().lower()
        if clean_mode not in ("new", "append"):
            raise RoomError(400, "invalid_summary_mode", "mode 必须是 'new' 或 'append'")
        with record.lock:
            self._require_member(record, username)
            self._require_active(record)
            pid = next(
                (int(p) for p, owner in record.role_owners.items() if owner == username),
                None,
            )
            if pid is None:
                raise RoomError(
                    400,
                    "role_required",
                    "请先认领角色后再使用 AI 总结笔记（旁观者没有专属角色线索）",
                )
            if record.service.client is None:
                raise RoomError(503, "agent_not_ready", "模型客户端尚未配置")
            if clean_mode == "append":
                if not str(target_note_id or "").strip():
                    raise RoomError(400, "invalid_note", "追加模式必须提供目标笔记 ID")
                if _find_note(record, username, str(target_note_id)) is None:
                    raise RoomError(404, "note_not_found", "目标笔记不存在")

        with usage_game_scope("room", record.room_id):
            try:
                generated = summarize_player_notes(
                    service=record.service,
                    player_id=pid,
                    scope=scope,
                    acts=acts,
                    include_discussion=include_discussion,
                    prompt=prompt,
                )
            except ValueError as exc:
                raise RoomError(400, "invalid_summary_request", str(exc)) from exc
            except RuntimeError as exc:
                raise RoomError(400, "agent_not_ready", str(exc)) from exc
            except Exception as exc:  # noqa: BLE001
                err_code, _status = classify_error(exc)
                record_provider_error(exc, record.service.config)
                raise RoomError(
                    502,
                    err_code or "upstream_error",
                    public_error_message(exc),
                ) from exc

        with record.lock:
            if clean_mode == "append":
                note = _find_note(record, username, str(target_note_id))
                if note is None:
                    raise RoomError(404, "note_not_found", "目标笔记不存在")
                old_content = str(note.get("content") or "").rstrip()
                section = f"## {generated['title']}\n\n{generated['content']}"
                note["content"] = (
                    f"{old_content}\n\n---\n\n{section}" if old_content else section
                )
                note["updated_at"] = time.time()
                note["revision"] = int(note.get("revision") or 1) + 1
                saved_note = dict(note)
            else:
                now = time.time()
                saved_note = {
                    "id": f"note-{uuid.uuid4().hex[:12]}",
                    "title": generated["title"],
                    "content": generated["content"],
                    "created_at": now,
                    "updated_at": now,
                    "revision": 1,
                }
                record.notes.setdefault(username, []).append(saved_note)
                saved_note = dict(saved_note)
            self._persist(record)
            return {
                "note": saved_note,
                "mode": clean_mode,
                "scope": generated["scope"],
                "acts": generated["acts"],
                "trimmed_messages": generated["trimmed_messages"],
                "inspected_images": generated["inspected_images"],
            }

    def summarize_relation_board(
        self,
        room_id: str,
        username: str,
        *,
        scope: str = "full",
        acts: Optional[Sequence[int]] = None,
        prompt: str = "",
        incremental: bool = True,
    ) -> Dict[str, Any]:
        """复用主持人热 KV Prefix Cache 为联机成员生成个人私有防剧透人物关系草案。"""
        record = self._room(room_id, username)
        with record.lock:
            self._require_member(record, username)
            self._require_active(record)
            pid = next(
                (int(p) for p, owner in record.role_owners.items() if owner == username),
                None,
            )
            if record.service.client is None:
                raise RoomError(503, "agent_not_ready", "模型客户端尚未配置")
            board_snapshot = (
                _relation_board_snapshot(record, username) if incremental else None
            )

        with usage_game_scope("room", record.room_id):
            try:
                draft = summarize_relation_board_draft(
                    service=record.service,
                    player_id=pid,
                    existing_board=board_snapshot,
                    scope=scope,
                    acts=acts,
                    prompt=prompt,
                    incremental=incremental,
                )
            except ValueError as exc:
                raise RoomError(400, "invalid_summary_request", str(exc)) from exc
            except RuntimeError as exc:
                raise RoomError(400, "agent_not_ready", str(exc)) from exc
            except Exception as exc:  # noqa: BLE001
                err_code, _status = classify_error(exc)
                record_provider_error(exc, record.service.config)
                raise RoomError(
                    502,
                    err_code or "upstream_error",
                    public_error_message(exc),
                ) from exc

        with record.lock:
            suggestion = {
                "id": f"sugg-{uuid.uuid4().hex[:12]}",
                "summary": draft["summary"],
                "nodes": copy.deepcopy(draft["nodes"]),
                "edges": copy.deepcopy(draft["edges"]),
                "status": "pending",
                "source": "ai_summary",
                "act": int(record.service.state.current_act),
                "created_at": time.time(),
            }
            record.personal_relation_suggestions.setdefault(username, []).append(
                suggestion
            )
            self._persist(record)
            return {
                "suggestion": copy.deepcopy(suggestion),
                "scope": draft["scope"],
                "acts": draft["acts"],
                "used_host_cache": draft["used_host_cache"],
                "inspected_images": draft["inspected_images"],
            }

    def subscribe_events(
        self,
        room_id: str,
        username: str,
        after_seq: int = 0,
    ) -> RoomSubscription:
        record = self._room(room_id, username)
        with record.lock:
            self._require_member(record, username)
            subscription = record.events.subscribe(after_seq)
            with self._lock:
                self._subscriptions[subscription] = (room_id, username)
        return subscription

    def unsubscribe_events(
        self,
        room_id: str,
        subscription: RoomSubscription,
    ) -> None:
        with self._lock:
            self._subscriptions.pop(subscription, None)
            record = self._rooms.get(room_id)
        if record is not None:
            record.events.unsubscribe(subscription)

    def _revoke_subscriptions(
        self,
        room_id: str,
        username: Optional[str] = None,
        *,
        discard_pending: bool = True,
        record: Optional[RoomRecord] = None,
        terminal_event: Optional[RoomEvent] = None,
    ) -> None:
        with self._lock:
            subscriptions = [
                subscription
                for subscription, owner in self._subscriptions.items()
                if owner[0] == room_id
                and (username is None or owner[1] == username)
            ]
            for subscription in subscriptions:
                self._subscriptions.pop(subscription, None)
            if record is None:
                record = self._rooms.get(room_id)
        if record is not None:
            for subscription in subscriptions:
                subscription.revoked = True
                if terminal_event is not None:
                    while True:
                        try:
                            subscription.queue.get_nowait()
                        except queue.Empty:
                            break
                    subscription.resync_required = False
                    subscription.overflowed = False
                    try:
                        subscription.queue.put_nowait(terminal_event)
                    except queue.Full:
                        pass
                elif discard_pending:
                    while True:
                        try:
                            subscription.queue.get_nowait()
                        except queue.Empty:
                            break
                record.events.unsubscribe(subscription)

    def create_invitation(
        self,
        room_id: str,
        username: str,
    ) -> Dict[str, Any]:
        record = self._room(room_id, username)
        with record.lock:
            self._require_owner(record, username)
            self._require_waiting(record)
            now = time.time()
            code = secrets.token_urlsafe(9)
            invitation = RoomInvitation(
                code=code,
                created_by=username,
                created_at=now,
                expires_at=now + self._invitation_seconds,
            )
            record.invitations[code] = invitation
            record.events.append(
                "invitation.created",
                {"created_by": username},
            )
            self._persist(record)
            return {
                **invitation.to_dict(),
                "room_id": record.room_id,
            }

    def join_room(self, username: str, code: str) -> RoomRecord:
        user = str(username or "").strip()
        invitation_code = str(code or "").strip()
        if not user:
            raise RoomError(401, "authentication_required", "请先登录")
        if not invitation_code:
            raise RoomError(400, "invalid_invitation", "邀请码不能为空")

        with self._lock:
            records = list(self._rooms.values())
            cold_match_ids = [
                rid
                for rid, meta in self._index.items()
                if rid not in self._rooms
                and invitation_code in (meta.get("invitation_codes") or [])
            ]
            for rid in cold_match_ids:
                loaded = self._load_cold_locked(rid)
                if loaded is not None:
                    records.append(loaded)
        now = time.time()
        for record in records:
            with record.lock:
                invitation = record.invitations.get(invitation_code)
                if invitation is None:
                    continue
                if invitation.expires_at and invitation.expires_at <= now:
                    record.invitations.pop(invitation_code, None)
                    self._persist(record)
                    raise RoomError(
                        410,
                        "invitation_expired",
                        "邀请码已经过期",
                    )
                self._require_waiting(record)
                if user not in record.members:
                    record.members[user] = RoomMember(
                        username=user,
                        joined_at=now,
                    )
                    record.events.append(
                        "member.joined",
                        {"username": user},
                    )
                record.invitations.pop(invitation_code, None)
                self._persist(record)
                return record
        raise RoomError(404, "invalid_invitation", "邀请码无效")

    def update_me(
        self,
        room_id: str,
        username: str,
        *,
        role: Optional[int] = None,
        role_set: bool = False,
        ready: Optional[bool] = None,
    ) -> Dict[str, Any]:
        record = self._room(room_id, username)
        with record.lock:
            self._require_member(record, username)
            self._require_waiting(record)
            member = record.members[username]
            if role_set:
                if role is not None:
                    script = record.service.script
                    if script is None or role not in script.player_ids:
                        raise RoomError(
                            400,
                            "invalid_role",
                            f"角色 {role} 不在当前剧本中",
                        )
                    current_owner = record.role_owners.get(role)
                    if current_owner and current_owner != username:
                        raise RoomError(
                            409,
                            "role_already_taken",
                            f"角色 {role} 已被其他账号选择",
                            {"role": role, "owner_id": current_owner},
                        )
                    for pid, owner in list(record.role_owners.items()):
                        if owner == username:
                            record.role_owners.pop(pid, None)
                    record.role_owners[int(role)] = username
                    member.role = int(role)
                else:
                    record.role_owners = {
                        pid: owner
                        for pid, owner in record.role_owners.items()
                        if owner != username
                    }
                    member.role = None
            if ready is not None:
                member.ready = bool(ready)
            record.events.append(
                "member.updated",
                {
                    "username": username,
                    "role": member.role,
                    "ready": member.ready,
                },
            )
            self._persist(record)
            return {
                "room_id": record.room_id,
                "username": username,
                "role": member.role,
                "ready": member.ready,
            }

    def leave_room(self, room_id: str, username: str) -> Dict[str, Any]:
        record = self._room(room_id, username)
        with record.lock:
            self._require_member(record, username)
            self._require_waiting(record)
            if username == record.owner_id:
                raise RoomError(
                    409,
                    "owner_cannot_leave",
                    "房主不能退出，可以直接关闭房间",
                )
            record.members.pop(username, None)
            record.role_owners = {
                pid: owner
                for pid, owner in record.role_owners.items()
                if owner != username
            }
            record.events.append(
                "member.left",
                {"username": username},
            )
            self._persist(record)
        self._revoke_subscriptions(room_id, username)
        return {"room_id": room_id, "left": True}

    def start_room(
        self,
        room_id: str,
        username: str,
        *,
        ai_personas: Optional[Mapping[Any, Any]] = None,
    ) -> Dict[str, Any]:
        record = self._room(room_id, username)
        with record.lock:
            self._require_owner(record, username)
            self._require_waiting(record)
            if not record.role_owners:
                raise RoomError(
                    409,
                    "room_has_no_roles",
                    "至少需要一名成员先选择角色",
                )
            if any(
                owner not in record.members
                for owner in record.role_owners.values()
            ):
                raise RoomError(
                    409,
                    "invalid_role_owner",
                    "角色所属账号已经离开房间",
                )
            try:
                record.service.start_room_game(
                    role_owners=record.role_owners,
                    client=self._client,
                    config=self._config,
                    ai_personas=ai_personas,
                )
            except ValueError as exc:
                raise RoomError(400, "invalid_start_config", str(exc)) from exc
            record.status = "active"
            record.events.append(
                "room.started",
                {
                    "role_owners": {
                        str(pid): owner
                        for pid, owner in sorted(
                            record.role_owners.items()
                        )
                    },
                    "ai_player_ids": list(
                        record.service.state.ai_player_ids
                    ),
                    "ai_personas": record.service.state.ai_personas_snapshot(),
                },
            )
            self._persist(record)
            return self._room_state_locked(record, username)

    def close_room(self, room_id: str, username: str) -> Dict[str, Any]:
        record = self._room(room_id, username)
        with record.turn_lock, record.lock:
            self._require_owner(record, username)
            if record.status != "closed":
                record.status = "closed"
                record.events.append(
                    "room.closed",
                    {"closed_by": username},
                )
                self._persist(record)
            record.service.host_agent = None
            record.service.ai_player_agents.clear()
            return {"room_id": room_id, "status": "closed"}

    def delete_room(self, room_id: str, username: str) -> Dict[str, Any]:
        record = self._room(room_id, username)
        with record.turn_lock, record.lock:
            with self._lock:
                if self._rooms.get(room_id) is not record:
                    raise RoomError(404, "room_not_found", "房间不存在")
            self._require_owner(record, username)
            deleted_event = record.events.append(
                "room.deleted",
                {"deleted_by": username},
                durable=False,
            )
            record.service.host_agent = None
            record.service.ai_player_agents.clear()
            with self._lock:
                self._rooms.pop(room_id, None)
                self._index.pop(room_id, None)
            deleted = self._store.delete(room_id)
            delete_scope = getattr(record.save_store, "delete_scope", None)
            if callable(delete_scope):
                delete_scope()
            else:
                try:
                    os.remove(record.save_store.file_path)
                except FileNotFoundError:
                    pass
        self._revoke_subscriptions(
            room_id,
            record=record,
            terminal_event=deleted_event,
        )
        return {"room_id": room_id, "deleted": deleted}

    def _room_state_locked(
        self,
        record: RoomRecord,
        username: str,
    ) -> Dict[str, Any]:
        # Used only by operations that already hold ``record.lock``.
        service = record.service
        script = service.script
        return {
            "room_id": record.room_id,
            "owner_id": record.owner_id,
            "script_root": record.script_root,
            "status": record.status,
            "created_at": record.created_at,
            "updated_at": record.updated_at,
            "members": [
                {
                    **member.to_dict(),
                    "is_owner": member.username == record.owner_id,
                }
                for member in record.members.values()
            ],
            "member_count": len(record.members),
            "role_owners": dict(record.role_owners),
            "ai_player_ids": list(service.state.ai_player_ids),
            "ai_personas": service.state.ai_personas_snapshot(),
            "hint_level": int(getattr(service.state, "hint_level", 0) or 0),
            "primary_human_player_id": service.state.human_player_id,
            "max_act": int(script.max_act) if script is not None else -1,
            "current_act": int(service.state.current_act),
            "started": int(service.state.current_act) >= 0,
            "agent_ready": service.host_agent is not None,
            "player_names": _player_names_for(service, script),
            "messages": _messages_snapshot(
                service,
                viewer_actor=(
                    f"player{record.members[username].role}"
                    if username in record.members
                    and record.members[username].role is not None
                    else None
                ),
            ),
            "last_seq": record.events.last_seq,
            "first_seq": record.events.first_seq,
        }

    # ==================== messages and turns ====================

    def context_compaction_status(
        self,
        room_id: str,
        username: str,
    ) -> Dict[str, Any]:
        record = self._room(room_id, username)
        with record.lock:
            return record.service.context_compaction_status()

    def update_context_compaction_settings(
        self,
        room_id: str,
        username: str,
        auto_compress_token_limit: int,
    ) -> Dict[str, Any]:
        record = self._room(room_id, username)
        with record.lock:
            self._require_owner(record, username)
            try:
                record.service.set_context_compaction_token_limit(
                    auto_compress_token_limit
                )
            except ValueError as exc:
                raise RoomError(
                    400,
                    "invalid_context_compaction_limit",
                    str(exc),
                ) from exc
            self._persist(record)
            return record.service.context_compaction_status()

    def manual_advance(
        self,
        room_id: str,
        username: str,
        reason: str = "",
    ) -> Dict[str, Any]:
        """人工应急放行阀（仅房主）：在模型卡关时强制推进一章并广播事件。"""
        record = self._room(room_id, username)
        with record.turn_lock, record.lock:
            self._require_owner(record, username)
            self._require_active(record)
            before_notice = len(record.service.state.discuss_messages_snapshot())
            try:
                result = record.service.manual_advance(reason)
            except ValueError as exc:
                raise RoomError(409, "already_at_max_act", str(exc)) from exc
            _publish_system_notices(record, before_notice)
            self._persist(record)
            return result

    def cancel_active_turn(
        self,
        room_id: str,
        username: str,
    ) -> Dict[str, Any]:
        """取消当前正在生成的房间回合（房主或该回合发起人可执行）。"""
        record = self._room(room_id, username)
        with record.lock:
            self._require_member(record, username)
            cancel_event = record.active_cancel_event
            turn_owner = record.active_turn_owner
            if cancel_event is None:
                return {"room_id": room_id, "cancelled": False}
            if username != record.owner_id and username != turn_owner:
                raise RoomError(
                    403,
                    "room_owner_required",
                    "只有房主或当前回合发起人可以中止生成",
                )
            cancel_event.set()
            return {"room_id": room_id, "cancelled": True}

    def compress_context_scope(
        self,
        room_id: str,
        username: str,
        scope: str,
    ) -> Dict[str, Any]:
        record = self._room(room_id, username)
        with record.turn_lock:
            with record.lock:
                self._require_owner(record, username)
                self._require_active(record)
                before_count = len(record.service.state.discuss_messages_snapshot())
            with usage_game_scope("room", room_id):
                result = record.service.compress_context_scope(scope)
            with record.lock:
                _publish_system_notices(record, before_count)
                self._persist(record)
            return result

    def restore_context_scope(
        self,
        room_id: str,
        username: str,
        scope: str,
    ) -> Dict[str, Any]:
        record = self._room(room_id, username)
        with record.turn_lock, record.lock:
            self._require_owner(record, username)
            self._require_active(record)
            before_count = len(record.service.state.discuss_messages_snapshot())
            result = record.service.restore_context_scope(scope)
            _publish_system_notices(record, before_count)
            self._persist(record)
            return result

    def restore_context_compaction(
        self,
        room_id: str,
        username: str,
        actor: str,
    ) -> Dict[str, Any]:
        record = self._room(room_id, username)
        with record.turn_lock, record.lock:
            self._require_owner(record, username)
            try:
                result = record.service.restore_context_compaction(actor)
            except Exception as exc:
                code = str(getattr(exc, "code", "") or "")
                if code:
                    raise RoomError(409, code, str(exc)) from exc
                raise
            self._persist(record)
            return result

    def generate_chapter_digest(
        self,
        room_id: str,
        username: str,
        actor: str,
        act: int,
    ) -> Dict[str, Any]:
        record = self._room(room_id, username)
        with record.turn_lock:
            with record.lock:
                self._require_owner(record, username)
                self._require_active(record)
            try:
                with usage_game_scope("room", room_id):
                    result = record.service.generate_chapter_digest(actor, act)
            except Exception as exc:
                code = str(getattr(exc, "code", "") or "")
                if code:
                    raise RoomError(409, code, str(exc)) from exc
                raise
            with record.lock:
                self._persist(record)
            return result

    def append_message(
        self,
        room_id: str,
        username: str,
        content: str,
        client_message_id: str = "",
    ) -> Dict[str, Any]:
        record = self._room(room_id, username)
        text = str(content or "").strip()
        if not text:
            raise RoomError(400, "empty_message", "发言内容不能为空")
        _reject_slash_statement(text)
        with record.lock:
            self._require_active(record)
            pid = self._role_for(record, username)
            dedupe_key = str(client_message_id or "").strip()
            if dedupe_key:
                scoped_key = _client_message_key(username, dedupe_key)
                existing_id = record.message_ids.get(scoped_key)
                if existing_id:
                    existing = _find_message(record.service, existing_id)
                    if existing is not None:
                        return {
                            "message": existing,
                            "duplicate": True,
                            "last_seq": record.events.last_seq,
                        }
            message_id = uuid.uuid4().hex
            message = _append_message(
                record,
                role=f"player{pid}",
                content=text,
                message_id=message_id,
                sender_username=username,
            )
            if dedupe_key:
                record.message_ids[
                    _client_message_key(username, dedupe_key)
                ] = message_id
                _trim_mapping(record.message_ids, 512)
            self._persist(record)
            return {
                "message": message,
                "duplicate": False,
                "last_seq": record.events.last_seq,
            }

    def host_turn(
        self,
        room_id: str,
        username: str,
        *,
        message: str = "",
        opening: bool = False,
        request_hint: bool = False,
        client_message_id: str = "",
        on_token: Optional[Any] = None,
        cancel_event: Optional[threading.Event] = None,
    ) -> Dict[str, Any]:
        record = self._room(room_id, username)
        text = str(message or "").strip()
        _reject_slash_statement(text)
        turn_cancel = cancel_event if cancel_event is not None else threading.Event()
        # 用 turn_lock 串行化回合，LLM 推理期间不持有 record.lock，
        # 避免阻塞同房间的线索/笔记/关系板读写及全站房间列表查询。
        with record.turn_lock:
            with record.lock:
                self._require_active(record)
                pid = self._role_for(record, username)
                turn_id = uuid.uuid4().hex
                human_message: Optional[Dict[str, Any]] = None
                dedupe_key = str(client_message_id or "").strip()
                scoped_key = (
                    _turn_result_key("host", username, dedupe_key)
                    if dedupe_key
                    else ""
                )
                if scoped_key and scoped_key in record.turn_results:
                    return {
                        **dict(record.turn_results[scoped_key]),
                        "duplicate": True,
                        "last_seq": record.events.last_seq,
                    }
                if record.service.host_agent is None:
                    raise RoomError(
                        409,
                        "agent_not_ready",
                        "主持人 Agent 尚未就绪",
                    )
                if text and not opening:
                    if scoped_key and scoped_key in record.message_ids:
                        existing = _find_message(
                            record.service,
                            record.message_ids[scoped_key],
                        )
                        if existing is not None:
                            human_message = existing
                    if human_message is None:
                        message_id = uuid.uuid4().hex
                        human_message = _append_message(
                            record,
                            role=f"player{pid}",
                            content=text,
                            message_id=message_id,
                            sender_username=username,
                        )
                        if scoped_key:
                            record.message_ids[scoped_key] = message_id
                            _trim_mapping(record.message_ids, 512)

                before_act = int(record.service.state.current_act)
                record.active_cancel_event = turn_cancel
                record.active_turn_owner = username
                record.events.append(
                    "turn.begin",
                    {
                        "turn_id": turn_id,
                        "actor": "host",
                    },
                    durable=False,
                )
                before_notice = len(
                    record.service.state.discuss_messages_snapshot()
                )

            def emit_token(token: str) -> None:
                record.events.append(
                    "turn.token",
                    {
                        "turn_id": turn_id,
                        "actor": "host",
                        "text": token,
                    },
                    durable=False,
                )
                if on_token is not None:
                    on_token(token)

            def emit_ai_event(ev: Dict[str, Any]) -> None:
                ev_type = ev.get("type")
                if ev_type == "begin":
                    record.events.append(
                        "turn.begin",
                        {
                            "turn_id": turn_id,
                            "actor": f"player{ev.get('player_id')}",
                            "player_id": ev.get("player_id"),
                            "name": ev.get("name"),
                        },
                        durable=False,
                    )
                elif ev_type == "token":
                    record.events.append(
                        "turn.token",
                        {
                            "turn_id": turn_id,
                            "actor": f"player{ev.get('player_id')}",
                            "player_id": ev.get("player_id"),
                            "text": str(ev.get("text") or ""),
                        },
                        durable=False,
                    )
                elif ev_type == "message":
                    msg_payload = {k: v for k, v in ev.items() if k != "type"}
                    record.events.append(
                        "message.created",
                        {"message": msg_payload},
                        durable=True,
                    )

            try:
                with usage_game_scope("room", room_id):
                    result = record.service.run_host_turn(
                        user_message=text,
                        is_opening=bool(opening),
                        on_token=emit_token,
                        cancel_event=turn_cancel,
                        request_hint=bool(request_hint),
                        on_ai_event=emit_ai_event,
                    )
            except RoomError as exc:
                with record.lock:
                    _publish_system_notices(record, before_notice)
                    record.events.append(
                        "turn.error",
                        {
                            "turn_id": turn_id,
                            "actor": "host",
                            "code": exc.code,
                            "message": exc.message,
                        },
                        durable=False,
                    )
                    self._persist(record)
                raise
            except Exception as exc:
                err_code, _status = classify_error(exc)
                record_provider_error(exc, getattr(record.service, "config", None))
                msg = public_error_message(exc)
                with record.lock:
                    _publish_system_notices(record, before_notice)
                    record.events.append(
                        "turn.error",
                        {
                            "turn_id": turn_id,
                            "actor": "host",
                            "code": err_code or "upstream_error",
                            "message": msg,
                        },
                        durable=False,
                    )
                    self._persist(record)
                raise RoomError(502, err_code or "upstream_error", msg) from exc
            finally:
                with record.lock:
                    if record.active_cancel_event is turn_cancel:
                        record.active_cancel_event = None
                        record.active_turn_owner = ""

            with record.lock:
                _publish_system_notices(record, before_notice)
                if turn_cancel.is_set():
                    after_act = int(record.service.state.current_act)
                    cancelled_payload = {
                        "turn_id": turn_id,
                        "actor": "host",
                        "cancelled": True,
                        "current_act": after_act,
                        "advanced": after_act > before_act,
                        "hint_level": int(record.service.state.hint_level),
                    }
                    record.events.append(
                        "turn.cancelled",
                        cancelled_payload,
                        durable=False,
                    )
                    self._persist(record)
                    return {
                        **cancelled_payload,
                        "reply": "",
                        "human_message": human_message,
                        "message": None,
                        "last_seq": record.events.last_seq,
                    }
                reply = str(result.get("reply") or "").strip()
                if not reply:
                    self._persist(record)
                    raise RoomError(
                        502,
                        "empty_completion",
                        "主持人没有返回内容，请重试一次",
                    )
                reply_message = _append_message(
                    record,
                    role="host",
                    content=reply,
                    message_id=uuid.uuid4().hex,
                )
                after_act = int(record.service.state.current_act)
                if after_act > before_act:
                    # The normal path publishes this through the event sink. Keep
                    # a fallback for injected test agents that do not call it.
                    recent = record.events.replay_after(0)
                    has_advance = any(
                        event.type == "act.advanced"
                        and int((event.data or {}).get("act", -1)) == after_act
                        for event in recent
                    )
                    if not has_advance:
                        record.events.append(
                            "act.advanced",
                            {"act": after_act, "reason": "host"},
                        )
                completed = {
                    "turn_id": turn_id,
                    "actor": "host",
                    "message_id": reply_message["id"],
                    "current_act": after_act,
                    "advanced": after_act > before_act,
                    "hint_level": int(record.service.state.hint_level),
                }
                record.events.append("turn.completed", completed)
                outcome = {
                    "turn_id": turn_id,
                    "reply": reply,
                    "current_act": after_act,
                    "advanced": after_act > before_act,
                    "hint_level": int(record.service.state.hint_level),
                    "human_message": human_message,
                    "message": reply_message,
                    "last_seq": record.events.last_seq,
                }
                if scoped_key:
                    record.turn_results[scoped_key] = dict(outcome)
                    _trim_mapping(record.turn_results, 256)
                self._persist(record)
                return outcome

    def ai_turn(
        self,
        room_id: str,
        username: str,
        *,
        player_id: Optional[int] = None,
        ai_replies: int = 0,
        mode: Optional[str] = None,
        max_speakers: int = 2,
        client_message_id: str = "",
        on_token: Optional[Any] = None,
        cancel_event: Optional[threading.Event] = None,
    ) -> Dict[str, Any]:
        record = self._room(room_id, username)
        turn_cancel = cancel_event if cancel_event is not None else threading.Event()
        with record.turn_lock:
            use_auto = False
            with record.lock:
                self._require_active(record)
                self._role_for(record, username)
                dedupe_key = str(client_message_id or "").strip()
                scoped_key = (
                    _turn_result_key("ai", username, dedupe_key)
                    if dedupe_key
                    else ""
                )
                if scoped_key and scoped_key in record.turn_results:
                    return {
                        **dict(record.turn_results[scoped_key]),
                        "duplicate": True,
                        "last_seq": record.events.last_seq,
                    }
                available = list(record.service.state.ai_player_ids)
                normalized_mode = str(mode or "").strip().lower()
                if player_id is not None:
                    wanted = [int(player_id)]
                elif normalized_mode == "auto":
                    if not available:
                        raise RoomError(
                            400,
                            "empty_ai_turn",
                            "当前房间没有可发言的 AI 玩家",
                        )
                    use_auto = True
                    wanted = []
                elif normalized_mode == "all":
                    wanted = available[:8]
                else:
                    wanted = available[: max(0, int(ai_replies))]
                if not use_auto and not wanted:
                    raise RoomError(
                        400,
                        "empty_ai_turn",
                        "请指定 AI 玩家或让至少一名 AI 发言",
                    )
                invalid = [pid for pid in wanted if pid not in available]
                if invalid:
                    raise RoomError(
                        400,
                        "invalid_ai_player",
                        f"AI 玩家 {invalid[0]} 不在当前房间中",
                        {"ai_player_ids": available},
                    )
                player_names_map = dict(record.service.state.player_names)
                record.active_cancel_event = turn_cancel
                record.active_turn_owner = username

            director_source = ""
            director_reason = ""
            turn_id = uuid.uuid4().hex
            messages: List[Dict[str, Any]] = []
            try:
                if use_auto:
                    with usage_game_scope("room", room_id):
                        plan = record.service.plan_auto_speakers(
                            max_speakers=max(1, min(8, int(max_speakers or 2))),
                        )
                    wanted = list(plan.speakers)
                    director_source = plan.source
                    director_reason = plan.reason
                    if not wanted:
                        raise RoomError(
                            400,
                            "empty_ai_turn",
                            "当前房间没有可发言的 AI 玩家",
                        )

                consecutive_transport_errors = 0
                for idx, pid in enumerate(wanted):
                    if turn_cancel.is_set():
                        break
                    name = player_names_map.get(pid) or f"玩家{pid}"
                    record.events.append(
                        "turn.begin",
                        {
                            "turn_id": turn_id,
                            "actor": f"player{pid}",
                            "player_id": pid,
                            "name": name,
                        },
                        durable=False,
                    )

                    def emit_token(token: str, _pid: int = pid) -> None:
                        record.events.append(
                            "turn.token",
                            {
                                "turn_id": turn_id,
                                "actor": f"player{_pid}",
                                "player_id": _pid,
                                "text": token,
                            },
                            durable=False,
                        )
                        if on_token is not None:
                            on_token(token)

                    before_notice = len(
                        record.service.state.discuss_messages_snapshot()
                    )
                    failed_notice: Optional[str] = None
                    transport_error = False
                    try:
                        with usage_game_scope("room", room_id):
                            reply = str(
                                record.service.run_ai_turn(
                                    pid=pid,
                                    name=name,
                                    on_token=emit_token,
                                    cancel_event=turn_cancel,
                                )
                                or ""
                            ).strip()
                    except Exception as exc:  # noqa: BLE001
                        reply = ""
                        err_code, _status = classify_error(exc)
                        record_provider_error(exc, getattr(record.service, "config", None))
                        msg = public_error_message(exc)
                        if err_code in ("authentication_error", "insufficient_quota"):
                            with record.lock:
                                _publish_system_notices(record, before_notice)
                                record.events.append(
                                    "turn.error",
                                    {
                                        "turn_id": turn_id,
                                        "actor": f"player{pid}",
                                        "code": err_code,
                                        "message": msg,
                                    },
                                    durable=False,
                                )
                                self._persist(record)
                            raise RoomError(502, err_code, msg) from exc
                        if err_code in ("timeout", "connection_error"):
                            transport_error = True
                        failed_notice = f"{name} 发言失败：{msg}"

                    if turn_cancel.is_set():
                        with record.lock:
                            _publish_system_notices(record, before_notice)
                        break

                    circuit_break_remaining = 0
                    with record.lock:
                        _publish_system_notices(record, before_notice)
                        ai_agent = record.service.ai_player_agents.get(pid)
                        yield_reason = getattr(ai_agent, "last_yield_reason", None)
                        if not reply and yield_reason:
                            consecutive_transport_errors = 0
                            notice = f"「{name}」暂不补充发言（{yield_reason}）。"
                            message = _append_message(
                                record,
                                role="system",
                                content=notice,
                                message_id=uuid.uuid4().hex,
                            )
                        elif not reply:
                            notice = failed_notice or f"{name} 发言失败：模型没有返回内容，请重试。"
                            # 失败提示写入 system 角色，只用于前端展示，不污染模型对话上下文
                            message = _append_message(
                                record,
                                role="system",
                                content=notice,
                                message_id=uuid.uuid4().hex,
                            )
                            if transport_error:
                                consecutive_transport_errors += 1
                                rem = len(wanted) - idx - 1
                                if consecutive_transport_errors >= 2 and rem > 0:
                                    circuit_break_remaining = rem
                            elif failed_notice is not None:
                                consecutive_transport_errors = 0
                        else:
                            consecutive_transport_errors = 0
                            message = _append_message(
                                record,
                                role=f"player{pid}",
                                content=reply,
                                message_id=uuid.uuid4().hex,
                            )
                        messages.append(message)
                        if circuit_break_remaining > 0:
                            breaker_msg = _append_message(
                                record,
                                role="system",
                                content=(
                                    f"上游模型连续超时/连接异常，已自动中止本轮剩余 {circuit_break_remaining} 位 AI 玩家发言以避免长时间阻塞，请稍后重试。"
                                ),
                                message_id=uuid.uuid4().hex,
                            )
                            messages.append(breaker_msg)
                    if circuit_break_remaining > 0:
                        break
            finally:
                with record.lock:
                    if record.active_cancel_event is turn_cancel:
                        record.active_cancel_event = None
                        record.active_turn_owner = ""

            with record.lock:
                cancelled = turn_cancel.is_set()
                if cancelled:
                    record.events.append(
                        "turn.cancelled",
                        {
                            "turn_id": turn_id,
                            "actor": "ai",
                            "player_ids": wanted,
                        },
                        durable=False,
                    )
                else:
                    completed = {
                        "turn_id": turn_id,
                        "actor": "ai",
                        "player_ids": wanted,
                        "message_ids": [
                            message["id"] for message in messages
                        ],
                    }
                    record.events.append("turn.completed", completed)
                outcome = {
                    "turn_id": turn_id,
                    "players": wanted,
                    "messages": messages,
                    "cancelled": cancelled,
                    "last_seq": record.events.last_seq,
                }
                if director_source:
                    outcome["director_source"] = director_source
                    outcome["director_reason"] = director_reason
                if scoped_key and not cancelled:
                    record.turn_results[scoped_key] = dict(outcome)
                    _trim_mapping(record.turn_results, 256)
                self._persist(record)
                return outcome

    # ==================== private notes ====================

    def list_notes(
        self,
        room_id: str,
        username: str,
        query: str = "",
    ) -> List[Dict[str, Any]]:
        record = self._room(room_id, username)
        with record.lock:
            notes = [dict(note) for note in record.notes.get(username, [])]
            keyword = str(query or "").strip().casefold()
            notes.sort(
                key=lambda item: (
                    float(item.get("updated_at") or 0.0),
                    str(item.get("id") or ""),
                ),
                reverse=True,
            )
            if not keyword:
                return notes
            return [
                note
                for note in notes
                if keyword in str(note.get("title") or "").casefold()
                or keyword in str(note.get("content") or "").casefold()
            ]

    def get_note(
        self,
        room_id: str,
        username: str,
        note_id: str,
    ) -> Dict[str, Any]:
        record = self._room(room_id, username)
        with record.lock:
            note = _find_note(record, username, note_id)
            if note is None:
                raise RoomError(404, "note_not_found", "笔记不存在")
            return dict(note)

    def create_note(
        self,
        room_id: str,
        username: str,
        title: str,
        content: str = "",
    ) -> Dict[str, Any]:
        record = self._room(room_id, username)
        clean_title = str(title or "").strip()
        if not clean_title:
            raise RoomError(400, "invalid_note", "笔记标题不能为空")
        if not isinstance(content, str):
            raise RoomError(400, "invalid_note", "笔记内容必须是字符串")
        now = time.time()
        with record.lock:
            note = {
                "id": f"note-{uuid.uuid4().hex[:12]}",
                "title": clean_title,
                "content": content,
                "created_at": now,
                "updated_at": now,
                "revision": 1,
            }
            record.notes.setdefault(username, []).append(note)
            self._persist(record)
            return dict(note)

    def update_note(
        self,
        room_id: str,
        username: str,
        note_id: str,
        title: str,
        content: str,
        expected_revision: Optional[int] = None,
    ) -> Dict[str, Any]:
        record = self._room(room_id, username)
        clean_title = str(title or "").strip()
        if not clean_title:
            raise RoomError(400, "invalid_note", "笔记标题不能为空")
        with record.lock:
            note = _find_note(record, username, note_id)
            if note is None:
                raise RoomError(404, "note_not_found", "笔记不存在")
            if (
                expected_revision is not None
                and int(note.get("revision") or 1) != int(expected_revision)
            ):
                raise RoomError(
                    409,
                    "note_revision_conflict",
                    "笔记已被其他请求修改，请刷新后重试",
                )
            note["title"] = clean_title
            note["content"] = content
            note["updated_at"] = time.time()
            note["revision"] = int(note.get("revision") or 1) + 1
            self._persist(record)
            return dict(note)

    def delete_note(
        self,
        room_id: str,
        username: str,
        note_id: str,
    ) -> Dict[str, Any]:
        record = self._room(room_id, username)
        with record.lock:
            notes = record.notes.get(username, [])
            kept = [
                note for note in notes
                if str(note.get("id") or "") != str(note_id)
            ]
            if len(kept) == len(notes):
                raise RoomError(404, "note_not_found", "笔记不存在")
            record.notes[username] = kept
            self._persist(record)
            return {"note_id": note_id, "deleted": True}

    # ==================== room public whiteboard notes ====================

    def list_public_notes(
        self,
        room_id: str,
        username: str,
        query: str = "",
    ) -> List[Dict[str, Any]]:
        record = self._room(room_id, username)
        with record.lock:
            self._require_member(record, username)
            return record.service.notes.list(query=query)

    def get_public_note(
        self,
        room_id: str,
        username: str,
        note_id: str,
    ) -> Dict[str, Any]:
        record = self._room(room_id, username)
        with record.lock:
            self._require_member(record, username)
            note = record.service.notes.get(note_id)
            if note is None:
                raise RoomError(404, "note_not_found", "公共白板笔记不存在")
            return note

    def create_public_note(
        self,
        room_id: str,
        username: str,
        title: str,
        content: str = "",
    ) -> Dict[str, Any]:
        record = self._room(room_id, username)
        with record.lock:
            self._require_member(record, username)
            try:
                note = record.service.notes.create(title=title, content=content)
            except ValueError as exc:
                raise RoomError(400, "invalid_note", str(exc)) from exc
            record.service.notify_notes_changed()
            self._persist(record)
            return note

    def update_public_note(
        self,
        room_id: str,
        username: str,
        note_id: str,
        title: str,
        content: str,
        expected_revision: Optional[int] = None,
    ) -> Dict[str, Any]:
        record = self._room(room_id, username)
        with record.lock:
            self._require_member(record, username)
            try:
                note = record.service.notes.update(
                    note_id=note_id,
                    title=title,
                    content=content,
                    expected_revision=expected_revision,
                )
            except KeyError as exc:
                raise RoomError(404, "note_not_found", "公共白板笔记不存在") from exc
            except ValueError as exc:
                msg = str(exc)
                if "revision" in msg.lower() or "修改" in msg:
                    raise RoomError(409, "note_revision_conflict", msg) from exc
                raise RoomError(400, "invalid_note", msg) from exc
            record.service.notify_notes_changed()
            self._persist(record)
            return note

    def delete_public_note(
        self,
        room_id: str,
        username: str,
        note_id: str,
    ) -> Dict[str, Any]:
        record = self._room(room_id, username)
        with record.lock:
            self._require_member(record, username)
            deleted = record.service.notes.delete(note_id)
            if not deleted:
                raise RoomError(404, "note_not_found", "公共白板笔记不存在")
            record.service.notify_notes_changed()
            self._persist(record)
            return {"note_id": note_id, "deleted": True}

    # ==================== role-private clues ====================

    def clue_chapter(
        self,
        room_id: str,
        username: str,
        act: int,
    ) -> Dict[str, Any]:
        record = self._room(room_id, username)
        with record.lock:
            self._require_active(record)
            pid = self._role_for(record, username)
            bundle = record.service.script
            if bundle is None:
                raise RoomError(409, "script_not_loaded", "房间尚未加载剧本")
            if act < 0 or act > int(bundle.max_act):
                raise RoomError(404, "chapter_not_found", f"第 {act} 章不存在")
            if act > int(record.service.state.current_act):
                raise RoomError(403, "chapter_locked", f"第 {act} 章尚未解锁")
            content = bundle.player_text(pid, act)
            image_entries = bundle.player_image_entries(pid, act)
            return {
                "room_id": record.room_id,
                "act": act,
                "role": pid,
                "title": _chapter_title(content, act),
                "content": content,
                "image_paths": [path for _name, path in image_entries],
                "image_entries": image_entries,
            }

    def clue_image_path(
        self,
        room_id: str,
        username: str,
        act: int,
        name: str,
    ) -> str:
        chapter = self.clue_chapter(room_id, username, act)
        for image_name, path in chapter["image_entries"]:
            if image_name == name:
                return str(path)
        raise RoomError(404, "image_not_found", f"图片 {name} 不存在")

    # ==================== shared room saves ====================

    def list_saves(
        self,
        room_id: str,
        username: str,
    ) -> List[Dict[str, Any]]:
        record = self._room(room_id, username)
        with record.lock:
            self._require_member(record, username)
            return _save_list(record)

    def save_room(
        self,
        room_id: str,
        username: str,
        name: Optional[str] = None,
    ) -> Dict[str, Any]:
        record = self._room(room_id, username)
        with record.lock:
            self._require_member(record, username)
            self._require_active(record)
            save_id, snapshot = record.service.save_snapshot(
                script_root=record.script_root,
                name=(name or "").strip() or None,
            )
            self._persist(record)
            return {
                "save_id": save_id,
                "name": str(snapshot.get("name") or ""),
                "saves": _save_list(record),
            }

    def load_save(
        self,
        room_id: str,
        username: str,
        save_id: str,
    ) -> Dict[str, Any]:
        record = self._room(room_id, username)
        with record.turn_lock, record.lock:
            self._require_member(record, username)
            self._require_active(record)
            try:
                snapshot = record.service.load_snapshot(save_id)
            except KeyError as exc:
                raise RoomError(404, "save_not_found", "存档不存在") from exc
            saved_script = str(snapshot.get("script_root") or "").strip()
            if saved_script and saved_script != record.script_root:
                raise RoomError(
                    409,
                    "save_script_mismatch",
                    "存档剧本与当前房间不一致，无法载入",
                )
            record.service._enable_host_notes_tool = True
            record.service.restore_game(
                snapshot=snapshot,
                script=record.service.script,
                client=self._client,
                config=self._config,
            )
            record.message_ids.clear()
            record.turn_results.clear()
            record.events.append(
                "room.reset",
                {
                    "reason": "save_loaded",
                    "current_act": int(record.service.state.current_act),
                },
            )
            self._persist(record)
            return self._room_state_locked(record, username)

    def delete_save(
        self,
        room_id: str,
        username: str,
        save_id: str,
    ) -> Dict[str, Any]:
        record = self._room(room_id, username)
        with record.lock:
            self._require_member(record, username)
            try:
                record.service.delete_save(save_id)
            except KeyError as exc:
                raise RoomError(404, "save_not_found", "存档不存在") from exc
            self._persist(record)
            return {"save_id": save_id, "deleted": True}

    # ==================== runtime lifecycle ====================

    def update_runtime(
        self,
        client: Any = None,
        config: Optional[Dict[str, Any]] = None,
    ) -> Any:
        with self._lock:
            self._client = client
            if config is not None:
                self._config = dict(config)
            records = list(self._rooms.values())
        for record in records:
            with record.turn_lock, record.lock:
                record.service.configure_runtime(self._client, self._config)
                if record.status == "active":
                    record.service.refresh_agents()
        return self._client

    def count(self) -> int:
        with self._lock:
            return len(set(self._index.keys()) | set(self._rooms.keys()))

    def clear(self) -> None:
        with self._lock:
            self._rooms.clear()
            self._index.clear()
            self._subscriptions.clear()

    def close_all(self) -> None:
        with self._lock:
            records = list(self._rooms.values())
        for record in records:
            with record.lock:
                try:
                    self._persist(record)
                except Exception:  # noqa: BLE001 - 关闭时尽力保存其余房间
                    pass
        with self._lock:
            self._rooms.clear()
            self._subscriptions.clear()
        for record in records:
            with record.lock:
                record.service.host_agent = None
                record.service.ai_player_agents.clear()


def _player_names_for(service: Any, script: Any) -> Dict[int, str]:
    """房间里的角色名。

    开局前 ``state.player_names`` 还是空的（角色在开局时才分配），这时回退到
    剧本本身的角色清单 —— 否则等待中的大厅列不出可选角色。
    """
    names = {
        int(pid): str(name)
        for pid, name in (service.state.player_names or {}).items()
    }
    if names or script is None:
        return names
    return {pid: script.player_name_hint(pid) for pid in script.player_ids}


def _messages_snapshot(
    service: GameService,
    *,
    viewer_actor: Optional[str] = None,
) -> List[Dict[str, Any]]:
    items: List[Dict[str, Any]] = []
    for message in service.state.discuss_messages_snapshot():
        kind = str(getattr(message, "kind", "speech") or "speech")
        if kind in ("chapter_unlock", "tool_audit"):
            continue
        visibility = str(getattr(message, "visibility", "public") or "public")
        if visibility != "public":
            if not viewer_actor or not is_message_visible_to_actor(message, viewer_actor):
                continue
        entry: Dict[str, Any] = {
            "id": str(getattr(message, "message_id", "") or ""),
            "role": message.role,
            "content": message.content,
            "timestamp": float(message.timestamp),
            "act": int(getattr(message, "act", -1)),
            "sender_username": str(
                getattr(message, "sender_username", "") or ""
            ),
        }
        if visibility != "public":
            entry["visibility"] = visibility
        items.append(entry)
    return items


def _publish_system_notices(record: RoomRecord, before_count: int) -> None:
    """把本次操作新写入的面向界面的 ``system`` 提示广播成 ``message.created``。

    注意跳过内部事件（``chapter_unlock`` / ``tool_audit``），避免把内部审计或
    章节事件错误广播到聊天区。
    """
    snapshot = record.service.state.discuss_messages_snapshot()
    for message in snapshot[max(0, int(before_count)):]:
        kind = str(getattr(message, "kind", "") or ("system" if message.role == "system" else "speech"))
        if message.role != "system" or kind != "system":
            continue
        record.events.append(
            "message.created",
            {
                "id": str(getattr(message, "message_id", "") or ""),
                "role": "system",
                "content": message.content,
                "timestamp": float(message.timestamp),
                "act": int(getattr(message, "act", -1)),
                "sender_username": "",
            },
        )


def _reject_slash_statement(value: str) -> None:
    """以 ``/`` 开头的发言是指令，不允许当普通房间消息提交给模型。"""
    if not is_slash_statement(value):
        return
    raise RoomError(
        400,
        INVALID_COMMAND_CODE,
        invalid_command_message(value),
        {"supported_commands": [f"/{name}" for name in SUPPORTED_SLASH_COMMANDS]},
    )


def _find_message(
    service: GameService,
    message_id: str,
) -> Optional[Dict[str, Any]]:
    for message in service.state.discuss_messages_snapshot():
        if str(getattr(message, "message_id", "") or "") == message_id:
            return {
                "id": message_id,
                "role": message.role,
                "content": message.content,
                "timestamp": float(message.timestamp),
                "act": int(getattr(message, "act", -1)),
                "sender_username": str(
                    getattr(message, "sender_username", "") or ""
                ),
            }
    return None


def _append_message(
    record: RoomRecord,
    *,
    role: str,
    content: str,
    message_id: str,
    sender_username: str = "",
) -> Dict[str, Any]:
    record.service.append_discuss(
        role,
        content,
        message_id=message_id,
        sender_username=sender_username,
    )
    message = _find_message(record.service, message_id)
    if message is None:
        raise RuntimeError("消息写入后无法读取")
    record.events.append("message.created", message)
    return message


def _trim_mapping(values: Dict[str, Any], limit: int) -> None:
    while len(values) > limit:
        oldest = next(iter(values))
        values.pop(oldest, None)


def _client_message_key(username: str, client_message_id: str) -> str:
    return f"{len(username)}:{username}{client_message_id}"


def _turn_result_key(
    kind: str,
    username: str,
    client_message_id: str,
) -> str:
    return f"{kind}:{_client_message_key(username, client_message_id)}"


def _find_note(
    record: RoomRecord,
    username: str,
    note_id: str,
) -> Optional[Dict[str, Any]]:
    for note in record.notes.get(username, []):
        if str(note.get("id") or "") == str(note_id):
            return note
    return None


def _chapter_title(content: str, act: int) -> str:
    for line in str(content or "").splitlines():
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


def _save_list(record: RoomRecord) -> List[Dict[str, Any]]:
    saves: List[Dict[str, Any]] = []
    for save_id, name, saved_at in record.service.list_saves():
        current_act = -1
        script_root = record.script_root
        try:
            snapshot = record.service.load_snapshot(save_id)
            if isinstance(snapshot, dict):
                current_act = int(snapshot.get("current_act", -1) or -1)
                script_root = str(
                    snapshot.get("script_root") or record.script_root
                )
        except Exception:  # noqa: BLE001 - 损坏存档不阻塞列表
            pass
        saves.append(
            {
                "save_id": save_id,
                "name": name,
                "saved_at": float(saved_at or 0.0),
                "script_root": script_root,
                "current_act": current_act,
            }
        )
    return saves


def _relation_board_snapshot(
    record: RoomRecord,
    username: str,
) -> Dict[str, Any]:
    board = record.relation_boards.get(username)
    if not isinstance(board, Mapping):
        board = {}
    revision = board.get("revision", 0)
    if (
        isinstance(revision, bool)
        or not isinstance(revision, int)
        or revision < 0
    ):
        revision = 0
    nodes = board.get("nodes", [])
    edges = board.get("edges", [])
    return {
        "room_id": record.room_id,
        "revision": revision,
        "nodes": copy.deepcopy(nodes) if isinstance(nodes, list) else [],
        "edges": copy.deepcopy(edges) if isinstance(edges, list) else [],
    }


__all__ = [
    "RoomError",
    "RoomInvitation",
    "RoomManager",
    "RoomMember",
    "RoomRecord",
]
