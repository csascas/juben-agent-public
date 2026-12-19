"""Tests for Host `call_ai_players` tool and compacted Host tool schema integrity."""
from __future__ import annotations

import json
import os
import tempfile
import unittest
from types import SimpleNamespace
from unittest.mock import patch

from deepseek_app.application.game_service import GameService
from deepseek_app.application.persistence import GamePersistenceService
from juben_killer.game_save import GameSaveStore
from juben_killer.game_state import GameState
from juben_killer.juben_loader import ScriptBundle
from juben_killer.tools import CALL_AI_PLAYERS_TOOL, host_tools_list


def _chunk(content: str = "", finish_reason=None, tool_calls=None, usage=None):
    delta = SimpleNamespace(
        content=content or None,
        reasoning_content=None,
        tool_calls=tool_calls,
    )
    choice = SimpleNamespace(delta=delta, finish_reason=finish_reason)
    return SimpleNamespace(choices=[choice], usage=usage)


def _tool_delta(idx: int, tc_id: str, name: str, arguments: str):
    return SimpleNamespace(
        index=idx,
        id=tc_id,
        function=SimpleNamespace(name=name, arguments=arguments),
    )


def _make_script(tmp: str) -> ScriptBundle:
    for sub in ("0", "1", "2", "3"):
        os.makedirs(os.path.join(tmp, sub), exist_ok=True)
    with open(os.path.join(tmp, "0", "0.md"), "w", encoding="utf-8") as f:
        f.write("# 序幕\n开场")
    with open(os.path.join(tmp, "0", "1.md"), "w", encoding="utf-8") as f:
        f.write("# 第一章\n真相")
    for pid, name in ((1, "头颅一"), (2, "头颅二"), (3, "头颅三")):
        with open(os.path.join(tmp, str(pid), "0.md"), "w", encoding="utf-8") as f:
            f.write(f"「{name}」\n# 第0章\n你的设定")
        with open(os.path.join(tmp, str(pid), "1.md"), "w", encoding="utf-8") as f:
            f.write(f"# 第1章\n{name}的记忆")
    return ScriptBundle(tmp)


class TestHostCallAiPlayersTool(unittest.TestCase):
    def test_host_can_summon_ai_player_and_block_human_player(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            script = _make_script(tmp)
            state = GameState()
            persistence = GamePersistenceService(
                store=GameSaveStore(os.path.join(tmp, "saves")),
                state=state,
            )
            cfg = {"model": "test-model", "base_url": "http://localhost/v1"}
            service = GameService(persistence=persistence, state=state)
            service.set_script(script, script_root=tmp)
            service.start_game(human_pid=1, client=object(), config=cfg)

            assert service.host_agent is not None
            # Host tools include call_ai_players and system prompt includes AI roster
            tool_names = [t["function"]["name"] for t in service.host_agent._active_tools()]
            self.assertIn("call_ai_players", tool_names)
            sys_prompt = service.host_agent.system_prompt(0)
            self.assertIn("2(头颅二)", sys_prompt)
            self.assertIn("3(头颅三)", sys_prompt)
            self.assertNotIn("1(头颅一)", sys_prompt)

            call_seq = {"n": 0}
            seen_tool_results = []

            def fake_create(_client, kw, config=None):
                call_seq["n"] += 1
                n = call_seq["n"]
                if n == 1:
                    # Host calls player 1 (human -> should be skipped) and player 3 (AI -> should speak)
                    return iter(
                        [
                            _chunk(
                                tool_calls=[
                                    _tool_delta(
                                        0,
                                        "tc_call_ai",
                                        "call_ai_players",
                                        json.dumps(
                                            {"player_ids": [1, 3], "prompt": "请分享记忆"},
                                            ensure_ascii=False,
                                        ),
                                    )
                                ]
                            ),
                            _chunk(finish_reason="tool_calls"),
                        ]
                    )
                if n == 2:
                    # Player 3 AI response
                    last_user = kw["messages"][-1]["content"]
                    self.assertIn("请分享记忆", last_user)
                    return iter([_chunk(content="我想起来了，我是渡边琉璃。"), _chunk(finish_reason="stop")])
                # Host followup sees tool result with player 3 spoken & player 1 skipped
                for m in kw["messages"]:
                    if m.get("role") == "tool":
                        seen_tool_results.append(json.loads(m["content"]))
                return iter([_chunk(content="很好，头颅三已确认身份。"), _chunk(finish_reason="stop")])

            host_tokens = []
            ai_events = []
            with patch("juben_killer.agents.create_chat_completion", side_effect=fake_create):
                res = service.run_host_turn(
                    user_message="请让头颅三发言",
                    is_opening=False,
                    on_token=host_tokens.append,
                    on_ai_event=ai_events.append,
                )

            self.assertEqual(res["reply"], "很好，头颅三已确认身份。")
            self.assertEqual(len(seen_tool_results), 1)
            tr = seen_tool_results[0]
            self.assertTrue(tr["ok"])
            self.assertEqual(len(tr["responses"]), 1)
            self.assertEqual(tr["responses"][0]["player_id"], 3)
            self.assertEqual(tr["responses"][0]["status"], "spoken")
            self.assertEqual(tr["responses"][0]["content"], "我想起来了，我是渡边琉璃。")
            self.assertEqual(len(tr["skipped"]), 1)
            self.assertEqual(tr["skipped"][0]["player_id"], 1)
            self.assertIn("真人玩家", tr["skipped"][0]["reason"])

            # Verify AI events streamed live (begin -> token -> message) and persisted in state
            ev_types = [e["type"] for e in ai_events]
            self.assertEqual(ev_types, ["begin", "token", "message"])
            self.assertEqual(ai_events[-1]["role"], "player3")
            discuss = state.discuss_messages_snapshot()
            self.assertTrue(any(m.role == "player3" and "渡边琉璃" in m.content for m in discuss))
            self.assertTrue(any(m.kind == "tool_audit" and "call_ai_players" in m.content for m in discuss))

    def test_zero_ai_room_omits_call_ai_players_tool(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            script = _make_script(tmp)
            state = GameState()
            state.current_act = 0
            state.ai_player_ids = []
            persistence = GamePersistenceService(
                store=GameSaveStore(os.path.join(tmp, "saves")),
                state=state,
            )
            cfg = {"model": "test-model", "base_url": "http://localhost/v1"}
            service = GameService(persistence=persistence, state=state)
            service.set_script(script, script_root=tmp)
            service.configure_runtime(object(), cfg)
            service._create_agents()
            assert service.host_agent is not None
            tool_names = [t["function"]["name"] for t in service.host_agent._active_tools()]
            self.assertNotIn("call_ai_players", tool_names)

    def test_compacted_8_host_tools_smaller_than_legacy_7_tools(self) -> None:
        tools_8 = host_tools_list(enable_notes_tool=True, enable_call_ai_tool=True)
        self.assertEqual(len(tools_8), 8)
        self.assertIn(CALL_AI_PLAYERS_TOOL, tools_8)
        total_chars = len(json.dumps(tools_8, ensure_ascii=False))
        # Legacy 7 tools were 4882 chars; compacted 8 tools must remain strictly smaller
        self.assertLess(total_chars, 4500)


if __name__ == "__main__":
    unittest.main()
