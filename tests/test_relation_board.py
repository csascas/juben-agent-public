"""Tests for the private player-authored relation board."""
import copy
import os
import tempfile
import unittest

from fastapi.testclient import TestClient

from deepseek_app.api.app import create_app
from deepseek_app.api.registry import SessionRegistry
from deepseek_app.application.persistence import GamePersistenceService
from deepseek_app.application.relation_board import (
    RelationBoardRevisionConflict,
    RelationBoardService,
)
from deepseek_app.application.session import GameSessionFactory
from juben_killer.game_save import GameSaveStore
from juben_killer.game_state import GameState


PROJECT_ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))


def _node(
    node_id: str,
    *,
    label: str = "人物",
    player_id=None,
    aliases=None,
    note: str = "",
    x: float = 0.0,
    y: float = 0.0,
):
    return {
        "id": node_id,
        "player_id": player_id,
        "label": label,
        "aliases": list(aliases or []),
        "note": note,
        "position": {"x": x, "y": y},
    }


def _edge(
    edge_id: str,
    source_id: str,
    target_id: str,
    *,
    label: str = "关系",
    category: str = "other",
    direction: str = "unknown",
    certainty: str = "guess",
    status: str = "unknown",
    evidence: str = "",
    note: str = "",
):
    return {
        "id": edge_id,
        "source_id": source_id,
        "target_id": target_id,
        "label": label,
        "category": category,
        "direction": direction,
        "certainty": certainty,
        "status": status,
        "evidence": evidence,
        "note": note,
    }


