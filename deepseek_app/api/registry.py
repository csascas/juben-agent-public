"""In-process session registry with Hot/Cold LRU caching and lazy restore."""
from collections import OrderedDict
import os
import threading
import time
import uuid
from dataclasses import dataclass, field
from typing import Any, Dict, List, Optional

from juben_killer.game_save import GameSaveStore
from juben_killer.juben_loader import is_script_dir, resolve_script_dir

from deepseek_app.application.game_service import GameService
from deepseek_app.application.session import GameSessionFactory
from deepseek_app.storage import (
    DEFAULT_DB_NAME,
    SQLiteSaveStore,
    SQLiteSessionStore,
    SQLiteStateDB,
)

from .session_store import SessionStore, is_valid_session_id


DEFAULT_HOT_SESSION_LIMIT = 32


class SessionNotFoundError(KeyError):
    """Raised when a session id is unknown or expired."""


class SessionLimitError(RuntimeError):
    """Raised when an explicit total session cap is reached."""


@dataclass
class SessionRecord:
    session_id: str
    service: GameService
    save_store: GameSaveStore
    created_at: float
    last_seen_at: float
    owner_id: str = ""
    lock: threading.RLock = field(default_factory=threading.RLock)
    store: Optional[SessionStore] = None
    _on_persist: Optional[Any] = field(default=None, repr=False)

    def touch(self) -> None:
        self.last_seen_at = time.time()

    def persist(self) -> None:
        """把当前对局镜像到会话存储，让对局跨重启与冷热切换存活。

        尽力而为：磁盘写失败不应影响正在进行的一局（存档点是另一条独立链路）。
        """
        if self.store is None:
            return
        try:
            snapshot = self.service.build_snapshot()
            self.store.write(
                self.session_id,
                owner_id=self.owner_id,
                created_at=self.created_at,
                last_seen_at=self.last_seen_at,
                snapshot=snapshot,
            )
            if callable(self._on_persist):
                self._on_persist(self, snapshot)
        except Exception:  # noqa: BLE001 - 持久化失败不能打断对局
            pass


def _summary_from_manifest(manifest: Dict[str, Any]) -> Dict[str, Any]:
    snapshot = manifest.get("snapshot") or {}
    current_act = int(snapshot.get("current_act", -1) or -1)
    return {
        "session_id": str(manifest.get("session_id") or ""),
        "owner_id": str(manifest.get("owner_id") or "admin"),
        "script_root": str(
            manifest.get("script_root") or snapshot.get("script_root") or "juben"
        ),
        "created_at": float(manifest.get("created_at") or time.time()),
        "last_seen_at": float(manifest.get("last_seen_at") or time.time()),
        "current_act": current_act,
        "started": current_act >= 0,
        "agent_ready": False,
    }


def _summary_from_record(record: SessionRecord) -> Dict[str, Any]:
    state = record.service.session_state()
    return {
        "session_id": record.session_id,
        "owner_id": record.owner_id,
        "script_root": str(state.get("script_root") or record.service.script_root),
        "created_at": float(record.created_at),
        "last_seen_at": float(record.last_seen_at),
        "current_act": int(state.get("current_act", -1)),
        "started": bool(state.get("started")),
        "agent_ready": bool(state.get("agent_ready")),
    }


