"""Tests for context compaction snapshot persistence compatibility."""
import json
import tempfile
import unittest

from deepseek_app.application.persistence import GamePersistenceService
from juben_killer.game_save import GameSaveStore, serialize_game_state
from juben_killer.game_state import GameState


class _StubAgent:
    def __init__(self, last_injected_act, chapter_anchors):
        self._last_injected_act = last_injected_act
        self._chapter_anchors = chapter_anchors


class ContextCompressionPersistenceTests(unittest.TestCase):
    def _persistence(self, root):
        state = GameState()
        return state, GamePersistenceService(GameSaveStore(root), state)

    def test_serialize_defaults_to_empty_context_compaction(self):
        state = GameState()
        snapshot = serialize_game_state(state, [], [])

        self.assertEqual(snapshot["context_compaction"], {})

    def test_old_snapshot_without_context_compaction_restores_empty(self):
        with tempfile.TemporaryDirectory() as tmp:
            _state, persistence = self._persistence(tmp)

            restored = persistence.restore_state({"script_root": "juben"})

            self.assertEqual(restored.context_compaction, {})

    def test_json_roundtrip_preserves_nested_checkpoint(self):
        with tempfile.TemporaryDirectory() as tmp:
            _state, persistence = self._persistence(tmp)
            checkpoint = {
                "version": 1,
                "host": {
                    "summary": "主持人已确认第一幕线索",
                    "covered_acts": [0, 1],
                },
                "players": {
                    "2": {
                        "summary": "二号玩家隐瞒了时间线",
                        "covered_acts": [1],
                    }
                },
            }
            snapshot = json.loads(
                json.dumps(
                    {
                        "script_root": "juben",
                        "context_compaction": checkpoint,
                    }
                )
            )

            restored = persistence.restore_state(snapshot)

            self.assertEqual(restored.context_compaction, checkpoint)

    def test_nested_context_compaction_is_isolated_from_callers(self):
        with tempfile.TemporaryDirectory() as tmp:
            state, persistence = self._persistence(tmp)
            state.current_act = 2
            state.set_roles(1, {1: "侦探", 2: "医生"})
            checkpoint = {
                "players": {
                    "2": {
                        "summary": "原始摘要",
                        "covered_acts": [0, 1],
                    }
                }
            }

            snapshot = persistence.build_snapshot(
                script_root="juben",
                host_agent=_StubAgent(2, []),
                ai_player_agents={2: _StubAgent(1, [])},
                context_compaction=checkpoint,
            )
            checkpoint["players"]["2"]["summary"] = "调用方修改"
            self.assertEqual(
                snapshot["context_compaction"]["players"]["2"]["summary"],
                "原始摘要",
            )

            restored = persistence.restore_state(snapshot)
            snapshot["context_compaction"]["players"]["2"]["summary"] = "快照修改"
            self.assertEqual(
                restored.context_compaction["players"]["2"]["summary"],
                "原始摘要",
            )

    def test_build_snapshot_keeps_existing_behavior(self):
        with tempfile.TemporaryDirectory() as tmp:
            state, persistence = self._persistence(tmp)
            state.current_act = 2
            state.set_roles(1, {1: "侦探", 2: "医生"})
            state.append_host("host", "第一幕开始")
            state.append_discuss("player2", "我一直在走廊")
            snapshot = persistence.build_snapshot(
                script_root="juben",
                host_agent=_StubAgent(2, [(3, {"title": "第三章"})]),
                ai_player_agents={
                    2: _StubAgent(1, [(4, {"title": "第四章"})])
                },
                name="测试存档",
            )

            self.assertEqual(snapshot["current_act"], 2)
            self.assertEqual(snapshot["human_player_id"], 1)
            self.assertEqual(snapshot["player_names"], {1: "侦探", 2: "医生"})
            self.assertEqual(snapshot["host_messages"][0]["content"], "第一幕开始")
            self.assertEqual(snapshot["discuss_messages"][0]["content"], "我一直在走廊")
            self.assertEqual(snapshot["host_last_injected_act"], 2)
            self.assertEqual(snapshot["player_last_injected_act"], {2: 1})
            self.assertEqual(
                snapshot["host_chapter_anchors"],
                [[3, {"title": "第三章"}]],
            )
            self.assertEqual(
                snapshot["player_chapter_anchors"],
                {2: [[4, {"title": "第四章"}]]},
            )
            self.assertEqual(snapshot["context_compaction"], {})


if __name__ == "__main__":
    unittest.main()
