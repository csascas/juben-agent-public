"""JSON manifest persistence for multiplayer rooms."""
from __future__ import annotations

import json
import os
import re
import tempfile
from collections.abc import Mapping
from typing import Any, Dict, List


ROOM_ID_PATTERN = re.compile(r"\A[0-9a-f]{32}\Z")
DEFAULT_DIRECTORY = "api_rooms"


def is_valid_room_id(room_id: object) -> bool:
    """Return whether ``room_id`` is safe to use as a manifest filename."""
    return bool(ROOM_ID_PATTERN.fullmatch(str(room_id or "")))


def _atomic_write_json(path: str, manifest: Mapping[str, Any]) -> None:
    """Write one manifest through a temporary file and atomically replace it."""
    directory = os.path.dirname(path)
    os.makedirs(directory, exist_ok=True)
    temp_path = ""
    try:
        with tempfile.NamedTemporaryFile(
            mode="w",
            encoding="utf-8",
            dir=directory,
            prefix=".room-",
            suffix=".tmp",
            delete=False,
        ) as handle:
            temp_path = handle.name
            json.dump(manifest, handle, ensure_ascii=False, indent=2)
            handle.flush()
            os.fsync(handle.fileno())
        os.replace(temp_path, path)
    except BaseException:
        if temp_path:
            try:
                os.remove(temp_path)
            except FileNotFoundError:
                pass
        raise


class RoomStore:
    """Read and write one JSON room manifest per file."""

    def __init__(
        self,
        project_root: os.PathLike[str] | str,
        directory: os.PathLike[str] | str = DEFAULT_DIRECTORY,
    ) -> None:
        root = os.path.abspath(os.fspath(project_root))
        self._storage_dir = os.path.abspath(
            os.path.join(root, os.fspath(directory))
        )
        os.makedirs(self._storage_dir, exist_ok=True)

    @property
    def storage_dir(self) -> str:
        """Return the manifest directory, creating it if necessary."""
        os.makedirs(self._storage_dir, exist_ok=True)
        return self._storage_dir

    def _path(self, room_id: str) -> str:
        if not is_valid_room_id(room_id):
            raise ValueError(f"Invalid room id: {room_id!r}")
        return os.path.join(self.storage_dir, f"{room_id}.json")

    @staticmethod
    def _read(path: str) -> Dict[str, Any]:
        with open(path, "r", encoding="utf-8") as handle:
            manifest = json.load(handle)
        if not isinstance(manifest, dict):
            raise ValueError(f"Room manifest must be a JSON object: {path}")
        return manifest

    def save(self, room_id: str, manifest: Mapping[str, Any]) -> None:
        """Persist ``manifest`` using an atomic replace."""
        path = self._path(room_id)
        if not isinstance(manifest, Mapping):
            raise TypeError("Room manifest must be a mapping")
        _atomic_write_json(path, dict(manifest))

    def load(self, room_id: str) -> Dict[str, Any]:
        """Load one room manifest.

        Missing rooms raise ``FileNotFoundError``; malformed JSON raises
        ``ValueError``.
        """
        return self._read(self._path(room_id))

    def load_all(self) -> List[Dict[str, Any]]:
        """Load all valid manifests, skipping malformed or invalid files."""
        if not os.path.isdir(self.storage_dir):
            return []

        manifests: List[Dict[str, Any]] = []
        for name in sorted(os.listdir(self.storage_dir)):
            if not name.endswith(".json"):
                continue
            room_id = name[:-5]
            if not is_valid_room_id(room_id):
                continue
            try:
                manifests.append(self._read(os.path.join(self.storage_dir, name)))
            except (OSError, ValueError):
                continue
        return manifests

    def delete(self, room_id: str) -> bool:
        """Delete a room manifest and report whether a file was removed."""
        path = self._path(room_id)
        try:
            os.remove(path)
        except FileNotFoundError:
            return False
        return True

    def exists(self, room_id: str) -> bool:
        """Return whether a room manifest currently exists."""
        return os.path.isfile(self._path(room_id))


__all__ = ["ROOM_ID_PATTERN", "RoomStore", "is_valid_room_id"]
