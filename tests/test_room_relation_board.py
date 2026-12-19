"""Tests for account-private relation boards in multiplayer rooms."""
import json
import os
import tempfile
import unittest

from fastapi.testclient import TestClient

from deepseek_app.api.app import create_app
from deepseek_app.api.auth import AuthManager
from deepseek_app.api.registry import SessionRegistry
from deepseek_app.application.room_service import RoomManager
from deepseek_app.application.session import GameSessionFactory


PROJECT_ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))

AUTH_CONFIG = {
    "sessions": {
        "idle_minutes": 120,
        "absolute_hours": 12,
    },
    "login": {
        "max_failures": 5,
        "window_minutes": 15,
    },
    "users": {
        "alice": {"password": "alice-secret", "role": "user"},
        "bob": {"password": "bob-secret", "role": "user"},
        "carol": {"password": "carol-secret", "role": "user"},
        "admin": {"password": "admin-secret", "role": "admin"},
    },
}


def _node(
    node_id: str,
    *,
    label: str = "人物",
    aliases=None,
):
    return {
        "id": node_id,
        "player_id": None,
        "label": label,
        "aliases": list(aliases or []),
        "note": "",
        "position": {"x": 0.0, "y": 0.0},
    }


def _edge(
    edge_id: str,
    source_id: str,
    target_id: str,
):
    return {
        "id": edge_id,
        "source_id": source_id,
        "target_id": target_id,
        "label": "关系",
        "category": "other",
        "direction": "unknown",
        "certainty": "guess",
        "status": "unknown",
        "evidence": "",
        "note": "",
    }


