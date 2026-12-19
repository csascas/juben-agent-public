"""SQLite WAL storage backend for sessions, multiplayer rooms, saves, and chapter digests.

Design goals:
- Zero external dependencies (Python stdlib ``sqlite3``).
- WAL journal mode + ``synchronous=NORMAL`` + ``busy_timeout=5000`` for safe concurrent reads/writes.
- Short-lived per-operation connections guarded by an in-process RLock so Windows temporary
  directories never hit open-file lock errors during cleanup.
- Seamless one-way import of legacy JSON manifests (``api_sessions/*.json``, ``api_rooms/*.json``)
  and JSON save files (``api_saves/*.bin``, ``api_room_saves/*.bin``).
"""
from __future__ import annotations

import copy
import json
import os
import sqlite3
import threading
import time
import uuid
from contextlib import contextmanager
from typing import Any, Dict, Iterator, List, Mapping, Optional, Tuple

from juben_killer.game_save import (
    SAVE_VERSION,
    _normalize_loaded_snapshot,
)

from ..api.session_store import (
    DEFAULT_DIR_NAME as SESSION_LEGACY_DIR,
    MANIFEST_VERSION,
    is_valid_session_id,
)
from ..application.room_store import (
    DEFAULT_DIRECTORY as ROOM_LEGACY_DIR,
    is_valid_room_id,
)

DEFAULT_DB_NAME = "juben_state.db"


class SQLiteStateDB:
    """Thread-safe SQLite WAL database managing sessions, rooms, saves, and digests."""

    def __init__(self, db_path: str) -> None:
        self.db_path = os.path.abspath(db_path)
        self._lock = threading.RLock()
        self._initialized = False
        self._init_schema()

    @contextmanager
    def _connect(self) -> Iterator[sqlite3.Connection]:
        parent = os.path.dirname(self.db_path)
        if parent:
            os.makedirs(parent, exist_ok=True)
        conn = sqlite3.connect(
            self.db_path,
            timeout=10.0,
            isolation_level=None,
        )
        try:
            conn.execute("PRAGMA busy_timeout=5000")
            conn.execute("PRAGMA synchronous=NORMAL")
            conn.execute("PRAGMA foreign_keys=ON")
            yield conn
        finally:
            conn.close()

    def _init_schema(self) -> None:
        with self._lock:
            if self._initialized:
                return
            with self._connect() as conn:
                conn.execute("PRAGMA journal_mode=WAL")
                conn.execute("BEGIN")
                try:
                    conn.execute(
                        """
                        CREATE TABLE IF NOT EXISTS sessions (
                            session_id TEXT PRIMARY KEY,
                            owner_id TEXT NOT NULL DEFAULT '',
                            script_root TEXT NOT NULL DEFAULT 'juben',
                            created_at REAL NOT NULL,
                            last_seen_at REAL NOT NULL,
                            saved_at REAL NOT NULL,
                            payload_json TEXT NOT NULL
                        )
                        """
                    )
                    conn.execute(
                        """
                        CREATE TABLE IF NOT EXISTS rooms (
                            room_id TEXT PRIMARY KEY,
                            owner_id TEXT NOT NULL DEFAULT '',
                            script_root TEXT NOT NULL DEFAULT 'juben',
                            status TEXT NOT NULL DEFAULT 'waiting',
                            created_at REAL NOT NULL,
                            updated_at REAL NOT NULL,
                            payload_json TEXT NOT NULL
                        )
                        """
                    )
                    conn.execute(
                        """
                        CREATE TABLE IF NOT EXISTS saves (
                            scope TEXT NOT NULL,
                            scope_id TEXT NOT NULL,
                            save_id TEXT NOT NULL,
                            name TEXT NOT NULL,
                            saved_at REAL NOT NULL,
                            payload_json TEXT NOT NULL,
                            PRIMARY KEY (scope, scope_id, save_id)
                        )
                        """
                    )
                    conn.execute(
                        """
                        CREATE INDEX IF NOT EXISTS idx_saves_scope_time
                        ON saves (scope, scope_id, saved_at DESC)
                        """
                    )
                    conn.execute(
                        """
                        CREATE TABLE IF NOT EXISTS chapter_digests (
                            scope TEXT NOT NULL,
                            scope_id TEXT NOT NULL,
                            actor TEXT NOT NULL,
                            act INTEGER NOT NULL,
                            digest TEXT NOT NULL,
                            updated_at REAL NOT NULL,
                            PRIMARY KEY (scope, scope_id, actor, act)
                        )
                        """
                    )
                    conn.execute("COMMIT")
                except BaseException:
                    conn.execute("ROLLBACK")
                    raise
            self._initialized = True

    def journal_mode(self) -> str:
        with self._lock, self._connect() as conn:
            row = conn.execute("PRAGMA journal_mode").fetchone()
            return str(row[0] if row else "").lower()

    def upsert_digest(
        self,
        scope: str,
        scope_id: str,
        actor: str,
        act: int,
        digest: str,
    ) -> None:
        now = time.time()
        with self._lock, self._connect() as conn:
            conn.execute(
                """
                INSERT INTO chapter_digests (scope, scope_id, actor, act, digest, updated_at)
                VALUES (?, ?, ?, ?, ?, ?)
                ON CONFLICT(scope, scope_id, actor, act)
                DO UPDATE SET digest = excluded.digest, updated_at = excluded.updated_at
                """,
                (str(scope), str(scope_id), str(actor), int(act), str(digest), now),
            )

    def load_digests(self, scope: str, scope_id: str) -> Dict[str, Dict[int, str]]:
        result: Dict[str, Dict[int, str]] = {}
        with self._lock, self._connect() as conn:
            rows = conn.execute(
                """
                SELECT actor, act, digest
                FROM chapter_digests
                WHERE scope = ? AND scope_id = ?
                ORDER BY act ASC
                """,
                (str(scope), str(scope_id)),
            ).fetchall()
        for actor, act, digest in rows:
            result.setdefault(str(actor), {})[int(act)] = str(digest)
        return result

    def delete_digests(self, scope: str, scope_id: str) -> None:
        with self._lock, self._connect() as conn:
            conn.execute(
                "DELETE FROM chapter_digests WHERE scope = ? AND scope_id = ?",
                (str(scope), str(scope_id)),
            )


