"""End-to-end API tests for multiplayer rooms."""
import io
import json
import os
import tempfile
import unittest
from types import SimpleNamespace

from fastapi.testclient import TestClient
from PIL import Image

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
    },
}


class _StubAgent:
    def __init__(self, reply: str) -> None:
        self.reply = reply

    def stream_chat(self, *, on_token, **_kwargs):
        on_token(self.reply)
        return {"reply": self.reply}


class _CompactionAgent(_StubAgent):
    """压缩所需的最小 Agent 桩：提供 config 与 build_messages。"""

    def __init__(self, reply: str = "host reply") -> None:
        super().__init__(reply)
        self.config = {"model": "fake-model", "max_tokens": 512}

    def build_messages(self, history, _current_act, **_kwargs):
        return [{"role": "system", "content": "system"}, *history]


class _FakeCompactionClient:
    def __init__(self) -> None:
        self.calls = []
        self.chat = SimpleNamespace(
            completions=SimpleNamespace(create=self._create),
        )

    def _create(self, **kwargs):
        self.calls.append(kwargs)
        return SimpleNamespace(
            choices=[
                SimpleNamespace(
                    message=SimpleNamespace(content="压缩摘要"),
                    finish_reason="stop",
                )
            ],
            usage=SimpleNamespace(prompt_tokens=1, completion_tokens=1),
        )


