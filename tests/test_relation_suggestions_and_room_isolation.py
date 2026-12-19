import json
import os
import tempfile
import unittest

from fastapi.testclient import TestClient

from deepseek_app.api.app import create_app
from deepseek_app.api.auth import AuthManager
from deepseek_app.api.registry import SessionRegistry
from deepseek_app.application.events import RelationSuggestionCreated
from deepseek_app.application.game_service import GameService
from deepseek_app.application.persistence import GamePersistenceService
from deepseek_app.application.relation_board import (
    RelationBoardService,
    merge_relation_suggestion_into_board,
)
from deepseek_app.application.room_service import RoomManager
from deepseek_app.application.session import GameSessionFactory
from juben_killer.game_save import GameSaveStore
from juben_killer.game_state import GameState
from juben_killer.juben_loader import load_script


class _RecordingSink:
    def __init__(self) -> None:
        self.events = []

    def publish(self, event) -> None:
        self.events.append(event)


def _create_mini_script(root: str) -> str:
    script_dir = os.path.join(root, "juben")
    for sub in ("0", "1", "2"):
        os.makedirs(os.path.join(script_dir, sub), exist_ok=True)
        with open(os.path.join(script_dir, sub, "system.md"), "w", encoding="utf-8") as f:
            f.write(f"system {sub}")
        with open(os.path.join(script_dir, sub, "0.md"), "w", encoding="utf-8") as f:
            f.write(f"# 第0章\n测试剧本 {sub}")
    return script_dir


