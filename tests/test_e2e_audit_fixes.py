"""Regression tests for bugs uncovered during the Cat Island E2E audit."""
from __future__ import annotations

import os
import tempfile
import unittest
from types import SimpleNamespace
from unittest.mock import patch

from deepseek_app import api_log
from deepseek_app.api import room_routes
from deepseek_app.application.session import GameSessionFactory
from deepseek_app.application.turn_director import select_auto_speakers
from deepseek_app.llm import adapt_chat_kwargs, clear_provider_capability_cache
from deepseek_app.storage.sqlite_store import SQLiteSessionStore, SQLiteStateDB
from juben_killer.game_state import ChatMessage, GameState
from juben_killer.juben_loader import load_script
from juben_killer.notes import NOTES_TOOL
from juben_killer.prompt_engine import HOST_PROTOCOL_LAYER
from juben_killer.tools import ADVANCE_TOOL, SUGGEST_RELATION_BOARD_TOOL

PROJECT_ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))


class E2EAuditFixesTests(unittest.TestCase):
    def setUp(self) -> None:
        clear_provider_capability_cache()

    def tearDown(self) -> None:
        clear_provider_capability_cache()

    def test_compatible_thinking_model_keeps_extra_thinking_while_plain_model_strips(self) -> None:
        mimo_on = adapt_chat_kwargs(
            {"model": "xiaomi/mimo-v2.6-pro", "messages": [], "stream": True},
            base_url="http://127.0.0.1:3050/v1",
            thinking="enabled",
            reasoning_effort="high",
        )
        self.assertEqual(
            mimo_on["extra_body"]["thinking"],
            {"type": "enabled", "effort": "high"},
        )

        mimo_off = adapt_chat_kwargs(
            {"model": "xiaomi/mimo-v2.6-pro", "messages": [], "stream": False},
            base_url="http://127.0.0.1:3050/v1",
            thinking="disabled",
            reasoning_effort="",
        )
        self.assertEqual(
            mimo_off["extra_body"]["thinking"],
            {"type": "disabled"},
        )

        plain_compat = adapt_chat_kwargs(
            {"model": "qwen2.5:14b", "messages": [], "stream": True},
            base_url="http://127.0.0.1:11434/v1",
            thinking="enabled",
        )
        self.assertNotIn("extra_body", plain_compat)

    def test_turn_director_uses_safe_max_tokens_and_fills_group_mentions(self) -> None:
        captured = []

        def fake_create(**kw):
            captured.append(kw)
            return SimpleNamespace(
                choices=[
                    SimpleNamespace(
                        message=SimpleNamespace(
                            content='{"speakers": [4], "reason": "轮到如月岚补充"}',
                            reasoning_content="thinking briefly",
                        ),
                        finish_reason="stop",
                    )
                ],
                usage=SimpleNamespace(prompt_tokens=100, completion_tokens=30, total_tokens=130),
            )

        client = SimpleNamespace(
            chat=SimpleNamespace(completions=SimpleNamespace(create=fake_create))
        )
        names = {1: "日向彼方", 2: "星川润太郎", 3: "日向结音", 4: "如月岚"}
        plan = select_auto_speakers(
            ai_player_ids=[2, 3, 4],
            player_names=names,
            discuss_messages=[
                ChatMessage(role="player1", content="旁边是我妻子日向结音，大家怎么看？")
            ],
            latest_message="旁边是我妻子日向结音，大家怎么看？",
            max_speakers=2,
            client=client,
            config={"model": "xiaomi/mimo-v2.6-pro", "base_url": "http://127.0.0.1:3050/v1"},
        )
        self.assertEqual(len(captured), 1)
        self.assertGreaterEqual(captured[0]["max_tokens"], 512)
        self.assertEqual(plan.source, "llm_selector")
        self.assertEqual(plan.speakers, [3, 4])

    def test_api_log_redacts_base64_images_without_mutating_caller_messages(self) -> None:
        fake_b64 = "A" * 500
        data_url = f"data:image/jpeg;base64,{fake_b64}"
        msgs = [
            {
                "role": "user",
                "content": [
                    {"type": "text", "text": "看图"},
                    {"type": "image_url", "image_url": {"url": data_url}},
                ],
            }
        ]
        with tempfile.TemporaryDirectory() as tmp:
            req_path = os.path.join(tmp, "req.log")
            usage_path = os.path.join(tmp, "usage.log")
            with patch.object(api_log, "_LOG_PATH", req_path), patch.object(
                api_log, "_USAGE_LOG_PATH", usage_path
            ), patch.object(api_log, "_FILE_HANDLE", None), patch.object(
                api_log, "_USAGE_FILE_HANDLE", None
            ), patch.object(
                api_log, "_DEBUG_ENABLED", True
            ):
                cid = api_log.record_request(
                    "player3", "stream", {"model": "m", "messages": msgs}
                )
                api_log.record_response_done("player3", "stream", cid, "ok")
                api_log.configure_log_paths(
                    debug_log_path=req_path, usage_log_path=usage_path
                )
            with open(req_path, encoding="utf-8") as fh:
                logged = fh.read()
            self.assertIn("<redacted base64 500 chars>", logged)
            self.assertNotIn(fake_b64, logged)
            # Original message must remain untouched for upstream LLM call
            self.assertEqual(msgs[0]["content"][1]["image_url"]["url"], data_url)

    def test_sqlite_session_store_syncs_and_cascades_chapter_digests(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            db = SQLiteStateDB(os.path.join(tmp, "state.db"))
            store = SQLiteSessionStore(tmp, db=db)
            sid = "a" * 32
            store.write(
                sid,
                owner_id="admin",
                created_at=1.0,
                last_seen_at=2.0,
                snapshot={
                    "script_root": "juben",
                    "chapter_digests": {"host": {"0": "第0章冻结摘要内容"}},
                },
            )
            with db._connect() as conn:
                rows = conn.execute(
                    "SELECT actor, act, digest FROM chapter_digests WHERE scope='session' AND scope_id=?",
                    (sid,),
                ).fetchall()
            self.assertEqual(rows, [("host", 0, "第0章冻结摘要内容")])

            store.delete(sid)
            with db._connect() as conn:
                rows_after = conn.execute(
                    "SELECT actor, act, digest FROM chapter_digests WHERE scope='session' AND scope_id=?",
                    (sid,),
                ).fetchall()
            self.assertEqual(rows_after, [])

    def test_anti_spoiler_and_advance_guards_present(self) -> None:
        self.assertIn("严禁只口头宣布", HOST_PROTOCOL_LAYER)
        self.assertIn("防剧透红线", HOST_PROTOCOL_LAYER)
        self.assertIn("严禁只口头宣布", ADVANCE_TOOL["function"]["description"])
        self.assertIn("防剧透红线", SUGGEST_RELATION_BOARD_TOOL["function"]["description"])
        self.assertIn("防剧透红线", NOTES_TOOL["function"]["description"])
        self.assertEqual(room_routes._MEDIA_TYPES.get(".webp"), "image/webp")

    def test_ai_turn_injects_private_notebook_in_trailing_extra_messages(self) -> None:
        service = GameSessionFactory(PROJECT_ROOT).create(script_root="juben")
        service.start_game(1, client=None, config={})
        service.state.set_ai_notebook(3, "核心疑点：凶手可能利用密码锁电脑。")

        captured = {}

        class _CaptureAI:
            def stream_chat(self, history, current_act, on_token, extra_user_messages=None, **kwargs):
                captured["extra"] = list(extra_user_messages or [])
                return "收到"

        service.ai_player_agents[3] = _CaptureAI()
        reply = service.run_ai_turn(3, "日向结音", on_token=lambda _t: None)
        self.assertEqual(reply, "收到")
        joined = "\n".join(str(m.get("content") or "") for m in captured["extra"])
        self.assertIn("核心疑点：凶手可能利用密码锁电脑。", joined)


if __name__ == "__main__":
    unittest.main()
