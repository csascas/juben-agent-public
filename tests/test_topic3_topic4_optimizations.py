"""Comprehensive tests for Topic 3 (Dynamic Turn Director & Player Personas) and Topic 4 (3-Layer Prompt Engine & Graduated Hint Ladder)."""
from __future__ import annotations

import json
import os
import tempfile
import unittest
from types import SimpleNamespace
from typing import Any, Dict, List

from fastapi.testclient import TestClient

from deepseek_app.api import create_app
from deepseek_app.api.auth import AuthManager
from deepseek_app.api.registry import SessionRegistry
from deepseek_app.application.game_service import GameService
from deepseek_app.application.persistence import GamePersistenceService
from deepseek_app.application.room_service import RoomManager
from deepseek_app.application.session import GameSessionFactory
from deepseek_app.application.turn_director import select_auto_speakers
from juben_killer.agents import AIPlayerAgent, HostAgent
from juben_killer.game_save import GameSaveStore
from juben_killer.game_state import ChatMessage, GameState
from juben_killer.prompt_engine import (
    MAX_HINT_LEVEL,
    compose_host_system_prompt,
    compose_player_system_prompt,
    list_player_personas,
    resolve_ai_personas,
)


PROJECT_ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))


class _StubScript:
    max_act = 3
    player_ids = [1, 2, 3, 4]

    def host_text(self, act: int) -> str:
        return f"绝密主持人剧本第{act}章：真凶是4号。"

    def player_text(self, pid: int, act: int) -> str:
        return f"绝密玩家{pid}剧本第{act}章：不可泄露的私有线索。"

    def player_name_hint(self, pid: int) -> str:
        return {1: "陆青", 2: "苏晚", 3: "陈恪", 4: "林墨"}.get(pid, f"玩家{pid}")

    def host_system_prompt(self) -> str:
        return "【剧本DM定制】严守猫岛时间循环规则。"

    def player_system_prompt(self, pid: int) -> str:
        return f"【剧本角色{pid}定制】围绕通关目标推理。"

    def player_image_entries(self, _pid: int, _act: int):
        return []


def _make_chunk(content: str = "", finish_reason=None):
    delta = SimpleNamespace(content=content or None, reasoning_content=None, tool_calls=None)
    choice = SimpleNamespace(delta=delta, finish_reason=finish_reason)
    return SimpleNamespace(choices=[choice], usage=None)


def _make_resp(content: str):
    msg = SimpleNamespace(content=content, reasoning_content="", tool_calls=[])
    choice = SimpleNamespace(message=msg, finish_reason="stop")
    return SimpleNamespace(choices=[choice], usage=None)