class RoomRelationBoardApiTests(unittest.TestCase):
    def _build_app(self, tmp):
        auth_path = os.path.join(tmp, "auth.json")
        with open(auth_path, "w", encoding="utf-8") as handle:
            json.dump(AUTH_CONFIG, handle, ensure_ascii=False)

        auth = AuthManager.from_file(auth_path)
        registry = SessionRegistry(
            GameSessionFactory(PROJECT_ROOT),
            tmp,
            client=None,
            config={},
        )
        room_manager = RoomManager(
            PROJECT_ROOT,
            GameSessionFactory(PROJECT_ROOT),
            storage_root=tmp,
            client=None,
            config={},
        )
        app = create_app(
            PROJECT_ROOT,
            registry=registry,
            room_manager=room_manager,
            client=None,
            config={},
            auth=auth,
        )
        return app, room_manager

    @staticmethod
    def _login(client, username):
        response = client.post(
            "/api/v1/auth/login",
            json={
                "username": username,
                "password": AUTH_CONFIG["users"][username]["password"],
            },
        )
        if response.status_code != 200:
            raise AssertionError(response.text)

    @staticmethod
    def _create_room(client) -> str:
        created = client.post("/api/v1/rooms", json={})
        if created.status_code != 201:
            raise AssertionError(created.text)
        return created.json()["room_id"]

    @staticmethod
    def _join_room(client, owner, room_id):
        invitation = owner.post(
            f"/api/v1/rooms/{room_id}/invitations"
        )
        if invitation.status_code != 201:
            raise AssertionError(invitation.text)
        joined = client.post(
            "/api/v1/rooms/join",
            json={"code": invitation.json()["code"]},
        )
        if joined.status_code != 200:
            raise AssertionError(joined.text)

    def test_boards_are_private_and_start_empty(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            app, _manager = self._build_app(tmp)
            with (
                TestClient(app) as alice,
                TestClient(app) as bob,
            ):
                self._login(alice, "alice")
                self._login(bob, "bob")
                room_id = self._create_room(alice)
                self._join_room(bob, alice, room_id)
                path = f"/api/v1/rooms/{room_id}/relation-board"
                last_seq = alice.get(
                    f"/api/v1/rooms/{room_id}"
                ).json()["last_seq"]

                self.assertEqual(
                    alice.get(path).json(),
                    {
                        "room_id": room_id,
                        "revision": 0,
                        "nodes": [],
                        "edges": [],
                    },
                )
                self.assertEqual(
                    bob.get(path).json(),
                    {
                        "room_id": room_id,
                        "revision": 0,
                        "nodes": [],
                        "edges": [],
                    },
                )

                alice_board = alice.put(
                    path,
                    json={
                        "expected_revision": 0,
                        "nodes": [_node("alice-node", label="爱丽丝")],
                        "edges": [],
                    },
                )
                bob_board = bob.put(
                    path,
                    json={
                        "expected_revision": 0,
                        "nodes": [_node("bob-node", label="鲍勃")],
                        "edges": [],
                    },
                )
                self.assertEqual(alice_board.status_code, 200, alice_board.text)
                self.assertEqual(bob_board.status_code, 200, bob_board.text)
                self.assertEqual(alice_board.json()["revision"], 1)
                self.assertEqual(bob_board.json()["revision"], 1)
                self.assertEqual(
                    alice.get(path).json()["nodes"][0]["id"],
                    "alice-node",
                )
                self.assertEqual(
                    bob.get(path).json()["nodes"][0]["id"],
                    "bob-node",
                )
                self.assertEqual(
                    alice.get(f"/api/v1/rooms/{room_id}").json()["last_seq"],
                    last_seq,
                )

    def test_revision_conflict_blocks_overwrite(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            app, _manager = self._build_app(tmp)
            with TestClient(app) as alice:
                self._login(alice, "alice")
                room_id = self._create_room(alice)
                path = f"/api/v1/rooms/{room_id}/relation-board"

                first = alice.put(
                    path,
                    json={
                        "expected_revision": 0,
                        "nodes": [_node("alice")],
                        "edges": [],
                    },
                )
                self.assertEqual(first.status_code, 200, first.text)
                conflict = alice.put(
                    path,
                    json={
                        "expected_revision": 0,
                        "nodes": [_node("overwrite")],
                        "edges": [],
                    },
                )
                self.assertEqual(conflict.status_code, 409, conflict.text)
                self.assertEqual(
                    conflict.json()["error"]["code"],
                    "relation_board_revision_conflict",
                )
                self.assertEqual(
                    alice.get(path).json()["nodes"][0]["id"],
                    "alice",
                )

    def test_restart_restores_boards_by_account(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            app, _manager = self._build_app(tmp)
            with (
                TestClient(app) as alice,
                TestClient(app) as bob,
            ):
                self._login(alice, "alice")
                self._login(bob, "bob")
                room_id = self._create_room(alice)
                self._join_room(bob, alice, room_id)
                path = f"/api/v1/rooms/{room_id}/relation-board"

                self.assertEqual(
                    alice.put(
                        path,
                        json={
                            "expected_revision": 0,
                            "nodes": [_node("alice-node", label="爱丽丝")],
                            "edges": [],
                        },
                    ).status_code,
                    200,
                )
                self.assertEqual(
                    bob.put(
                        path,
                        json={
                            "expected_revision": 0,
                            "nodes": [_node("bob-node", label="鲍勃")],
                            "edges": [],
                        },
                    ).status_code,
                    200,
                )

            restarted_app, _restarted_manager = self._build_app(tmp)
            with (
                TestClient(restarted_app) as alice,
                TestClient(restarted_app) as bob,
            ):
                self._login(alice, "alice")
                self._login(bob, "bob")
                path = f"/api/v1/rooms/{room_id}/relation-board"
                self.assertEqual(
                    alice.get(path).json()["nodes"][0]["id"],
                    "alice-node",
                )
                self.assertEqual(
                    bob.get(path).json()["nodes"][0]["id"],
                    "bob-node",
                )

    def test_old_manifest_without_relation_boards_restores_empty(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            app, manager = self._build_app(tmp)
            with TestClient(app) as alice:
                self._login(alice, "alice")
                room_id = self._create_room(alice)

            # 模拟旧版清单（去掉 relation_boards 字段并写回底层存储）
            manifest = manager._store.load(room_id)
            self.assertIsNotNone(manifest)
            assert manifest is not None
            manifest.pop("relation_boards", None)
            manager._store.save(room_id, manifest)

            restarted_app, _restarted_manager = self._build_app(tmp)
            with TestClient(restarted_app) as alice:
                self._login(alice, "alice")
                board = alice.get(
                    f"/api/v1/rooms/{room_id}/relation-board"
                )
                self.assertEqual(board.status_code, 200, board.text)
                self.assertEqual(
                    board.json(),
                    {
                        "room_id": room_id,
                        "revision": 0,
                        "nodes": [],
                        "edges": [],
                    },
                )

    def test_invalid_board_and_limits_return_fixed_400(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            app, _manager = self._build_app(tmp)
            with TestClient(app) as alice:
                self._login(alice, "alice")
                room_id = self._create_room(alice)
                path = f"/api/v1/rooms/{room_id}/relation-board"
                node = _node("alice")

                invalid_boards = [
                    {
                        "expected_revision": 0,
                        "nodes": [node],
                        "edges": [_edge("missing", "alice", "missing")],
                    },
                    {
                        "expected_revision": 0,
                        "nodes": [
                            _node(f"node-{index}")
                            for index in range(51)
                        ],
                        "edges": [],
                    },
                ]
                for payload in invalid_boards:
                    with self.subTest(payload=payload):
                        response = alice.put(path, json=payload)
                        self.assertEqual(response.status_code, 400, response.text)
                        self.assertEqual(
                            response.json()["error"]["code"],
                            "invalid_relation_board",
                        )

                normalized = alice.put(
                    path,
                    json={
                        "expected_revision": 0,
                        "nodes": [_node("alice", aliases=["", "  "])],
                        "edges": [],
                    },
                )
                self.assertEqual(normalized.status_code, 200, normalized.text)
                self.assertEqual(
                    normalized.json()["nodes"][0]["aliases"],
                    [],
                )

    def test_non_member_and_admin_cannot_read_private_board(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            app, _manager = self._build_app(tmp)
            with (
                TestClient(app) as alice,
                TestClient(app) as carol,
                TestClient(app) as admin,
            ):
                self._login(alice, "alice")
                self._login(carol, "carol")
                self._login(admin, "admin")
                room_id = self._create_room(alice)
                path = f"/api/v1/rooms/{room_id}/relation-board"

                for client in (carol, admin):
                    with self.subTest(username=client):
                        hidden = client.get(path)
                        self.assertEqual(hidden.status_code, 404, hidden.text)
                        self.assertEqual(
                            hidden.json()["error"]["code"],
                            "room_not_found",
                        )
                        blocked = client.put(
                            path,
                            json={
                                "expected_revision": 0,
                                "nodes": [],
                                "edges": [],
                            },
                        )
                        self.assertEqual(blocked.status_code, 404, blocked.text)

    def test_shared_room_save_does_not_replace_private_board(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            app, _manager = self._build_app(tmp)
            with TestClient(app) as alice:
                self._login(alice, "alice")
                room_id = self._create_room(alice)
                path = f"/api/v1/rooms/{room_id}/relation-board"
                self.assertEqual(
                    alice.patch(
                        f"/api/v1/rooms/{room_id}/members/me",
                        json={"role": 1},
                    ).status_code,
                    200,
                )
                self.assertEqual(
                    alice.post(f"/api/v1/rooms/{room_id}/start").status_code,
                    200,
                )
                self.assertEqual(
                    alice.put(
                        path,
                        json={
                            "expected_revision": 0,
                            "nodes": [_node("before-save")],
                            "edges": [],
                        },
                    ).status_code,
                    200,
                )
                saved = alice.post(
                    f"/api/v1/rooms/{room_id}/saves",
                    json={"name": "shared-room-save"},
                )
                self.assertEqual(saved.status_code, 201, saved.text)
                self.assertEqual(
                    alice.put(
                        path,
                        json={
                            "expected_revision": 1,
                            "nodes": [_node("after-save")],
                            "edges": [],
                        },
                    ).status_code,
                    200,
                )
                loaded = alice.post(
                    (
                        f"/api/v1/rooms/{room_id}/saves/"
                        f"{saved.json()['save_id']}/load"
                    ),
                    json={},
                )
                self.assertEqual(loaded.status_code, 200, loaded.text)
                board = alice.get(path).json()
                self.assertEqual(board["revision"], 2)
                self.assertEqual(board["nodes"][0]["id"], "after-save")


if __name__ == "__main__":
    unittest.main()
