"""Application service for player notes."""
from typing import Any, Dict, List, Optional

from juben_killer.game_state import GameState


class NotesService:
    """UI-independent note use cases backed by :class:`GameState`."""

    def __init__(self, state: GameState) -> None:
        self._state = state

    def snapshot(self) -> List[Dict[str, Any]]:
        """Return the current notes as detached dictionaries."""
        return self._state.notes_snapshot()

    def list(self, query: str = "") -> List[Dict[str, Any]]:
        """Return notes newest-first, optionally filtered by title/content."""
        notes = self._state.notes_snapshot()
        notes.sort(
            key=lambda item: (
                float(item.get("updated_at") or 0.0),
                str(item.get("id") or ""),
            ),
            reverse=True,
        )
        keyword = str(query or "").strip().casefold()
        if not keyword:
            return notes
        return [
            note
            for note in notes
            if keyword in str(note.get("title") or "").casefold()
            or keyword in str(note.get("content") or "").casefold()
        ]

    def get(self, note_id: str) -> Optional[Dict[str, Any]]:
        return self._state.get_note(note_id)

    def create(self, title: str, content: str = "") -> Dict[str, Any]:
        return self._state.create_note(title, content)

    def update(
        self,
        note_id: str,
        title: str,
        content: str,
        expected_revision: Optional[int] = None,
    ) -> Dict[str, Any]:
        return self._state.update_note(
            note_id,
            title=title,
            content=content,
            expected_revision=expected_revision,
        )

    def delete(self, note_id: str) -> bool:
        return self._state.delete_note(note_id)