def _sync_snapshot_digests(
    conn: sqlite3.Connection,
    scope: str,
    scope_id: str,
    digests: Any,
    now: float,
) -> None:
    """Sync GameState.chapter_digests into the SQLite ``chapter_digests`` table."""
    if not isinstance(digests, Mapping):
        return
    for actor, act_map in digests.items():
        actor_key = str(actor or "").strip()
        if not actor_key or not isinstance(act_map, Mapping):
            continue
        for raw_act, text in act_map.items():
            try:
                act = int(raw_act)
            except (TypeError, ValueError):
                continue
            cleaned = str(text or "").strip()
            if not cleaned:
                continue
            conn.execute(
                """
                INSERT INTO chapter_digests (scope, scope_id, actor, act, digest, updated_at)
                VALUES (?, ?, ?, ?, ?, ?)
                ON CONFLICT(scope, scope_id, actor, act) DO UPDATE SET
                    digest = excluded.digest,
                    updated_at = excluded.updated_at
                """,
                (scope, str(scope_id), actor_key, act, cleaned, now),
            )


class SQLiteSessionStore:
    """Drop-in replacement for ``SessionStore`` backed by SQLite WAL."""

    def __init__(
        self,
        project_root: str,
        *,
        db: Optional[SQLiteStateDB] = None,
        db_name: str = DEFAULT_DB_NAME,
        legacy_dir_name: str = SESSION_LEGACY_DIR,
    ) -> None:
        self._root = os.path.abspath(project_root)
        self.db = db or SQLiteStateDB(os.path.join(self._root, db_name))
        self.directory = os.path.join(self._root, legacy_dir_name)

    def write(
        self,
        session_id: str,
        *,
        owner_id: str = "",
        created_at: float,
        last_seen_at: float,
        snapshot: Mapping[str, Any],
    ) -> None:
        if not is_valid_session_id(session_id):
            raise ValueError(f"非法的会话 ID：{session_id!r}")
        now = time.time()
        script_root = str(snapshot.get("script_root") or "juben")
        payload = {
            "version": MANIFEST_VERSION,
            "session_id": session_id,
            "owner_id": str(owner_id or ""),
            "script_root": script_root,
            "created_at": float(created_at),
            "last_seen_at": float(last_seen_at),
            "saved_at": now,
            "snapshot": dict(snapshot),
        }
        serialized = json.dumps(payload, ensure_ascii=False)
        with self.db._lock, self.db._connect() as conn:
            conn.execute(
                """
                INSERT INTO sessions (
                    session_id, owner_id, script_root,
                    created_at, last_seen_at, saved_at, payload_json
                ) VALUES (?, ?, ?, ?, ?, ?, ?)
                ON CONFLICT(session_id) DO UPDATE SET
                    owner_id = excluded.owner_id,
                    script_root = excluded.script_root,
                    created_at = excluded.created_at,
                    last_seen_at = excluded.last_seen_at,
                    saved_at = excluded.saved_at,
                    payload_json = excluded.payload_json
                """,
                (
                    session_id,
                    str(owner_id or ""),
                    script_root,
                    float(created_at),
                    float(last_seen_at),
                    now,
                    serialized,
                ),
            )
            _sync_snapshot_digests(
                conn,
                "session",
                session_id,
                snapshot.get("chapter_digests") if isinstance(snapshot, Mapping) else None,
                now,
            )

    def delete(self, session_id: str) -> None:
        with self.db._lock, self.db._connect() as conn:
            conn.execute(
                "DELETE FROM sessions WHERE session_id = ?",
                (str(session_id),),
            )
            conn.execute(
                "DELETE FROM saves WHERE scope = 'session' AND scope_id = ?",
                (str(session_id),),
            )
            conn.execute(
                "DELETE FROM chapter_digests WHERE scope = 'session' AND scope_id = ?",
                (str(session_id),),
            )
        legacy_path = os.path.join(self.directory, f"{session_id}.json")
        try:
            os.remove(legacy_path)
        except FileNotFoundError:
            pass

    def _import_legacy_json(self) -> None:
        if not os.path.isdir(self.directory):
            return
        for name in sorted(os.listdir(self.directory)):
            if not name.endswith(".json"):
                continue
            full = os.path.join(self.directory, name)
            try:
                with open(full, "r", encoding="utf-8") as handle:
                    data = json.load(handle)
            except (OSError, ValueError):
                continue
            if not isinstance(data, dict) or data.get("version") != MANIFEST_VERSION:
                continue
            session_id = str(data.get("session_id") or "")
            if not is_valid_session_id(session_id):
                continue
            snapshot = data.get("snapshot")
            if not isinstance(snapshot, dict):
                continue
            if self.exists(session_id):
                continue
            self.write(
                session_id,
                owner_id=str(data.get("owner_id") or ""),
                created_at=float(data.get("created_at") or time.time()),
                last_seen_at=float(data.get("last_seen_at") or time.time()),
                snapshot=snapshot,
            )

    def load_all(self) -> List[Dict[str, Any]]:
        self._import_legacy_json()
        manifests: List[Dict[str, Any]] = []
        with self.db._lock, self.db._connect() as conn:
            rows = conn.execute(
                "SELECT payload_json FROM sessions ORDER BY created_at ASC"
            ).fetchall()
        for (raw_json,) in rows:
            try:
                data = json.loads(raw_json)
            except ValueError:
                continue
            if not isinstance(data, dict):
                continue
            if not is_valid_session_id(str(data.get("session_id") or "")):
                continue
            if not isinstance(data.get("snapshot"), dict):
                continue
            manifests.append(data)
        return manifests

    def load(self, session_id: str) -> Optional[Dict[str, Any]]:
        if not is_valid_session_id(session_id):
            return None
        with self.db._lock, self.db._connect() as conn:
            row = conn.execute(
                "SELECT payload_json FROM sessions WHERE session_id = ? LIMIT 1",
                (str(session_id),),
            ).fetchone()
        if row is None:
            return None
        try:
            data = json.loads(row[0])
        except ValueError:
            return None
        if not isinstance(data, dict) or not isinstance(data.get("snapshot"), dict):
            return None
        return data

    def exists(self, session_id: str) -> bool:
        with self.db._lock, self.db._connect() as conn:
            row = conn.execute(
                "SELECT 1 FROM sessions WHERE session_id = ? LIMIT 1",
                (str(session_id),),
            ).fetchone()
        return row is not None


