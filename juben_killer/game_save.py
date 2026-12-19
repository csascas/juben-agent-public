"""剧本杀对局存档:把整个游戏状态(剧本进度、玩家分配、双区消息历史)序列化到磁盘。

存档数据结构（以原子写入的 UTF-8 JSON 保存在指定存档文件）:
{
    "version": 3,
    "script_root": "juben",
    "current_act": int,
    "human_player_id": Optional[int],
    "ai_player_ids": List[int],
    "player_names": Dict[int, str],
    "host_messages": [ {"role": str, "content": str, "timestamp": float,
                        "message_id": str, "sender_username": str}, ... ],
    "discuss_messages": [ ... ],
    "notes": [ {"id": str, "title": str, "content": str,
                "created_at": float, "updated_at": float, "revision": int}, ... ],
    "relation_board": {
        "revision": int,
        "nodes": [ {"id": str, "player_id": int | None, "label": str,
                    "aliases": [str, ...], "note": str,
                    "position": {"x": float, "y": float}}, ... ],
        "edges": [ {"id": str, "source_id": str, "target_id": str,
                    "label": str, "category": str, "direction": str,
                    "certainty": str, "status": str, "evidence": str,
                    "note": str}, ... ],
    },
    "host_history": [ {"role": str, "content": str}, ... ],   # 主持人区 LLM 对话历史(保留读取但不使用)
    "discuss_history": [ {"role": str, "content": str}, ... ], # 讨论区 LLM 对话历史(保留读取但不使用)
    "host_last_injected_act": int,                          # 主持人已注入到第几章(防止重复/漏掉)
    "player_last_injected_act": { int: int, ... },          # 每个 AI 玩家已注入到第几章
    "name": str,            # 对局名(显示用)
    "saved_at": float,      # 存档时间戳
}
"""
import copy
import json
import os
import tempfile
import threading
import time
import uuid
from typing import Any, Dict, List, Optional, Tuple


SAVE_VERSION = 3


def _normalize_loaded_snapshot(snapshot: Dict[str, Any]) -> Dict[str, Any]:
    """Restore integer player-id dictionary keys after JSON round-trips."""
    normalized = copy.deepcopy(snapshot)
    if isinstance(normalized.get("player_names"), dict):
        normalized["player_names"] = {
            int(pid): str(name)
            for pid, name in normalized["player_names"].items()
            if str(pid).lstrip("-").isdigit()
        }
    if isinstance(normalized.get("player_last_injected_act"), dict):
        normalized["player_last_injected_act"] = {
            int(pid): int(act)
            for pid, act in normalized["player_last_injected_act"].items()
            if str(pid).lstrip("-").isdigit()
        }
    if isinstance(normalized.get("player_chapter_anchors"), dict):
        normalized["player_chapter_anchors"] = {
            int(pid): anchors
            for pid, anchors in normalized["player_chapter_anchors"].items()
            if str(pid).lstrip("-").isdigit()
        }
    if isinstance(normalized.get("ai_notebooks"), dict):
        normalized["ai_notebooks"] = {
            int(pid): str(text)
            for pid, text in normalized["ai_notebooks"].items()
            if str(pid).lstrip("-").isdigit()
        }
    return normalized


class GameSaveStore:
    """对局存档读写、列表、删除（JSON + 原子写，禁用不安全的 pickle 反序列化）。"""

    def __init__(
        self,
        project_root: str,
        file_name: str = "game_saves.bin",
    ) -> None:
        self.file_path = os.path.join(project_root, file_name)
        self._lock = threading.RLock()

    # ==================== I/O ====================

    def _load_all(self) -> Dict[str, Dict[str, Any]]:
        if not os.path.exists(self.file_path):
            return {}
        try:
            with open(self.file_path, "r", encoding="utf-8") as f:
                raw = json.load(f)
        except (OSError, UnicodeDecodeError, ValueError):
            # 损坏或旧版非 JSON 文件时返回空,避免阻塞应用与反序列化风险
            return {}
        if not isinstance(raw, dict):
            return {}
        return {
            str(save_id): _normalize_loaded_snapshot(snap)
            for save_id, snap in raw.items()
            if isinstance(snap, dict)
        }

    def _dump_all(self, data: Dict[str, Dict[str, Any]]) -> None:
        parent = os.path.dirname(self.file_path)
        if parent:
            os.makedirs(parent, exist_ok=True)
        temp_path = ""
        try:
            with tempfile.NamedTemporaryFile(
                mode="w",
                encoding="utf-8",
                dir=parent or None,
                prefix=".save-",
                suffix=".tmp",
                delete=False,
            ) as handle:
                temp_path = handle.name
                json.dump(data, handle, ensure_ascii=False, indent=2)
                handle.flush()
                os.fsync(handle.fileno())
            os.replace(temp_path, self.file_path)
        except BaseException:
            if temp_path:
                try:
                    os.remove(temp_path)
                except FileNotFoundError:
                    pass
            raise

    # ==================== CRUD ====================

    def save(self, snapshot: Dict[str, Any], name: Optional[str] = None,
             save_id: Optional[str] = None) -> str:
        """保存对局快照;不指定 save_id 则新建;指定则覆盖。"""
        with self._lock:
            data = self._load_all()
            if save_id is None:
                while True:
                    candidate = uuid.uuid4().hex
                    if candidate not in data:
                        save_id = candidate
                        break

            snapshot = dict(snapshot)
            snapshot["version"] = SAVE_VERSION
            snapshot["save_id"] = save_id
            snapshot["name"] = name or snapshot.get("name") or f"对局-{time.strftime('%Y-%m-%d %H:%M:%S')}"
            snapshot["saved_at"] = time.time()

            data[save_id] = snapshot
            self._dump_all(data)
            return save_id

    def load(self, save_id: str) -> Dict[str, Any]:
        with self._lock:
            data = self._load_all()
            if save_id not in data:
                raise KeyError(f"Save '{save_id}' not found")
            return data[save_id]

    def delete(self, save_id: str) -> Dict[str, Any]:
        with self._lock:
            data = self._load_all()
            if save_id not in data:
                raise KeyError(f"Save '{save_id}' not found")
            snap = data.pop(save_id)
            self._dump_all(data)
            return snap

    def list_saves(self) -> List[Tuple[str, str, float]]:
        """返回 [(save_id, name, saved_at), ...],按保存时间倒序。"""
        with self._lock:
            data = self._load_all()
            items = [(sid, snap.get("name", "(未命名)"), snap.get("saved_at", 0.0))
                     for sid, snap in data.items()]
            items.sort(key=lambda x: x[2], reverse=True)
            return items


