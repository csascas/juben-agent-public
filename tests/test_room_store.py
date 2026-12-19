"""Tests for multiplayer room manifest persistence."""
import json
import os
import tempfile
import unittest
import uuid
from unittest import mock

from deepseek_app.application.room_store import (
    ROOM_ID_PATTERN,
    RoomStore,
    is_valid_room_id,
)


class RoomStoreTests(unittest.TestCase):
    def test_round_trip_and_storage_dir_creation(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            store = RoomStore(tmp)
            room_id = uuid.uuid4().hex
            manifest = {
                "room_id": room_id,
                "owner": "alice",
                "players": [{"id": "alice"}, {"id": "bob", "ai": True}],
                "revision": 3,
            }

            store.save(room_id, manifest)

            self.assertTrue(os.path.isdir(store.storage_dir))
            self.assertEqual(store.load(room_id), manifest)
            self.assertEqual(store.load_all(), [manifest])
            self.assertEqual(
                os.listdir(store.storage_dir),
                [f"{room_id}.json"],
            )

    def test_room_id_validation_rejects_path_traversal(self) -> None:
        valid = uuid.uuid4().hex
        self.assertIsNotNone(ROOM_ID_PATTERN.fullmatch(valid))
        self.assertTrue(is_valid_room_id(valid))
        self.assertTrue(is_valid_room_id(valid.upper().lower()))

        invalid_ids = [
            "",
            valid.upper(),
            valid[:-1],
            f"{valid}0",
            "../" + valid,
            f"{valid}/child",
            "g" * 32,
        ]
        for room_id in invalid_ids:
            with self.subTest(room_id=room_id):
                self.assertFalse(is_valid_room_id(room_id))
                with self.assertRaises(ValueError):
                    RoomStore(tempfile.gettempdir()).load(room_id)

    def test_delete_and_exists(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            store = RoomStore(tmp)
            room_id = uuid.uuid4().hex

            self.assertFalse(store.exists(room_id))
            self.assertFalse(store.delete(room_id))

            store.save(room_id, {"state": "waiting"})
            self.assertTrue(store.exists(room_id))
            self.assertTrue(store.delete(room_id))
            self.assertFalse(store.exists(room_id))
            self.assertFalse(store.delete(room_id))

    def test_load_all_skips_malformed_and_invalid_files(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            store = RoomStore(tmp)
            valid_id = uuid.uuid4().hex
            non_object_id = uuid.uuid4().hex
            store.save(valid_id, {"state": "active"})

            malformed_id = uuid.uuid4().hex
            with open(
                os.path.join(store.storage_dir, f"{malformed_id}.json"),
                "w",
                encoding="utf-8",
            ) as handle:
                handle.write("{not valid json")
            with open(
                os.path.join(store.storage_dir, f"{non_object_id}.json"),
                "w",
                encoding="utf-8",
            ) as handle:
                json.dump(["not", "a", "manifest"], handle)
            with open(
                os.path.join(store.storage_dir, "not-a-room.json"),
                "w",
                encoding="utf-8",
            ) as handle:
                json.dump({"state": "ignored"}, handle)

            self.assertEqual(store.load_all(), [{"state": "active"}])
            with self.assertRaises(ValueError):
                store.load(malformed_id)
            with self.assertRaises(ValueError):
                store.load(non_object_id)
            with self.assertRaises(ValueError):
                store.load("not-a-room")

    def test_atomic_save_preserves_previous_manifest_on_serialization_error(
        self,
    ) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            store = RoomStore(tmp)
            room_id = uuid.uuid4().hex
            store.save(room_id, {"revision": 1})

            with mock.patch(
                "deepseek_app.application.room_store.os.replace",
                wraps=os.replace,
            ) as atomic_replace:
                store.save(room_id, {"revision": 2})

            atomic_replace.assert_called_once()
            self.assertEqual(store.load(room_id), {"revision": 2})
            with self.assertRaises(TypeError):
                store.save(room_id, {"revision": {3}})
            self.assertEqual(store.load(room_id), {"revision": 2})
            self.assertEqual(
                os.listdir(store.storage_dir),
                [f"{room_id}.json"],
            )


if __name__ == "__main__":
    unittest.main()