class RoomApiTests(unittest.TestCase):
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
        password = AUTH_CONFIG["users"][username]["password"]
        response = client.post(
            "/api/v1/auth/login",
            json={"username": username, "password": password},
        )
        if response.status_code != 200:
            raise AssertionError(response.text)

    def test_room_membership_roles_notes_and_clue_isolation(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            app, manager = self._build_app(tmp)
            with (
                TestClient(app) as alice,
                TestClient(app) as bob,
            ):
                self._login(alice, "alice")
                self._login(bob, "bob")

                created = alice.post(
                    "/api/v1/rooms",
                    json={"script_root": "juben"},
                )
                self.assertEqual(created.status_code, 201, created.text)
                room_id = created.json()["room_id"]
                self.assertEqual(created.json()["owner_id"], "alice")

                hidden = bob.get(f"/api/v1/rooms/{room_id}")
                self.assertEqual(hidden.status_code, 404)
                self.assertEqual(
                    hidden.json()["error"]["code"],
                    "room_not_found",
                )

                invitation = alice.post(
                    f"/api/v1/rooms/{room_id}/invitations"
                )
                self.assertEqual(invitation.status_code, 201, invitation.text)
                code = invitation.json()["code"]

                joined = bob.post(
                    "/api/v1/rooms/join",
                    json={"code": code},
                )
                self.assertEqual(joined.status_code, 200, joined.text)
                self.assertEqual(joined.json()["member_count"], 2)

                reused = bob.post(
                    "/api/v1/rooms/join",
                    json={"code": code},
                )
                self.assertEqual(reused.status_code, 404)

                alice_role = alice.patch(
                    f"/api/v1/rooms/{room_id}/members/me",
                    json={"role": 1, "ready": True},
                )
                self.assertEqual(alice_role.status_code, 200, alice_role.text)
                self.assertEqual(alice_role.json()["role"], 1)

                bob_conflict = bob.patch(
                    f"/api/v1/rooms/{room_id}/members/me",
                    json={"role": 1},
                )
                self.assertEqual(bob_conflict.status_code, 409)
                self.assertEqual(
                    bob_conflict.json()["error"]["code"],
                    "role_already_taken",
                )

                bob_role = bob.patch(
                    f"/api/v1/rooms/{room_id}/members/me",
                    json={"role": 2, "ready": True},
                )
                self.assertEqual(bob_role.status_code, 200, bob_role.text)

                alice_note = alice.post(
                    f"/api/v1/rooms/{room_id}/notes",
                    json={"title": "Alice", "content": "private-a"},
                )
                self.assertEqual(alice_note.status_code, 201, alice_note.text)
                bob_note = bob.post(
                    f"/api/v1/rooms/{room_id}/notes",
                    json={"title": "Bob", "content": "private-b"},
                )
                self.assertEqual(bob_note.status_code, 201, bob_note.text)

                self.assertEqual(
                    [note["title"] for note in alice.get(
                        f"/api/v1/rooms/{room_id}/notes"
                    ).json()],
                    ["Alice"],
                )
                self.assertEqual(
                    [note["title"] for note in bob.get(
                        f"/api/v1/rooms/{room_id}/notes"
                    ).json()],
                    ["Bob"],
                )
                hidden_note = bob.get(
                    (
                        f"/api/v1/rooms/{room_id}/notes/"
                        f"{alice_note.json()['id']}"
                    )
                )
                self.assertEqual(hidden_note.status_code, 404)

                forbidden_start = bob.post(
                    f"/api/v1/rooms/{room_id}/start"
                )
                self.assertEqual(forbidden_start.status_code, 403)
                self.assertEqual(
                    forbidden_start.json()["error"]["code"],
                    "room_owner_required",
                )

                started = alice.post(f"/api/v1/rooms/{room_id}/start")
                self.assertEqual(started.status_code, 200, started.text)
                self.assertEqual(started.json()["status"], "active")
                self.assertEqual(
                    started.json()["ai_player_ids"],
                    [3, 4, 5, 6],
                )

                alice_clue = alice.get(
                    f"/api/v1/rooms/{room_id}/clues/0"
                )
                bob_clue = bob.get(
                    f"/api/v1/rooms/{room_id}/clues/0"
                )
                self.assertEqual(alice_clue.status_code, 200)
                self.assertEqual(bob_clue.status_code, 200)
                self.assertEqual(alice_clue.json()["role"], 1)
                self.assertEqual(bob_clue.json()["role"], 2)
                self.assertNotEqual(
                    alice_clue.json()["content"],
                    bob_clue.json()["content"],
                )
                first_image = alice_clue.json()["images"][0]
                preview = alice.get(f"{first_image['url']}?variant=preview")
                self.assertEqual(preview.status_code, 200)
                self.assertEqual(preview.headers["content-type"], "image/webp")
                with Image.open(io.BytesIO(preview.content)) as image:
                    self.assertLessEqual(image.width, 1920)
                    self.assertLessEqual(image.height, 1080)
                self.assertEqual(
                    alice.get(
                        f"/api/v1/rooms/{room_id}/clues/1"
                    ).status_code,
                    403,
                )

                # Room manifests retain the same private data and roles.
                self.assertIn(room_id, manager._rooms)

    def test_messages_turns_deduplication_and_host_permissions(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            app, manager = self._build_app(tmp)
            with (
                TestClient(app) as alice,
                TestClient(app) as bob,
            ):
                self._login(alice, "alice")
                self._login(bob, "bob")
                room_id = alice.post("/api/v1/rooms", json={}).json()[
                    "room_id"
                ]
                code = alice.post(
                    f"/api/v1/rooms/{room_id}/invitations"
                ).json()["code"]
                bob.post("/api/v1/rooms/join", json={"code": code})

                alice.patch(
                    f"/api/v1/rooms/{room_id}/members/me",
                    json={"role": 1},
                )
                bob.patch(
                    f"/api/v1/rooms/{room_id}/members/me",
                    json={"role": 2},
                )
                alice.post(f"/api/v1/rooms/{room_id}/start")

                record = manager._rooms[room_id]
                record.service.host_agent = _StubAgent("host reply")
                record.service.ai_player_agents = {
                    pid: _StubAgent(f"ai {pid}")
                    for pid in record.service.state.ai_player_ids
                }

                first = alice.post(
                    f"/api/v1/rooms/{room_id}/messages",
                    json={
                        "message": "hello room",
                        "client_message_id": "alice-1",
                    },
                )
                self.assertEqual(first.status_code, 201, first.text)
                self.assertFalse(first.json()["duplicate"])
                message_id = first.json()["message"]["id"]

                duplicate = alice.post(
                    f"/api/v1/rooms/{room_id}/messages",
                    json={
                        "message": "hello room",
                        "client_message_id": "alice-1",
                    },
                )
                self.assertEqual(duplicate.status_code, 201)
                self.assertTrue(duplicate.json()["duplicate"])
                self.assertEqual(
                    duplicate.json()["message"]["id"],
                    message_id,
                )

                bob_state = bob.get(f"/api/v1/rooms/{room_id}").json()
                self.assertEqual(
                    bob_state["messages"][-1]["content"],
                    "hello room",
                )
                self.assertEqual(
                    bob_state["messages"][-1]["sender_username"],
                    "alice",
                )

                host_turn = bob.post(
                    f"/api/v1/rooms/{room_id}/turns/host",
                    json={
                        "message": "ask host",
                        "client_message_id": "bob-host-1",
                    },
                )
                self.assertEqual(host_turn.status_code, 200, host_turn.text)
                self.assertEqual(host_turn.json()["reply"], "host reply")
                self.assertEqual(
                    host_turn.json()["human_message"]["role"],
                    "player2",
                )
                host_begin_events = [
                    event
                    for event in record.events.replay_after(0)
                    if event.type == "turn.begin"
                    and (event.data or {}).get("actor") == "host"
                ]
                self.assertEqual(len(host_begin_events), 1)
                host_retry = bob.post(
                    f"/api/v1/rooms/{room_id}/turns/host",
                    json={
                        "message": "ask host",
                        "client_message_id": "bob-host-1",
                    },
                )
                self.assertEqual(host_retry.status_code, 200, host_retry.text)
                self.assertEqual(host_retry.json()["reply"], "host reply")
                self.assertEqual(
                    host_retry.json()["message"]["id"],
                    host_turn.json()["message"]["id"],
                )

                ai_turn = bob.post(
                    f"/api/v1/rooms/{room_id}/turns/ai",
                    json={
                        "player_id": 3,
                        "client_message_id": "bob-ai-1",
                    },
                )
                self.assertEqual(ai_turn.status_code, 200, ai_turn.text)
                self.assertEqual(ai_turn.json()["players"], [3])
                self.assertEqual(
                    ai_turn.json()["messages"][0]["role"],
                    "player3",
                )
                ai_retry = bob.post(
                    f"/api/v1/rooms/{room_id}/turns/ai",
                    json={
                        "player_id": 3,
                        "client_message_id": "bob-ai-1",
                    },
                )
                self.assertEqual(ai_retry.status_code, 200, ai_retry.text)
                self.assertEqual(
                    ai_retry.json()["messages"][0]["id"],
                    ai_turn.json()["messages"][0]["id"],
                )

                streamed = bob.post(
                    f"/api/v1/rooms/{room_id}/turns/host/stream",
                    json={"message": "stream question"},
                )
                self.assertEqual(streamed.status_code, 200, streamed.text)
                events = [
                    json.loads(line[len("data: "):])
                    for line in streamed.text.splitlines()
                    if line.startswith("data: ")
                ]
                self.assertIn(
                    "turn.token",
                    [event["type"] for event in events],
                )
                self.assertEqual(events[-1]["type"], "done")
                self.assertEqual(events[-1]["reply"], "host reply")

                self.assertEqual(
                    bob.get(f"/api/v1/rooms/{room_id}/saves").status_code,
                    200,
                )

                saved = bob.post(
                    f"/api/v1/rooms/{room_id}/saves",
                    json={"name": "room-save"},
                )
                self.assertEqual(saved.status_code, 201, saved.text)
                save_id = saved.json()["save_id"]
                loaded = bob.post(
                    f"/api/v1/rooms/{room_id}/saves/{save_id}/load",
                    json={},
                )
                self.assertEqual(loaded.status_code, 200, loaded.text)
                record.service.host_agent = _StubAgent("host reply")
                replay_after_load = bob.post(
                    f"/api/v1/rooms/{room_id}/turns/host",
                    json={
                        "message": "ask host",
                        "client_message_id": "bob-host-1",
                    },
                )
                self.assertEqual(
                    replay_after_load.status_code,
                    200,
                    replay_after_load.text,
                )
                self.assertNotEqual(
                    replay_after_load.json()["message"]["id"],
                    host_turn.json()["message"]["id"],
                )
                removed = bob.delete(
                    f"/api/v1/rooms/{room_id}/saves/{save_id}"
                )
                self.assertEqual(removed.status_code, 200, removed.text)

                not_owner = bob.post(f"/api/v1/rooms/{room_id}/close")
                self.assertEqual(not_owner.status_code, 403)
                closed = alice.post(f"/api/v1/rooms/{room_id}/close")
                self.assertEqual(closed.status_code, 200)
                self.assertEqual(closed.json()["status"], "closed")

    def test_context_compaction_settings_are_owner_only(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            app, _manager = self._build_app(tmp)
            with (
                TestClient(app) as alice,
                TestClient(app) as bob,
            ):
                self._login(alice, "alice")
                self._login(bob, "bob")
                room_id = alice.post(
                    "/api/v1/rooms",
                    json={"script_root": "juben"},
                ).json()["room_id"]
                code = alice.post(
                    f"/api/v1/rooms/{room_id}/invitations"
                ).json()["code"]
                bob.post("/api/v1/rooms/join", json={"code": code})

                status = bob.get(
                    f"/api/v1/rooms/{room_id}/context/compaction"
                )
                self.assertEqual(status.status_code, 200, status.text)
                self.assertEqual(status.json()["auto_compress_token_limit"], 0)

                denied = bob.put(
                    f"/api/v1/rooms/{room_id}/context/compaction",
                    json={"auto_compress_token_limit": 32000},
                )
                self.assertEqual(denied.status_code, 403)
                self.assertEqual(
                    denied.json()["error"]["code"],
                    "room_owner_required",
                )

                updated = alice.put(
                    f"/api/v1/rooms/{room_id}/context/compaction",
                    json={"auto_compress_token_limit": 32000},
                )
                self.assertEqual(updated.status_code, 200, updated.text)
                self.assertEqual(
                    updated.json()["auto_compress_token_limit"],
                    32000,
                )

                denied_restore = bob.post(
                    f"/api/v1/rooms/{room_id}/context/compaction/restore",
                    json={"actor": "host"},
                )
                self.assertEqual(denied_restore.status_code, 403)

                denied_compress = bob.post(
                    f"/api/v1/rooms/{room_id}/context/compaction/compress",
                    json={"scope": "all"},
                )
                self.assertEqual(denied_compress.status_code, 403)

                denied_undo = bob.post(
                    f"/api/v1/rooms/{room_id}/context/compaction/undo",
                    json={"scope": "all"},
                )
                self.assertEqual(denied_undo.status_code, 403)

                missing = alice.post(
                    f"/api/v1/rooms/{room_id}/context/compaction/restore",
                    json={"actor": "host"},
                )
                self.assertEqual(missing.status_code, 409)
                self.assertEqual(
                    missing.json()["error"]["code"],
                    "invalid_actor",
                )

    def test_room_compaction_broadcasts_and_persists_system_notice(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            app, manager = self._build_app(tmp)
            with TestClient(app) as alice:
                self._login(alice, "alice")
                room_id = alice.post(
                    "/api/v1/rooms",
                    json={"script_root": "juben"},
                ).json()["room_id"]
                alice.patch(
                    f"/api/v1/rooms/{room_id}/members/me",
                    json={"role": 1},
                )
                started = alice.post(f"/api/v1/rooms/{room_id}/start")
                self.assertEqual(started.status_code, 200, started.text)

                record = manager._rooms[room_id]
                record.service.client = _FakeCompactionClient()
                record.service.host_agent = _CompactionAgent()

                before = alice.get(f"/api/v1/rooms/{room_id}").json()[
                    "messages"
                ]
                compressed = alice.post(
                    f"/api/v1/rooms/{room_id}/context/compaction/compress",
                    json={"scope": "host"},
                )
                self.assertEqual(compressed.status_code, 200, compressed.text)

                after = alice.get(f"/api/v1/rooms/{room_id}").json()[
                    "messages"
                ]
                self.assertEqual(len(after), len(before) + 1)
                notice = after[-1]
                self.assertEqual(notice["role"], "system")
                self.assertIn("已压缩上下文", notice["content"])
                self.assertTrue(notice["id"])

                # 房间界面由事件流驱动：提示必须同时广播给其他成员
                broadcast = [
                    event.data
                    for event in record.events.replay_after(0)
                    if event.type == "message.created"
                    and isinstance(event.data, dict)
                    and event.data.get("role") == "system"
                ]
                self.assertEqual(len(broadcast), 1)
                self.assertEqual(broadcast[0]["id"], notice["id"])

                # 系统提示只用于展示，不进入 actor 上下文
                self.assertTrue(
                    all(
                        "已压缩上下文" not in item["content"]
                        for item in record.service.build_history("host")
                    )
                )

            restarted_app, _restarted_manager = self._build_app(tmp)
            with TestClient(restarted_app) as alice:
                self._login(alice, "alice")
                restored = alice.get(f"/api/v1/rooms/{room_id}")
                self.assertEqual(restored.status_code, 200, restored.text)
                messages = restored.json()["messages"]
                self.assertEqual(messages[-1]["role"], "system")
                self.assertIn("已压缩上下文", messages[-1]["content"])

    def test_room_slash_statement_is_rejected(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            app, manager = self._build_app(tmp)
            with TestClient(app) as alice:
                self._login(alice, "alice")
                room_id = alice.post(
                    "/api/v1/rooms",
                    json={"script_root": "juben"},
                ).json()["room_id"]
                alice.patch(
                    f"/api/v1/rooms/{room_id}/members/me",
                    json={"role": 1},
                )
                alice.post(f"/api/v1/rooms/{room_id}/start")

                posted = alice.post(
                    f"/api/v1/rooms/{room_id}/messages",
                    json={"message": "/compact"},
                )
                self.assertEqual(posted.status_code, 400)
                self.assertEqual(
                    posted.json()["error"]["code"],
                    "invalid_command",
                )

                turn = alice.post(
                    f"/api/v1/rooms/{room_id}/turns/host",
                    json={"message": "/nope"},
                )
                self.assertEqual(turn.status_code, 400)
                self.assertEqual(
                    turn.json()["error"]["code"],
                    "invalid_command",
                )

                record = manager._rooms[room_id]
                self.assertEqual(
                    record.service.state.discuss_messages_snapshot(),
                    [],
                )

    def test_room_survives_restart_with_events_and_private_notes(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            app, _manager = self._build_app(tmp)
            with TestClient(app) as alice:
                self._login(alice, "alice")
                room_id = alice.post("/api/v1/rooms", json={}).json()[
                    "room_id"
                ]
                alice.patch(
                    f"/api/v1/rooms/{room_id}/members/me",
                    json={"role": 1},
                )
                started = alice.post(f"/api/v1/rooms/{room_id}/start")
                self.assertEqual(started.status_code, 200, started.text)
                created_note = alice.post(
                    f"/api/v1/rooms/{room_id}/notes",
                    json={"title": "persist", "content": "survives"},
                )
                self.assertEqual(created_note.status_code, 201)
                posted = alice.post(
                    f"/api/v1/rooms/{room_id}/messages",
                    json={"message": "before restart"},
                )
                self.assertEqual(posted.status_code, 201, posted.text)
                before = alice.get(f"/api/v1/rooms/{room_id}").json()
                self.assertGreater(before["last_seq"], 0)

            restarted_app, _restarted_manager = self._build_app(tmp)
            with TestClient(restarted_app) as alice:
                self._login(alice, "alice")
                restored = alice.get(f"/api/v1/rooms/{room_id}")
                self.assertEqual(restored.status_code, 200, restored.text)
                self.assertEqual(restored.json()["status"], "active")
                self.assertEqual(
                    restored.json()["role_owners"],
                    {"1": "alice"},
                )
                self.assertEqual(
                    alice.get(
                        f"/api/v1/rooms/{room_id}/notes"
                    ).json()[0]["content"],
                    "survives",
                )
                self.assertEqual(
                    restored.json()["messages"][-1]["content"],
                    "before restart",
                )

    def test_owner_can_delete_room_and_cleanup_persisted_data(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            app, manager = self._build_app(tmp)
            with (
                TestClient(app) as alice,
                TestClient(app) as bob,
            ):
                self._login(alice, "alice")
                self._login(bob, "bob")

                created = alice.post("/api/v1/rooms", json={})
                self.assertEqual(created.status_code, 201, created.text)
                room_id = created.json()["room_id"]

                invitation = alice.post(
                    f"/api/v1/rooms/{room_id}/invitations"
                ).json()["code"]
                joined = bob.post(
                    "/api/v1/rooms/join",
                    json={"code": invitation},
                )
                self.assertEqual(joined.status_code, 200, joined.text)

                alice.patch(
                    f"/api/v1/rooms/{room_id}/members/me",
                    json={"role": 1},
                )
                started = alice.post(f"/api/v1/rooms/{room_id}/start")
                self.assertEqual(started.status_code, 200, started.text)
                saved = alice.post(
                    f"/api/v1/rooms/{room_id}/saves",
                    json={"name": "delete-me"},
                )
                self.assertEqual(saved.status_code, 201, saved.text)

                subscription = manager.subscribe_events(room_id, "alice")
                forbidden = bob.delete(f"/api/v1/rooms/{room_id}")
                self.assertEqual(forbidden.status_code, 403, forbidden.text)
                self.assertIn(room_id, manager._rooms)

                deleted = alice.delete(f"/api/v1/rooms/{room_id}")
                self.assertEqual(deleted.status_code, 200, deleted.text)
                self.assertEqual(
                    deleted.json(),
                    {"room_id": room_id, "deleted": True},
                )
                self.assertEqual(manager.count(), 0)
                self.assertNotIn(room_id, manager._rooms)
                self.assertTrue(subscription.revoked)
                event = subscription.queue.get_nowait()
                self.assertEqual(event.type, "room.deleted")
                self.assertEqual(
                    alice.delete(f"/api/v1/rooms/{room_id}").status_code,
                    404,
                )

                self.assertEqual(
                    alice.get(f"/api/v1/rooms/{room_id}").status_code,
                    404,
                )
                self.assertEqual(bob.get("/api/v1/rooms").json(), [])
                self.assertFalse(
                    os.path.exists(
                        os.path.join(tmp, "api_rooms", f"{room_id}.json")
                    )
                )
                self.assertFalse(
                    os.path.exists(
                        os.path.join(tmp, "api_room_saves", f"{room_id}.bin")
                    )
                )

            restarted_app, _restarted_manager = self._build_app(tmp)
            with TestClient(restarted_app) as alice:
                self._login(alice, "alice")
                self.assertEqual(alice.get("/api/v1/rooms").json(), [])
                self.assertEqual(
                    alice.get(f"/api/v1/rooms/{room_id}").status_code,
                    404,
                )

if __name__ == "__main__":
    unittest.main()