class Topic3And4UnitTests(unittest.TestCase):
    def test_three_layer_prompt_composition_and_cache_stability(self) -> None:
        host_prompt = compose_host_system_prompt(
            config_system_prompt="语气冷静克制，偏硬核推理主持。",
            script_system_prompt="【剧本DM定制】严守猫岛规则。",
        )
        # All 3 layers co-exist without wiping each other out
        self.assertIn("引擎协议层", host_prompt)
        self.assertIn("advance_script", host_prompt)
        self.assertIn("语气冷静克制", host_prompt)
        self.assertIn("严守猫岛规则", host_prompt)

        player_prompt = compose_player_system_prompt(
            player_id=2,
            player_name="苏晚",
            persona_id="logical",
            script_system_prompt="【剧本角色2定制】配合通关。",
        )
        self.assertIn("引擎协议层", player_prompt)
        self.assertIn("read_my_chapter", player_prompt)
        self.assertIn("理性逻辑派", player_prompt)
        self.assertIn("切忌过度角色化", player_prompt)
        self.assertIn("配合通关", player_prompt)

        # Agent system prompts remain frozen across act advances (Prefix Cache safe)
        script = _StubScript()
        state = GameState()
        state.set_roles(1, {1: "陆青", 2: "苏晚", 3: "陈恪", 4: "林墨"})
        state.set_ai_personas({2: "cautious"})
        dummy_client = SimpleNamespace()
        host = HostAgent(
            client=dummy_client,
            config={"model": "fake", "system_prompt": "全局主持风"},
            script=script,
            state=state,
            script_system_prompt=script.host_system_prompt(),
        )
        ai = AIPlayerAgent(
            player_id=2,
            client=dummy_client,
            config={"model": "fake"},
            script=script,
            state=state,
            script_system_prompt=script.player_system_prompt(2),
            persona_id="cautious",
        )
        self.assertEqual(host.system_prompt(0), host.system_prompt(2))
        self.assertEqual(ai.system_prompt(0), ai.system_prompt(2))
        self.assertIn("谨慎求证派", ai.system_prompt(0))

    def test_player_persona_resolution_auto_manual_none_and_validation(self) -> None:
        tags = list_player_personas()
        self.assertGreaterEqual(len(tags), 6)

        # Auto assignment distributes distinct tags
        auto_assigned = resolve_ai_personas([2, 3, 4])
        self.assertEqual(set(auto_assigned.keys()), {2, 3, 4})
        self.assertEqual(len(set(auto_assigned.values())), 3)

        # Manual + none + auto mix
        mixed = resolve_ai_personas([2, 3, 4], {2: "logical", 3: "none", 4: "auto"})
        self.assertEqual(mixed[2], "logical")
        self.assertNotIn(3, mixed)
        self.assertIn(4, mixed)
        self.assertNotEqual(mixed[4], "logical")

        # Unknown tag raises ValueError
        with self.assertRaises(ValueError):
            resolve_ai_personas([2], {2: "dramatic_villain_invalid"})

    def test_turn_director_rule_mention_zero_llm_calls(self) -> None:
        llm_called = False

        def fail_if_called(**_kw):
            nonlocal llm_called
            llm_called = True
            raise AssertionError("规则命中点名时不应调用模型")

        client = SimpleNamespace(
            chat=SimpleNamespace(completions=SimpleNamespace(create=fail_if_called))
        )
        names = {1: "陆青", 2: "苏晚", 3: "陈恪", 4: "林墨"}
        plan = select_auto_speakers(
            ai_player_ids=[2, 3, 4],
            player_names=names,
            discuss_messages=[ChatMessage(role="player1", content="苏晚，你昨晚八点在哪？")],
            latest_message="苏晚，你昨晚八点在哪？",
            max_speakers=2,
            client=client,
            config={"model": "fake"},
        )
        self.assertFalse(llm_called)
        self.assertEqual(plan.source, "rule_mention")
        self.assertEqual(plan.speakers, [2])

        # @mention takes priority over plain mention
        plan2 = select_auto_speakers(
            ai_player_ids=[2, 3, 4],
            player_names=names,
            discuss_messages=[],
            latest_message="陈恪刚才说完后，我想问下 @林墨 怎么看？",
            max_speakers=2,
            client=client,
            config={"model": "fake"},
        )
        self.assertEqual(plan2.source, "rule_mention")
        self.assertEqual(plan2.speakers, [4, 3])

    def test_turn_director_single_clue_free_selector_and_fallback(self) -> None:
        captured_calls: List[Dict[str, Any]] = []

        def fake_create(**kw):
            captured_calls.append(kw)
            return _make_resp('{"speakers": [3, 4], "reason": "两人尚未表态且可补充时间线"}')

        client = SimpleNamespace(
            chat=SimpleNamespace(completions=SimpleNamespace(create=fake_create))
        )
        names = {1: "陆青", 2: "苏晚", 3: "陈恪", 4: "林墨"}
        msgs = [
            ChatMessage(role="system", kind="chapter_unlock", act=1, content="绝密解锁内容"),
            ChatMessage(role="system", kind="tool_audit", visibility="host_only", content="绝密审计"),
            ChatMessage(role="host", visibility="private:player2", content="绝密私聊给苏晚"),
            ChatMessage(role="player2", content="我先说一下我看到的公共情况。"),
            ChatMessage(role="player1", content="大家觉得昨晚停电前谁最可疑？"),
        ]
        plan = select_auto_speakers(
            ai_player_ids=[2, 3, 4],
            player_names=names,
            discuss_messages=msgs,
            ai_personas={2: "logical", 3: "cautious", 4: "intuitive"},
            latest_message="大家觉得昨晚停电前谁最可疑？",
            max_speakers=2,
            client=client,
            config={"model": "main-model"},
        )
        self.assertEqual(len(captured_calls), 1)
        self.assertEqual(plan.source, "llm_selector")
        self.assertEqual(plan.speakers, [3, 4])
        # Verify thinking disabled, tiny max_tokens, and ZERO spoilers/whispers/tool_audit leaked!
        req = captured_calls[0]
        self.assertEqual(req["extra_body"]["thinking"]["type"], "disabled")
        self.assertGreaterEqual(req["max_tokens"], 512)
        self.assertLessEqual(req["max_tokens"], 1024)
        prompt_blob = json.dumps(req["messages"], ensure_ascii=False)
        self.assertNotIn("绝密解锁内容", prompt_blob)
        self.assertNotIn("绝密审计", prompt_blob)
        self.assertNotIn("绝密私聊", prompt_blob)
        self.assertIn("谨慎求证派", prompt_blob)

        # Fallback when selector fails or returns garbage
        def broken_create(**_kw):
            return _make_resp("not valid json")

        plan_fb = select_auto_speakers(
            ai_player_ids=[2, 3, 4],
            player_names=names,
            discuss_messages=[ChatMessage(role="player2", content="我刚发过言")],
            latest_message="谁来补充一下？",
            max_speakers=2,
            client=SimpleNamespace(
                chat=SimpleNamespace(completions=SimpleNamespace(create=broken_create))
            ),
            config={"model": "main-model"},
        )
        self.assertEqual(plan_fb.source, "cooldown_fallback")
        # Player 2 just spoke, so 3 and 4 come before 2
        self.assertEqual(plan_fb.speakers, [3, 4])

    def test_graduated_hint_ladder_progression_prefix_stability_and_reset_on_advance(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            script = _StubScript()
            state = GameState()
            save_store = GameSaveStore(tmp)
            service = GameService(
                persistence=GamePersistenceService(save_store, state),
                state=state,
            )
            service.set_script(script, "stub")

            captured_requests: List[List[Dict[str, Any]]] = []

            def fake_create(**kw):
                captured_requests.append(list(kw["messages"]))
                return iter([_make_chunk(content="这是本级引导提示。", finish_reason="stop")])

            client = SimpleNamespace(
                chat=SimpleNamespace(completions=SimpleNamespace(create=fake_create))
            )
            service.start_game(human_pid=1, client=client, config={"model": "fake"})
            self.assertEqual(state.hint_level, 0)

            for expected_level, expected_label in (
                (1, "方向提醒"),
                (2, "证据聚焦"),
                (3, "半步推演"),
                (MAX_HINT_LEVEL, "半步推演"),
            ):
                service.run_host_turn(
                    user_message="",
                    is_opening=False,
                    on_token=lambda _t: None,
                    request_hint=True,
                )
                self.assertEqual(state.hint_level, expected_level)
                last_req = captured_requests[-1]
                # System prompt stays byte-identical (KV cache safe)
                self.assertEqual(last_req[0]["content"], captured_requests[0][0]["content"])
                # Graduated hint directive injected in trailing user trigger
                self.assertIn(f"L{expected_level}/3（{expected_label}）", last_req[-1]["content"])

            # Advancing chapter automatically resets hint_level to 0
            self.assertTrue(state.advance_to(1))
            self.assertEqual(state.hint_level, 0)


class Topic3And4ApiTests(unittest.TestCase):
    def test_personas_auto_discuss_and_hint_apis_single_and_room(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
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

            def fake_create(**kw):
                if kw.get("stream"):
                    return iter([_make_chunk(content="收到，按提示推进。", finish_reason="stop")])
                return _make_resp('{"speakers": [2], "reason": "由调度器选中"}')

            fake_client = SimpleNamespace(
                chat=SimpleNamespace(completions=SimpleNamespace(create=fake_create))
            )
            auth = AuthManager.from_file(auth_path)
            registry = SessionRegistry(
                GameSessionFactory(PROJECT_ROOT),
                tmp,
                client=fake_client,
                config={"model": "fake-model"},
            )
            room_manager = RoomManager(
                PROJECT_ROOT,
                GameSessionFactory(PROJECT_ROOT),
                storage_root=tmp,
                client=fake_client,
                config={"model": "fake-model"},
            )
            app = create_app(
                PROJECT_ROOT,
                registry=registry,
                room_manager=room_manager,
                client=fake_client,
                config={"model": "fake-model"},
                auth=auth,
            )

            with TestClient(app) as alice:
                self.assertEqual(
                    alice.post(
                        "/api/v1/auth/login",
                        json={"username": "alice", "password": "AlicePass123!"},
                    ).status_code,
                    200,
                )

                # 1) Persona catalog endpoint
                p_resp = alice.get("/api/v1/personas")
                self.assertEqual(p_resp.status_code, 200)
                self.assertGreaterEqual(len(p_resp.json()), 6)

                # 2) Single-player start with explicit + auto personas
                sid = alice.post("/api/v1/sessions", json={"script_root": "juben"}).json()["session_id"]
                start_resp = alice.post(
                    f"/api/v1/sessions/{sid}/start",
                    json={"human_pid": 1, "ai_personas": {"2": "logical"}},
                )
                self.assertEqual(start_resp.status_code, 200, start_resp.text)
                self.assertEqual(start_resp.json()["ai_personas"]["2"], "logical")

                # 3) Single-player graduated hint request
                hint_resp = alice.post(
                    f"/api/v1/sessions/{sid}/turns/host",
                    json={"message": "", "request_hint": True},
                )
                self.assertEqual(hint_resp.status_code, 200, hint_resp.text)
                self.assertEqual(hint_resp.json()["hint_level"], 1)
                state_resp = alice.get(f"/api/v1/sessions/{sid}").json()
                self.assertEqual(state_resp["hint_level"], 1)
                self.assertEqual(state_resp["ai_personas"]["2"], "logical")

                # 4) Single-player discuss auto mode
                disc_resp = alice.post(
                    f"/api/v1/sessions/{sid}/turns/discuss",
                    json={"content": "谁来说说线索？", "mode": "auto", "max_speakers": 2},
                )
                self.assertEqual(disc_resp.status_code, 200, disc_resp.text)
                self.assertEqual(disc_resp.json()["players"], [2])
                self.assertEqual(disc_resp.json()["director_source"], "llm_selector")

                # 5) Multiplayer room start with personas + auto AI turn + graduated hint
                rid = alice.post("/api/v1/rooms", json={"script_root": "juben"}).json()["room_id"]
                self.assertEqual(
                    alice.patch(f"/api/v1/rooms/{rid}/members/me", json={"role": 1, "ready": True}).status_code,
                    200,
                )
                r_start = alice.post(
                    f"/api/v1/rooms/{rid}/start",
                    json={"ai_personas": {"2": "detail_oriented"}},
                )
                self.assertEqual(r_start.status_code, 200, r_start.text)
                self.assertEqual(r_start.json()["ai_personas"]["2"], "detail_oriented")

                r_hint = alice.post(
                    f"/api/v1/rooms/{rid}/turns/host",
                    json={"message": "", "request_hint": True},
                )
                self.assertEqual(r_hint.status_code, 200, r_hint.text)
                self.assertEqual(r_hint.json()["hint_level"], 1)

                r_ai = alice.post(
                    f"/api/v1/rooms/{rid}/turns/ai",
                    json={"mode": "auto", "max_speakers": 2},
                )
                self.assertEqual(r_ai.status_code, 200, r_ai.text)
                self.assertEqual(r_ai.json()["players"], [2])
                self.assertEqual(r_ai.json()["director_source"], "llm_selector")


if __name__ == "__main__":
    unittest.main()