class SQLiteRoomStore:
    """Drop-in replacement for ``RoomStore`` backed by SQLite WAL."""

    def __init__(
        self,
        project_root: os.PathLike[str] | str,
        *,
        db: Optional[SQLiteStateDB] = None,
        db_name: str = DEFAULT_DB_NAME,
        directory: os.PathLike[str] | str = ROOM_LEGACY_DIR,
    ) -> None:
        self._root = os.path.abspath(os.fspath(project_root))
        self.db = db or SQLiteStateDB(os.path.join(self._root, db_name))
        self._storage_dir = os.path.abspath(
            os.path.join(self._root, os.fspath(directory))
        )

    @property
    def storage_dir(self) -> str:
        return self._storage_dir

    def save(self, room_id: str, manifest: Mapping[str, Any]) -> None:
        if not is_valid_room_id(room_id):
            raise ValueError(f"Invalid room id: {room_id!r}")
        if not isinstance(manifest, Mapping):
            raise TypeError("Room manifest must be a mapping")
        payload = dict(manifest)
        serialized = json.dumps(payload, ensure_ascii=False)
        now = time.time()
        with self.db._lock, self.db._connect() as conn:
            conn.execute(
                """
                INSERT INTO rooms (
                    room_id, owner_id, script_root, status,
                    created_at, updated_at, payload_json
                ) VALUES (?, ?, ?, ?, ?, ?, ?)
                ON CONFLICT(room_id) DO UPDATE SET
                    owner_id = excluded.owner_id,
                    script_root = excluded.script_root,
                    status = excluded.status,
                    created_at = excluded.created_at,
                    updated_at = excluded.updated_at,
                    payload_json = excluded.payload_json
                """,
                (
                    room_id,
                    str(payload.get("owner_id") or ""),
                    str(payload.get("script_root") or "juben"),
                    str(payload.get("status") or "waiting"),
                    float(payload.get("created_at") or now),
                    float(payload.get("updated_at") or now),
                    serialized,
                ),
            )
            room_snap = payload.get("snapshot")
            _sync_snapshot_digests(
                conn,
                "room",
                room_id,
                room_snap.get("chapter_digests") if isinstance(room_snap, Mapping) else None,
                now,
            )

    def load(self, room_id: str) -> Dict[str, Any]:
        if not is_valid_room_id(room_id):
            raise ValueError(f"Invalid room id: {room_id!r}")
        with self.db._lock, self.db._connect() as conn:
            row = conn.execute(
                "SELECT payload_json FROM rooms WHERE room_id = ? LIMIT 1",
                (room_id,),
            ).fetchone()
        if row is None:
            raise FileNotFoundError(room_id)
        data = json.loads(row[0])
        if not isinstance(data, dict):
            raise ValueError(f"Room manifest must be a JSON object: {room_id}")
        return data

    def _import_legacy_json(self) -> None:
        if not os.path.isdir(self._storage_dir):
            return
        for name in sorted(os.listdir(self._storage_dir)):
            if not name.endswith(".json"):
                continue
            room_id = name[:-5]
            if not is_valid_room_id(room_id):
                continue
            if self.exists(room_id):
                continue
            full = os.path.join(self._storage_dir, name)
            try:
                with open(full, "r", encoding="utf-8") as handle:
                    data = json.load(handle)
                if isinstance(data, dict):
                    self.save(room_id, data)
            except (OSError, ValueError):
                continue

    def load_all(self) -> List[Dict[str, Any]]:
        self._import_legacy_json()
        manifests: List[Dict[str, Any]] = []
        with self.db._lock, self.db._connect() as conn:
            rows = conn.execute(
                "SELECT payload_json FROM rooms ORDER BY created_at ASC"
            ).fetchall()
        for (raw_json,) in rows:
            try:
                data = json.loads(raw_json)
            except ValueError:
                continue
            if isinstance(data, dict):
                manifests.append(data)
        return manifests

    def delete(self, room_id: str) -> bool:
        if not is_valid_room_id(room_id):
            raise ValueError(f"Invalid room id: {room_id!r}")
        with self.db._lock, self.db._connect() as conn:
            cur = conn.execute(
                "DELETE FROM rooms WHERE room_id = ?",
                (room_id,),
            )
            deleted = cur.rowcount > 0
            conn.execute(
                "DELETE FROM saves WHERE scope = 'room' AND scope_id = ?",
                (room_id,),
            )
            conn.execute(
                "DELETE FROM chapter_digests WHERE scope = 'room' AND scope_id = ?",
                (room_id,),
            )
        legacy_path = os.path.join(self._storage_dir, f"{room_id}.json")
        try:
            os.remove(legacy_path)
            deleted = True
        except FileNotFoundError:
            pass
        return deleted

    def exists(self, room_id: str) -> bool:
        if not is_valid_room_id(room_id):
            raise ValueError(f"Invalid room id: {room_id!r}")
        with self.db._lock, self.db._connect() as conn:
            row = conn.execute(
                "SELECT 1 FROM rooms WHERE room_id = ? LIMIT 1",
                (room_id,),
            ).fetchone()
        return row is not None