class TestRelationSuggestionsAndRoomIsolation(unittest.TestCase):
    def test_merge_dedupes_by_alias_avoids_overlap_and_coerces_enums(self) -> None:
        existing_nodes = [
            {
                "id": "node_existing_1",
                "player_id": 1,
                "label": "林墨",
                "aliases": ["老林"],
                "note": "已有备注",
                "position": {"x": 200.0, "y": 300.0},
            }
        ]
        existing_edges = []
        suggestion = {
            "summary": "补全关系",
            "nodes": [
                {"label": "老林", "aliases": ["林先生"], "note": "不应覆盖已有备注"},
                {"label": "苏晚", "aliases": ["晚晚"], "note": "新角色"},
            ],
            "edges": [
                {
                    "source_label": "老林",
                    "target_label": "苏晚",
                    "label": "旧识",
                    "category": "invalid_cat",
                    "direction": "oneway_typo",
                    "certainty": "maybe",
                    "status": "ongoing",
                    "evidence": "第一章对话",
                }
            ],
        }

        nodes, edges = merge_relation_suggestion_into_board(
            existing_nodes, existing_edges, suggestion
        )
        self.assertEqual(len(nodes), 2)
        lin = next(n for n in nodes if n["id"] == "node_existing_1")
        self.assertEqual(lin["note"], "已有备注")
        self.assertIn("林先生", lin["aliases"])

        su = next(n for n in nodes if n["label"] == "苏晚")
        self.assertGreaterEqual(su["position"]["y"], 480.0)

        self.assertEqual(len(edges), 1)
        edge = edges[0]
        self.assertEqual(edge["source_id"], "node_existing_1")
        self.assertEqual(edge["target_id"], su["id"])
        self.assertEqual(edge["category"], "other")
        self.assertEqual(edge["direction"], "forward")
        self.assertEqual(edge["certainty"], "guess")
        self.assertEqual(edge["status"], "current")

        normalized = RelationBoardService.normalize_update(0, nodes, edges)
        self.assertEqual(len(normalized["nodes"]), 2)
        self.assertEqual(len(normalized["edges"]), 1)

    def test_merge_selective_indices_only_applies_checked_items(self) -> None:
        suggestion = {
            "summary": "多条草案",
            "nodes": [
                {"label": "张三"},
                {"label": "李四"},
                {"label": "王五"},
            ],
            "edges": [
                {"source_label": "张三", "target_label": "李四", "label": "搭档", "certainty": "confirmed"},
                {"source_label": "张三", "target_label": "王五", "label": "可疑", "certainty": "guess"},
            ],
        }
        nodes, edges = merge_relation_suggestion_into_board(
            [],
            [],
            suggestion,
            node_indices=[0, 1],
            edge_indices=[0],
        )
        labels = {n["label"] for n in nodes}
        self.assertEqual(labels, {"张三", "李四"})
        self.assertEqual(len(edges), 1)
        self.assertEqual(edges[0]["label"], "搭档")

    def test_host_relation_suggestion_callback_emits_event_and_status(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            _create_mini_script(tmp)
            state = GameState()
            sink = _RecordingSink()
            persistence = GamePersistenceService(
                store=GameSaveStore(os.path.join(tmp, "saves")),
                state=state,
            )
            service = GameService(
                persistence=persistence,
                state=state,
                event_sink=sink,
            )
            service.set_script(load_script(tmp, "juben"), script_root="juben")
            service.start_game(human_pid=1, client=object(), config={"model": "test"})

            self.assertIsNotNone(service.host_agent)
            self.assertEqual(
                service.host_agent.on_relation_suggestion,
                service._on_relation_suggestion,
            )

            status_events = []
            service._active_status_sink = status_events.append
            try:
                created = state.add_relation_suggestion(
                    summary="梳理案发前关系",
                    nodes=[{"label": "甲"}, {"label": "乙"}],
                    edges=[{"source_label": "甲", "target_label": "乙", "label": "合伙人"}],
                )
                service._on_relation_suggestion(
                    {
                        "ok": True,
                        "suggestion_id": created["id"],
                        "node_count": 2,
                        "edge_count": 1,
                    }
                )
            finally:
                service._active_status_sink = None

            self.assertTrue(
                any(
                    isinstance(ev, RelationSuggestionCreated)
                    and ev.suggestion_id == created["id"]
                    and ev.summary == "梳理案发前关系"
                    for ev in sink.events
                )
            )
            self.assertTrue(
                any(
                    ev.get("type") == "relation_suggestion"
                    and ev.get("suggestion_id") == created["id"]
                    and ev.get("summary") == "梳理案发前关系"
                    for ev in status_events
                )
            )

    def test_room_relation_suggestions_are_isolated_per_member(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            _create_mini_script(tmp)
            auth_path = os.path.join(tmp, "auth.json")
            with open(auth_path, "w", encoding="utf-8") as handle:
                json.dump(
                    {
                        "sessions": {"idle_minutes": 120, "absolute_hours": 12},
                        "login": {"max_failures": 5, "window_minutes": 15},
                        "users": {
                            "alice": {"password": "AlicePass123!", "role": "admin"},
                            "bob": {"password": "BobPass123!", "role": "user"},
                        },
                    },
                    handle,
                    ensure_ascii=False,
                )
            auth = AuthManager.from_file(auth_path)
            registry = SessionRegistry(
                GameSessionFactory(tmp),
                tmp,
                client=None,
                config={},
            )
            room_manager = RoomManager(
                tmp,
                GameSessionFactory(tmp),
                storage_root=tmp,
                client=None,
                config={},
            )
            app = create_app(
                tmp,
                registry=registry,
                room_manager=room_manager,
                client=None,
                config={},
                auth=auth,
            )

            with TestClient(app) as alice, TestClient(app) as bob:
                self.assertEqual(
                    alice.post(
                        "/api/v1/auth/login",
                        json={"username": "alice", "password": "AlicePass123!"},
                    ).status_code,
                    200,
                )
                self.assertEqual(
                    bob.post(
                        "/api/v1/auth/login",
                        json={"username": "bob", "password": "BobPass123!"},
                    ).status_code,
                    200,
                )

                room_id = alice.post(
                    "/api/v1/rooms", json={"script_root": "juben"}
                ).json()["room_id"]
                inv = alice.post(f"/api/v1/rooms/{room_id}/invitations").json()["code"]
                self.assertEqual(
                    bob.post("/api/v1/rooms/join", json={"code": inv}).status_code, 200
                )
                self.assertEqual(
                    alice.patch(
                        f"/api/v1/rooms/{room_id}/members/me",
                        json={"role": 1, "ready": True},
                    ).status_code,
                    200,
                )
                self.assertEqual(
                    bob.patch(
                        f"/api/v1/rooms/{room_id}/members/me",
                        json={"role": 2, "ready": True},
                    ).status_code,
                    200,
                )
                self.assertEqual(
                    alice.post(f"/api/v1/rooms/{room_id}/start").status_code, 200
                )

                room_rec = app.state.room_manager._room(room_id, "alice")
                s1 = room_rec.service.state.add_relation_suggestion(
                    summary="房间初始关系草案",
                    nodes=[{"label": "角色A", "player_id": 1}, {"label": "角色B", "player_id": 2}],
                    edges=[{"source_label": "角色A", "target_label": "角色B", "label": "搭档", "category": "work"}],
                )

                # Alice 采纳后，Alice 为 accepted 且画布更新；Bob 仍为 pending
                acc = alice.post(
                    f"/api/v1/rooms/{room_id}/relation-board/suggestions/{s1['id']}/accept"
                )
                self.assertEqual(acc.status_code, 200, acc.text)
                self.assertEqual(acc.json()["suggestion"]["status"], "accepted")
                self.assertEqual(len(acc.json()["board"]["nodes"]), 2)

                alice_list = alice.get(
                    f"/api/v1/rooms/{room_id}/relation-board/suggestions"
                ).json()
                bob_list = bob.get(
                    f"/api/v1/rooms/{room_id}/relation-board/suggestions"
                ).json()
                self.assertEqual(alice_list[0]["status"], "accepted")
                self.assertEqual(bob_list[0]["status"], "pending")

                # Bob 独立忽略不影响 Alice 的 accepted 状态
                dis = bob.post(
                    f"/api/v1/rooms/{room_id}/relation-board/suggestions/{s1['id']}/dismiss"
                )
                self.assertEqual(dis.status_code, 200)
                self.assertEqual(dis.json()["status"], "dismissed")

                alice_list_after = alice.get(
                    f"/api/v1/rooms/{room_id}/relation-board/suggestions"
                ).json()
                bob_list_after = bob.get(
                    f"/api/v1/rooms/{room_id}/relation-board/suggestions"
                ).json()
                self.assertEqual(alice_list_after[0]["status"], "accepted")
                self.assertEqual(bob_list_after[0]["status"], "dismissed")


if __name__ == "__main__":
    unittest.main()
