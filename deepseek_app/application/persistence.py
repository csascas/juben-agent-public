"""Application service for game save snapshots and state restoration."""
import copy
import time
from dataclasses import dataclass, field
from typing import Any, Dict, List, Mapping, Optional, Tuple

from juben_killer.game_save import GameSaveStore, serialize_game_state
from juben_killer.game_state import ChatMessage, GameState


ChapterAnchors = List[Tuple[int, Dict[str, Any]]]
PlayerChapterAnchors = Dict[int, ChapterAnchors]


@dataclass(frozen=True)
class RestoredGameState:
    """State plus the agent metadata needed to rebuild host/player agents."""

    script_root: str
    name: str
    host_last_injected_act: int = -1
    player_last_injected_act: Dict[int, int] = field(default_factory=dict)
    host_chapter_anchors: ChapterAnchors = field(default_factory=list)
    player_chapter_anchors: PlayerChapterAnchors = field(default_factory=dict)
    host_history: List[Dict[str, str]] = field(default_factory=list)
    discuss_history: List[Dict[str, str]] = field(default_factory=list)
    context_compaction: Dict[str, Any] = field(default_factory=dict)


class GamePersistenceService:
    """Persist and restore game snapshots without depending on the UI."""

    def __init__(self, store: GameSaveStore, state: GameState) -> None:
        self._store = store
        self._state = state

    def list_saves(self):
        return self._store.list_saves()

    def delete(self, save_id: str) -> Dict[str, Any]:
        return self._store.delete(save_id)

    def build_snapshot(
        self,
        script_root: str,
        host_agent,
        ai_player_agents: Mapping[int, Any],
        name: Optional[str] = None,
        context_compaction: Optional[Dict[str, Any]] = None,
    ) -> Dict[str, Any]:
        """Serialize the current state into a snapshot dict **without** storing it.

        Used both by ``save_snapshot`` (which then persists it as a save point)
        and by the session registry (which mirrors it into the session manifest
        so the whole session survives a restart).
        """
        host_last_injected_act = int(
            getattr(host_agent, "_last_injected_act", -1)
        )
        player_last_injected_act = {
            int(pid): int(getattr(agent, "_last_injected_act", -1))
            for pid, agent in ai_player_agents.items()
        }
        host_chapter_anchors = list(
            getattr(host_agent, "_chapter_anchors", []) or []
        )
        player_chapter_anchors = {
            int(pid): list(getattr(agent, "_chapter_anchors", []) or [])
            for pid, agent in ai_player_agents.items()
        }

        return serialize_game_state(
            self._state,
            host_history=[],
            discuss_history=[],
            script_root=script_root,
            name=name,
            host_last_injected_act=host_last_injected_act,
            player_last_injected_act=player_last_injected_act,
            host_chapter_anchors=host_chapter_anchors,
            player_chapter_anchors=player_chapter_anchors,
            context_compaction=context_compaction,
        )

    def save_snapshot(
        self,
        script_root: str,
        host_agent,
        ai_player_agents: Mapping[int, Any],
        name: Optional[str] = None,
        context_compaction: Optional[Dict[str, Any]] = None,
    ) -> Tuple[str, Dict[str, Any]]:
        """Serialize the current state and persist a new save."""
        snapshot = self.build_snapshot(
            script_root=script_root,
            host_agent=host_agent,
            ai_player_agents=ai_player_agents,
            context_compaction=context_compaction,
            name=name,
        )
        save_id = self._store.save(snapshot, name=name)
        return save_id, self._store.load(save_id)

    def load_snapshot(self, save_id: str) -> Dict[str, Any]:
        return self._store.load(save_id)

    def restore_state(self, snapshot: Mapping[str, Any]) -> RestoredGameState:
        """Restore the session state and return agent chapter metadata."""
        self._state.reset()
        with self._state.lock:
            # JSON 往返会把 int 键变成字符串，这里统一转回 int，否则
            # ``state.player_names.get(pid)`` 会全部落空、AI 玩家丢名字。
            self._state.player_names = {
                int(pid): str(name)
                for pid, name in (snapshot.get("player_names") or {}).items()
            }
            self._state.human_player_id = snapshot.get("human_player_id")
            self._state.ai_player_ids = list(snapshot.get("ai_player_ids", []))
            self._state.current_act = snapshot.get("current_act", -1)
            self._state.host_messages = [
                ChatMessage(
                    role=message["role"],
                    content=message["content"],
                    timestamp=message.get("timestamp", time.time()),
                    message_id=str(message.get("message_id") or ""),
                    sender_username=str(
                        message.get("sender_username") or ""
                    ),
                )
                for message in snapshot.get("host_messages", [])
            ]
            self._state.discuss_messages = [
                ChatMessage(
                    role=message["role"],
                    content=message["content"],
                    timestamp=message.get("timestamp", time.time()),
                    message_id=str(message.get("message_id") or ""),
                    sender_username=str(
                        message.get("sender_username") or ""
                    ),
                    act=int(message.get("act", -1)),
                    kind=str(
                        message.get("kind")
                        or ("system" if message.get("role") == "system" else "speech")
                    ),
                    visibility=str(message.get("visibility") or "public"),
                )
                for message in snapshot.get("discuss_messages", [])
            ]
        self._state.restore_notes(snapshot.get("notes", []) or [])
        self._state.restore_relation_board(snapshot.get("relation_board"))
        if hasattr(self._state, "restore_relation_suggestions"):
            self._state.restore_relation_suggestions(
                snapshot.get("relation_board_suggestions", []) or []
            )
        if hasattr(self._state, "restore_ai_notebooks"):
            self._state.restore_ai_notebooks(
                snapshot.get("ai_notebooks", {}) or {}
            )
        if hasattr(self._state, "restore_chapter_digests"):
            self._state.restore_chapter_digests(
                snapshot.get("chapter_digests", {}) or {}
            )
        if hasattr(self._state, "restore_ai_personas"):
            self._state.restore_ai_personas(
                snapshot.get("ai_personas", {}) or {}
            )
        with self._state.lock:
            raw_hint = snapshot.get("hint_level", 0)
            try:
                self._state.hint_level = max(0, min(3, int(raw_hint or 0)))
            except (TypeError, ValueError):
                self._state.hint_level = 0

        host_anchors_raw = snapshot.get("host_chapter_anchors", []) or []
        player_anchors_raw = snapshot.get("player_chapter_anchors", {}) or {}
        context_compaction_raw = snapshot.get("context_compaction")
        context_compaction = (
            copy.deepcopy(dict(context_compaction_raw))
            if isinstance(context_compaction_raw, Mapping)
            else {}
        )
        return RestoredGameState(
            script_root=str(snapshot.get("script_root", "juben")),
            name=str(snapshot.get("name") or ""),
            host_last_injected_act=int(
                snapshot.get("host_last_injected_act", -1)
            ),
            player_last_injected_act={
                int(pid): int(act)
                for pid, act in (
                    snapshot.get("player_last_injected_act", {}) or {}
                ).items()
            },
            host_chapter_anchors=[
                (int(anchor), chapter)
                for anchor, chapter in host_anchors_raw
            ],
            player_chapter_anchors={
                int(pid): [
                    (int(anchor), chapter)
                    for anchor, chapter in chapter_list
                ]
                for pid, chapter_list in player_anchors_raw.items()
            },
            host_history=list(snapshot.get("host_history", []) or []),
            discuss_history=list(snapshot.get("discuss_history", []) or []),
            context_compaction=context_compaction,
        )