def serialize_game_state(state, host_history: List[Dict[str, str]],
                         discuss_history: List[Dict[str, str]],
                         script_root: str = "juben",
                         name: Optional[str] = None,
                         host_last_injected_act: int = -1,
                         player_last_injected_act: Optional[Dict[int, int]] = None,
                         host_chapter_anchors: Optional[List[Tuple[int, Dict[str, Any]]]] = None,
                         player_chapter_anchors: Optional[Dict[int, List[Tuple[int, Dict[str, Any]]]]] = None,
                         context_compaction: Optional[Dict[str, Any]] = None) -> Dict[str, Any]:
    """从游戏状态对象构造一个可被 save() 接受的快照字典。

    host_last_injected_act / player_last_injected_act 用于把「已注入到第几章」
    的状态持久化,确保加载存档后不会重复注入也不会漏掉新章节。

    host_chapter_anchors / player_chapter_anchors 用于把章节锚点列表持久化,
    保证加载后已注入的章节仍按原相对位置出现在 messages 里,不会因 current_act
    不再大于 _last_injected_act 而「消失」。
    """
    return {
        "script_root": script_root,
        "current_act": state.current_act,
        "human_player_id": state.human_player_id,
        "ai_player_ids": list(state.ai_player_ids),
        "player_names": dict(state.player_names),
        "host_messages": [
            {
                "role": m.role,
                "content": m.content,
                "timestamp": m.timestamp,
                "message_id": getattr(m, "message_id", ""),
                "sender_username": getattr(m, "sender_username", ""),
            }
            for m in state.host_messages_snapshot()
        ],
        "discuss_messages": [
            {
                "role": m.role,
                "content": m.content,
                "timestamp": m.timestamp,
                "message_id": getattr(m, "message_id", ""),
                "sender_username": getattr(m, "sender_username", ""),
                "act": int(getattr(m, "act", -1)),
                "kind": str(getattr(m, "kind", "speech") or "speech"),
                "visibility": str(getattr(m, "visibility", "public") or "public"),
            }
            for m in state.discuss_messages_snapshot()
        ],
        "notes": state.notes_snapshot(),
        "relation_board": state.relation_board_snapshot(),
        "relation_board_suggestions": (
            state.relation_suggestions_snapshot()
            if hasattr(state, "relation_suggestions_snapshot")
            else []
        ),
        "ai_notebooks": (
            state.ai_notebooks_snapshot()
            if hasattr(state, "ai_notebooks_snapshot")
            else {}
        ),
        "chapter_digests": (
            state.chapter_digests_snapshot()
            if hasattr(state, "chapter_digests_snapshot")
            else {}
        ),
        "ai_personas": (
            state.ai_personas_snapshot()
            if hasattr(state, "ai_personas_snapshot")
            else {}
        ),
        "hint_level": int(getattr(state, "hint_level", 0) or 0),
        "context_compaction": copy.deepcopy(dict(context_compaction or {})),
        "host_history": list(host_history),
        "discuss_history": list(discuss_history),
        "host_last_injected_act": int(host_last_injected_act),
        "player_last_injected_act": {int(k): int(v) for k, v in (player_last_injected_act or {}).items()},
        "host_chapter_anchors": [list(t) for t in (host_chapter_anchors or [])],
        "player_chapter_anchors": {
            int(pid): [list(t) for t in chap_list]
            for pid, chap_list in (player_chapter_anchors or {}).items()
        },
        "name": name or f"对局-{time.strftime('%Y-%m-%d %H:%M:%S')}",
        "saved_at": time.time(),
    }