class SQLiteSaveStore:
    """Drop-in replacement for ``GameSaveStore`` backed by SQLite WAL."""

    def __init__(
        self,
        project_root: str,
        *,
        scope: str,
        scope_id: str,
        db: Optional[SQLiteStateDB] = None,
        db_name: str = DEFAULT_DB_NAME,
        legacy_file_name: str = "",
    ) -> None:
        self._root = os.path.abspath(project_root)
        self.scope = str(scope)
        self.scope_id = str(scope_id)
        self.db = db or SQLiteStateDB(os.path.join(self._root, db_name))
        self.file_path = (
            os.path.join(self._root, legacy_file_name)
            if legacy_file_name
            else os.path.join(self._root, db_name)
        )
        self._legacy_imported = False

    def _maybe_import_legacy(self) -> None:
        if self._legacy_imported:
            return
        self._legacy_imported = True
        if not self.file_path or self.file_path == self.db.db_path:
            return
        if not os.path.isfile(self.file_path):
            return
        try:
            with open(self.file_path, "r", encoding="utf-8") as handle:
                raw = json.load(handle)
        except (OSError, UnicodeDecodeError, ValueError):
            return
        if not isinstance(raw, dict):
            return
        for save_id, snap in raw.items():
            if not isinstance(snap, dict):
                continue
            try:
                self.load(str(save_id))
            except KeyError:
                self.save(
                    snap,
                    name=str(snap.get("name") or "") or None,
                    save_id=str(save_id),
                )

    def save(
        self,
        snapshot: Dict[str, Any],
        name: Optional[str] = None,
        save_id: Optional[str] = None,
    ) -> str:
        self._maybe_import_legacy()
        if save_id is None:
            save_id = uuid.uuid4().hex
        now = time.time()
        payload = copy.deepcopy(dict(snapshot))
        payload["version"] = SAVE_VERSION
        payload["save_id"] = save_id
        payload["name"] = (
            name
            or payload.get("name")
            or f"对局-{time.strftime('%Y-%m-%d %H:%M:%S')}"
        )
        payload["saved_at"] = float(payload.get("saved_at") or now)
        if name is not None:
            payload["saved_at"] = now
        serialized = json.dumps(payload, ensure_ascii=False)
        with self.db._lock, self.db._connect() as conn:
            conn.execute(
                """
                INSERT INTO saves (scope, scope_id, save_id, name, saved_at, payload_json)
                VALUES (?, ?, ?, ?, ?, ?)
                ON CONFLICT(scope, scope_id, save_id) DO UPDATE SET
                    name = excluded.name,
                    saved_at = excluded.saved_at,
                    payload_json = excluded.payload_json
                """,
                (
                    self.scope,
                    self.scope_id,
                    str(save_id),
                    str(payload["name"]),
                    float(payload["saved_at"]),
                    serialized,
                ),
            )
        return str(save_id)

    def load(self, save_id: str) -> Dict[str, Any]:
        self._maybe_import_legacy()
        with self.db._lock, self.db._connect() as conn:
            row = conn.execute(
                """
                SELECT payload_json FROM saves
                WHERE scope = ? AND scope_id = ? AND save_id = ?
                LIMIT 1
                """,
                (self.scope, self.scope_id, str(save_id)),
            ).fetchone()
        if row is None:
            raise KeyError(f"Save '{save_id}' not found")
        raw = json.loads(row[0])
        return _normalize_loaded_snapshot(raw)

    def delete(self, save_id: str) -> Dict[str, Any]:
        self._maybe_import_legacy()
        snap = self.load(save_id)
        with self.db._lock, self.db._connect() as conn:
            conn.execute(
                """
                DELETE FROM saves
                WHERE scope = ? AND scope_id = ? AND save_id = ?
                """,
                (self.scope, self.scope_id, str(save_id)),
            )
        return snap

    def list_saves(self) -> List[Tuple[str, str, float]]:
        self._maybe_import_legacy()
        with self.db._lock, self.db._connect() as conn:
            rows = conn.execute(
                """
                SELECT save_id, name, saved_at FROM saves
                WHERE scope = ? AND scope_id = ?
                ORDER BY saved_at DESC
                """,
                (self.scope, self.scope_id),
            ).fetchall()
        return [(str(sid), str(name), float(ts)) for sid, name, ts in rows]

    def delete_scope(self) -> None:
        with self.db._lock, self.db._connect() as conn:
            conn.execute(
                "DELETE FROM saves WHERE scope = ? AND scope_id = ?",
                (self.scope, self.scope_id),
            )
        if self.file_path and self.file_path != self.db.db_path:
            try:
                os.remove(self.file_path)
            except FileNotFoundError:
                pass