class SessionRegistry:
    """Thread-safe registry with Hot/Cold LRU cache and SQLite lazy restore.

    - Active sessions stay hot in ``self._sessions`` (LRU bounded by ``max_hot_sessions``).
    - Evicted idle sessions remain persisted on disk/SQLite and indexed in ``self._index``;
      accessing a cold session seamlessly hydrates it back into memory on demand.
    - When ``max_sessions`` is ``None`` (the default), there is no hard 32-session 429 ceiling.
      Passing an explicit ``max_sessions`` still enforces a strict total session cap.
    """

    def __init__(
        self,
        session_factory: GameSessionFactory,
        project_root: str,
        client: Any = None,
        config: Optional[Dict[str, Any]] = None,
        max_sessions: Optional[int] = None,
        max_hot_sessions: int = DEFAULT_HOT_SESSION_LIMIT,
        session_store: Optional[SessionStore] = None,
    ) -> None:
        if max_sessions is not None and int(max_sessions) < 1:
            raise ValueError("max_sessions 必须大于 0")
        if int(max_hot_sessions) < 1:
            raise ValueError("max_hot_sessions 必须大于 0")
        self._session_factory = session_factory
        self._project_root = os.path.abspath(project_root)
        self._client = client
        self._config = dict(config or {})
        self._max_sessions: Optional[int] = (
            int(max_sessions) if max_sessions is not None else None
        )
        self._max_hot_sessions: int = (
            min(int(max_hot_sessions), self._max_sessions)
            if self._max_sessions is not None
            else int(max_hot_sessions)
        )
        self._sessions: "OrderedDict[str, SessionRecord]" = OrderedDict()
        self._index: Dict[str, Dict[str, Any]] = {}
        self._lock = threading.RLock()
        self._state_db = (
            session_store.db
            if isinstance(session_store, SQLiteSessionStore)
            else SQLiteStateDB(os.path.join(self._project_root, DEFAULT_DB_NAME))
        )
        self._session_store = session_store or SQLiteSessionStore(
            self._project_root,
            db=self._state_db,
        )
        self._restore()

    def _new_save_store(self, session_id: str) -> Any:
        if isinstance(self._session_store, SQLiteSessionStore):
            return SQLiteSaveStore(
                self._project_root,
                scope="session",
                scope_id=session_id,
                db=self._state_db,
                legacy_file_name=os.path.join("api_saves", f"{session_id}.bin"),
            )
        return GameSaveStore(
            self._project_root,
            file_name=os.path.join("api_saves", f"{session_id}.bin"),
        )

    def _sync_index_entry(
        self,
        record: SessionRecord,
        snapshot: Optional[Dict[str, Any]] = None,
    ) -> None:
        with self._lock:
            current_act = (
                int(snapshot.get("current_act", -1))
                if isinstance(snapshot, dict)
                else int(record.service.state.current_act)
            )
            self._index[record.session_id] = {
                "session_id": record.session_id,
                "owner_id": record.owner_id,
                "script_root": str(
                    (snapshot or {}).get("script_root")
                    or record.service.script_root
                ),
                "created_at": float(record.created_at),
                "last_seen_at": float(record.last_seen_at),
                "current_act": current_act,
                "started": current_act >= 0,
                "agent_ready": record.service.host_agent is not None,
            }

    def _evict_if_needed_locked(self, *, keep_id: Optional[str] = None) -> None:
        """Evict least-recently-used idle hot sessions when over ``_max_hot_sessions``."""
        while len(self._sessions) > self._max_hot_sessions:
            evicted_id: Optional[str] = None
            evicted_record: Optional[SessionRecord] = None
            for candidate_id, candidate in list(self._sessions.items()):
                if candidate_id == keep_id:
                    continue
                if candidate.lock.acquire(blocking=False):
                    try:
                        candidate.persist()
                        self._sync_index_entry(candidate)
                        candidate.service.host_agent = None
                        candidate.service.ai_player_agents.clear()
                    finally:
                        candidate.lock.release()
                    evicted_id = candidate_id
                    evicted_record = candidate
                    break
            if evicted_id is None or evicted_record is None:
                break
            self._sessions.pop(evicted_id, None)

    def create(
        self,
        script_root: str = "",
        owner_id: str = "",
    ) -> SessionRecord:
        with self._lock:
            total = len(set(self._index.keys()) | set(self._sessions.keys()))
            if self._max_sessions is not None and total >= self._max_sessions:
                raise SessionLimitError(
                    f"会话数量已达到上限 {self._max_sessions}"
                )
            resolved_script_root, abs_script_dir = self._resolve_script_root_and_dir(script_root)
            if not os.path.isdir(abs_script_dir) or not is_script_dir(abs_script_dir):
                raise FileNotFoundError(f"剧本目录不存在：{script_root or resolved_script_root}")
            session_id = uuid.uuid4().hex
            save_store = self._new_save_store(session_id)
            service = self._session_factory.create(
                script_root=resolved_script_root,
                save_store=save_store,
                client=self._client,
                config=self._config,
                load_script_now=True,
            )
            now = time.time()
            record = SessionRecord(
                session_id=session_id,
                service=service,
                save_store=save_store,
                created_at=now,
                last_seen_at=now,
                owner_id=str(owner_id or ""),
                store=self._session_store,
                _on_persist=self._sync_index_entry,
            )
            self._sessions[session_id] = record
            self._sessions.move_to_end(session_id)
            record.persist()
            self._sync_index_entry(record)
            self._evict_if_needed_locked(keep_id=session_id)
            return record

    @property
    def _scripts_root(self) -> str:
        factory_root = getattr(self._session_factory, "project_root", "")
        return str(factory_root or self._project_root)

    def _resolve_script_root_and_dir(self, script_root: str):
        """Resolve one script identifier/path against the scripts project root."""
        return resolve_script_dir(self._scripts_root, script_root)

    def _resolve_script_root(self, script_root: str) -> str:
        """Resolve one script identifier/path into canonical script_root inside project_root."""
        canonical, _abs_dir = self._resolve_script_root_and_dir(script_root)
        return canonical

    # ==================== 持久化：冷热启动恢复 ====================

    def _restore(self) -> None:
        """索引全部已落盘会话，并只将最近活跃的热会话预加载到内存。"""
        if self._session_store is None:
            return
        manifests = self._session_store.load_all()
        valid: List[Dict[str, Any]] = []
        for manifest in manifests:
            session_id = str(manifest.get("session_id") or "")
            if not is_valid_session_id(session_id):
                continue
            if not isinstance(manifest.get("snapshot"), dict):
                continue
            summary = _summary_from_manifest(manifest)
            try:
                summary["script_root"] = self._resolve_script_root(summary["script_root"])
            except ValueError:
                pass
            self._index[session_id] = summary
            valid.append(manifest)

        # 仅热加载最近活跃的 max_hot_sessions 个会话，其余按需懒加载
        valid_by_recent = sorted(
            valid,
            key=lambda item: float(item.get("last_seen_at") or item.get("created_at") or 0.0),
        )
        hot_candidates = valid_by_recent[-self._max_hot_sessions:]
        for manifest in hot_candidates:
            try:
                self._restore_one(manifest)
            except Exception:  # noqa: BLE001 - 单个清单损坏/剧本丢失时跳过热加载
                sid = str(manifest.get("session_id") or "")
                self._index.pop(sid, None)
                continue

    def _restore_one(self, manifest: Dict[str, Any]) -> SessionRecord:
        session_id = str(manifest.get("session_id") or "")
        if not is_valid_session_id(session_id):
            raise ValueError(f"非法的会话 ID：{session_id!r}")
        snapshot = manifest.get("snapshot") or {}
        if not isinstance(snapshot, dict):
            raise ValueError("会话清单里缺少快照")

        script_root = str(
            manifest.get("script_root") or snapshot.get("script_root") or "juben"
        )
        resolved_script_root = self._resolve_script_root(script_root)
        script = self._session_factory.load_script(resolved_script_root)

        save_store = self._new_save_store(session_id)
        service = self._session_factory.create(
            script_root=resolved_script_root,
            save_store=save_store,
            client=self._client,
            config=self._config,
            load_script_now=False,
        )
        service.restore_game(
            snapshot=snapshot,
            script=script,
            client=self._client,
            config=self._config,
        )
        service.set_script(script, script_root=resolved_script_root)

        record = SessionRecord(
            session_id=session_id,
            service=service,
            save_store=save_store,
            created_at=float(manifest.get("created_at") or time.time()),
            last_seen_at=float(manifest.get("last_seen_at") or time.time()),
            owner_id=str(manifest.get("owner_id") or "admin"),
            store=self._session_store,
            _on_persist=self._sync_index_entry,
        )
        self._sessions[session_id] = record
        self._sessions.move_to_end(session_id)
        self._sync_index_entry(record, snapshot)
        return record

    def _load_cold_locked(self, session_id: str) -> Optional[SessionRecord]:
        """Lazily hydrate a cold session from persistent store into the hot LRU cache."""
        if self._session_store is None or not is_valid_session_id(session_id):
            return None
        manifest: Optional[Dict[str, Any]] = None
        loader = getattr(self._session_store, "load", None)
        if callable(loader):
            manifest = loader(session_id)
        else:
            for item in self._session_store.load_all():
                if str(item.get("session_id") or "") == session_id:
                    manifest = item
                    break
        if manifest is None:
            self._index.pop(session_id, None)
            return None
        try:
            record = self._restore_one(manifest)
        except Exception:
            self._index.pop(session_id, None)
            return None
        self._evict_if_needed_locked(keep_id=session_id)
        return record

    def get(
        self,
        session_id: str,
        touch: bool = True,
        owner_id: Optional[str] = None,
    ) -> SessionRecord:
        with self._lock:
            record = self._sessions.get(session_id)
            if record is None:
                meta = self._index.get(session_id)
                if meta is not None and owner_id is not None and meta.get("owner_id") != owner_id:
                    raise SessionNotFoundError(session_id)
                record = self._load_cold_locked(session_id)
            if (
                record is None
                or (
                    owner_id is not None
                    and record.owner_id != owner_id
                )
            ):
                raise SessionNotFoundError(session_id)
            self._sessions.move_to_end(session_id)
            if touch:
                record.touch()
                if session_id in self._index:
                    self._index[session_id]["last_seen_at"] = record.last_seen_at
            return record

    def delete(
        self,
        session_id: str,
        owner_id: Optional[str] = None,
    ) -> SessionRecord:
        with self._lock:
            record = self._sessions.get(session_id)
            if record is None:
                meta = self._index.get(session_id)
                if meta is not None and owner_id is not None and meta.get("owner_id") != owner_id:
                    raise SessionNotFoundError(session_id)
                record = self._load_cold_locked(session_id)
            if (
                record is None
                or (
                    owner_id is not None
                    and record.owner_id != owner_id
                )
            ):
                raise SessionNotFoundError(session_id)
            self._sessions.pop(session_id, None)
            self._index.pop(session_id, None)
        if self._session_store is not None:
            self._session_store.delete(session_id)
        delete_scope = getattr(record.save_store, "delete_scope", None)
        if callable(delete_scope):
            delete_scope()
        else:
            try:
                os.remove(record.save_store.file_path)
            except FileNotFoundError:
                pass
        return record

    def list_summaries(
        self,
        owner_id: Optional[str] = None,
    ) -> List[Dict[str, Any]]:
        """List all sessions (both hot and cold) without hydrating cold sessions into memory."""
        with self._lock:
            items: List[Dict[str, Any]] = []
            seen = set()
            for sid, record in self._sessions.items():
                if owner_id is not None and record.owner_id != owner_id:
                    continue
                summary = _summary_from_record(record)
                self._index[sid] = summary
                items.append(summary)
                seen.add(sid)
            for sid, meta in self._index.items():
                if sid in seen:
                    continue
                if owner_id is not None and str(meta.get("owner_id") or "") != owner_id:
                    continue
                items.append(dict(meta))
            items.sort(key=lambda item: float(item.get("created_at") or 0.0))
            return items

    def list_records(
        self,
        owner_id: Optional[str] = None,
    ) -> List[SessionRecord]:
        with self._lock:
            return sorted(
                (
                    record
                    for record in self._sessions.values()
                    if owner_id is None or record.owner_id == owner_id
                ),
                key=lambda record: record.created_at,
            )

    def cleanup_idle(self, max_age_seconds: float) -> int:
        """Evict hot sessions idle longer than ``max_age_seconds`` to cold storage."""
        cutoff = time.time() - max(0.0, float(max_age_seconds))
        evicted = 0
        with self._lock:
            for sid, record in list(self._sessions.items()):
                if record.last_seen_at > cutoff:
                    continue
                if record.lock.acquire(blocking=False):
                    try:
                        record.persist()
                        self._sync_index_entry(record)
                        record.service.host_agent = None
                        record.service.ai_player_agents.clear()
                    finally:
                        record.lock.release()
                    self._sessions.pop(sid, None)
                    evicted += 1
        return evicted

    def count(self) -> int:
        with self._lock:
            return len(set(self._index.keys()) | set(self._sessions.keys()))

    def hot_count(self) -> int:
        with self._lock:
            return len(self._sessions)

    def update_runtime(
        self,
        client: Any = None,
        config: Optional[Dict[str, Any]] = None,
    ) -> Any:
        """在运行时替换共享的 LLM 客户端与配置（改完设置不用重启进程）。"""
        with self._lock:
            self._client = client
            if config is not None:
                self._config = dict(config)
            records = list(self._sessions.values())

        for record in records:
            with record.lock:
                record.service.configure_runtime(client, self._config)
                record.service.refresh_agents()
                self._sync_index_entry(record)
        return self._client

    @property
    def client(self) -> Any:
        return self._client

    @property
    def config(self) -> Dict[str, Any]:
        return dict(self._config)

    @property
    def max_sessions(self) -> int:
        return self._max_sessions if self._max_sessions is not None else self._max_hot_sessions

    @property
    def max_hot_sessions(self) -> int:
        return self._max_hot_sessions

    def clear(self) -> None:
        with self._lock:
            self._sessions.clear()
            self._index.clear()

    def close_all(self) -> None:
        """Drop all agent references and clear the in-process registry."""
        with self._lock:
            records = list(self._sessions.values())
        for record in records:
            with record.lock:
                record.persist()
        with self._lock:
            self._sessions.clear()
        for record in records:
            with record.lock:
                record.service.host_agent = None
                record.service.ai_player_agents.clear()