class RelationBoardApiTests(unittest.TestCase):
    def _build_app(self, tmp):
        registry = SessionRegistry(
            GameSessionFactory(PROJECT_ROOT),
            tmp,
            client=None,
            config={},
        )
        app = create_app(
            PROJECT_ROOT,
            registry=registry,
            client=None,
            config={},
        )
        return app, registry

    def _create_session(self, client) -> str:
        created = client.post("/api/v1/sessions", json={})
        self.assertEqual(created.status_code, 201, created.text)
        return created.json()["session_id"]

    def test_default_update_replacement_and_revision_conflict(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            app, _registry = self._build_app(tmp)
            with TestClient(app) as client:
                session_id = self._create_session(client)
                path = f"/api/v1/sessions/{session_id}/relation-board"

                empty = client.get(path)
                self.assertEqual(empty.status_code, 200, empty.text)
                self.assertEqual(
                    empty.json(),
                    {
                        "session_id": session_id,
                        "revision": 0,
                        "nodes": [],
                        "edges": [],
                    },
                )

                first_node = _node(
                    "alice",
                    label="爱丽丝",
                    player_id=1,
                    aliases=["Alice"],
                    note="玩家本人",
                    x=12.5,
                    y=8.0,
                )
                created = client.put(
                    path,
                    json={
                        "expected_revision": 0,
                        "nodes": [first_node],
                        "edges": [],
                    },
                )
                self.assertEqual(created.status_code, 200, created.text)
                self.assertEqual(created.json()["revision"], 1)
                self.assertEqual(created.json()["nodes"], [first_node])

                second_node = _node("bob", label="鲍勃", player_id=2)
                relation = _edge(
                    "alice-bob",
                    "alice",
                    "bob",
                    label="同事",
                    category="work",
                    direction="both",
                    certainty="confirmed",
                    status="current",
                    evidence="两人在同一家公司工作。",
                )
                replaced = client.put(
                    path,
                    json={
                        "expected_revision": 1,
                        "nodes": [first_node, second_node],
                        "edges": [relation],
                    },
                )
                self.assertEqual(replaced.status_code, 200, replaced.text)
                self.assertEqual(replaced.json()["revision"], 2)
                self.assertEqual(replaced.json()["edges"], [relation])

                conflict = client.put(
                    path,
                    json={
                        "expected_revision": 1,
                        "nodes": [],
                        "edges": [],
                    },
                )
                self.assertEqual(conflict.status_code, 409, conflict.text)
                self.assertEqual(
                    conflict.json()["error"]["code"],
                    "relation_board_revision_conflict",
                )

                after_conflict = client.get(path)
                self.assertEqual(after_conflict.status_code, 200)
                self.assertEqual(after_conflict.json()["revision"], 2)
                self.assertEqual(len(after_conflict.json()["nodes"]), 2)

    def test_invalid_board_uses_fixed_400_error(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            app, _registry = self._build_app(tmp)
            with TestClient(app) as client:
                session_id = self._create_session(client)
                path = f"/api/v1/sessions/{session_id}/relation-board"
                node = _node("alice")
                valid_edge = _edge("relation", "alice", "alice")

                invalid_payloads = [
                    {"expected_revision": 0},
                    {
                        "expected_revision": True,
                        "nodes": [],
                        "edges": [],
                    },
                    {
                        "expected_revision": 0,
                        "nodes": [dict(node, player_id=True)],
                        "edges": [],
                    },
                    {
                        "expected_revision": 0,
                        "nodes": [node, dict(node)],
                        "edges": [],
                    },
                    {
                        "expected_revision": 0,
                        "nodes": [node],
                        "edges": [
                            _edge("missing-ref", "alice", "missing"),
                        ],
                    },
                    {
                        "expected_revision": 0,
                        "nodes": [node],
                        "edges": [
                            dict(valid_edge, category="enemy"),
                        ],
                    },
                    {
                        "expected_revision": 0,
                        "nodes": [
                            _node(f"node-{index}") for index in range(51)
                        ],
                        "edges": [],
                    },
                ]

                for payload in invalid_payloads:
                    with self.subTest(payload=payload):
                        response = client.put(path, json=payload)
                        self.assertEqual(response.status_code, 400, response.text)
                        self.assertEqual(
                            response.json()["error"]["code"],
                            "invalid_relation_board",
                        )

                self.assertEqual(client.get(path).json()["revision"], 0)

    def test_explicit_save_and_restart_restore_relation_board(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            app, _registry = self._build_app(tmp)
            with TestClient(app) as client:
                session_id = self._create_session(client)
                self.assertEqual(
                    client.post(
                        f"/api/v1/sessions/{session_id}/start",
                        json={"human_pid": 1},
                    ).status_code,
                    200,
                )
                path = f"/api/v1/sessions/{session_id}/relation-board"

                first_board = {
                    "expected_revision": 0,
                    "nodes": [_node("alice", label="第一版")],
                    "edges": [],
                }
                self.assertEqual(
                    client.put(path, json=first_board).status_code,
                    200,
                )

                saved = client.post(
                    f"/api/v1/sessions/{session_id}/saves",
                    json={"name": "关系板存档点"},
                )
                self.assertEqual(saved.status_code, 201, saved.text)
                save_id = saved.json()["saves"][0]["save_id"]

                second_board = {
                    "expected_revision": 1,
                    "nodes": [_node("bob", label="第二版")],
                    "edges": [],
                }
                self.assertEqual(
                    client.put(path, json=second_board).status_code,
                    200,
                )

                loaded = client.post(
                    f"/api/v1/sessions/{session_id}/saves/{save_id}/load",
                    json={},
                )
                self.assertEqual(loaded.status_code, 200, loaded.text)
                restored = client.get(path).json()
                self.assertEqual(restored["revision"], 1)
                self.assertEqual(restored["nodes"][0]["label"], "第一版")

            restarted_app, _registry = self._build_app(tmp)
            with TestClient(restarted_app) as client:
                persisted = client.get(
                    f"/api/v1/sessions/{session_id}/relation-board"
                )
                self.assertEqual(persisted.status_code, 200, persisted.text)
                self.assertEqual(persisted.json()["revision"], 1)
                self.assertEqual(
                    persisted.json()["nodes"][0]["label"],
                    "第一版",
                )


class RelationBoardServiceTests(unittest.TestCase):
    def setUp(self) -> None:
        self.state = GameState()
        self.service = RelationBoardService(self.state)
        self.node = _node("alice")
        self.edge = _edge("relation", "alice", "alice")

    def _assert_invalid(self, nodes, edges) -> None:
        with self.assertRaises(ValueError):
            self.service.update(0, nodes, edges)
        self.assertEqual(self.service.snapshot()["revision"], 0)

    def test_enforces_all_board_limits(self) -> None:
        too_many_nodes = [
            _node(f"node-{index}") for index in range(51)
        ]
        too_many_edges = [
            _edge(f"edge-{index}", "alice", "alice")
            for index in range(101)
        ]
        cases = [
            (
                [dict(self.node, id="")],
                [],
            ),
            (
                [dict(self.node, id="x" * 65)],
                [],
            ),
            (
                [dict(self.node, label="x" * 81)],
                [],
            ),
            (
                [dict(self.node, aliases=["x"] * 9)],
                [],
            ),
            (
                [dict(self.node, aliases=["x" * 33])],
                [],
            ),
            (
                [dict(self.node, note="x" * 2001)],
                [],
            ),
            (
                too_many_nodes,
                [],
            ),
            (
                [self.node],
                [dict(self.edge, id="x" * 65)],
            ),
            (
                [self.node],
                [dict(self.edge, label="x" * 81)],
            ),
            (
                [self.node],
                [dict(self.edge, evidence="x" * 1001)],
            ),
            (
                [self.node],
                [dict(self.edge, note="x" * 2001)],
            ),
            (
                [self.node],
                too_many_edges,
            ),
        ]

        for nodes, edges in cases:
            with self.subTest(nodes=len(nodes), edges=len(edges)):
                self._assert_invalid(copy.deepcopy(nodes), copy.deepcopy(edges))

    def test_update_is_atomic_and_detached(self) -> None:
        nodes = [self.node]
        edges = [self.edge]
        board = self.service.update(0, nodes, edges)
        self.assertEqual(board["revision"], 1)
        self.assertEqual(board["nodes"], nodes)
        self.assertEqual(board["edges"], edges)

        nodes[0]["label"] = "外部修改"
        board["nodes"][0]["label"] = "返回值修改"
        self.assertEqual(self.service.snapshot()["nodes"][0]["label"], "人物")

        with self.assertRaises(RelationBoardRevisionConflict):
            self.service.update(0, [], [])

    def test_blank_aliases_are_discarded(self) -> None:
        node = _node("alice", aliases=["", "  ", " 别名 "])
        board = self.service.update(0, [node], [])
        self.assertEqual(board["nodes"][0]["aliases"], ["别名"])

        self.service.update(1, [_node("alice", aliases=["", "  "])], [])
        self.assertEqual(self.service.snapshot()["nodes"][0]["aliases"], [])

    def test_old_snapshot_without_board_restores_empty(self) -> None:
        self.service.update(0, [self.node], [self.edge])
        persistence = GamePersistenceService(GameSaveStore("."), self.state)

        persistence.restore_state({"script_root": "juben"})

        self.assertEqual(
            self.service.snapshot(),
            {"revision": 0, "nodes": [], "edges": []},
        )


if __name__ == "__main__":
    unittest.main()
