"""Comprehensive tests for Topic 1 (Context/Memory/Multimodal/SQLite WAL) and Topic 2 (Host & AI Player Tool Suites)."""
from __future__ import annotations

import copy
import io
import json
import os
import sqlite3
import tempfile
import unittest
from types import SimpleNamespace
from typing import Any, Dict, List, Optional, Tuple

from fastapi.testclient import TestClient
from PIL import Image

from deepseek_app.api import create_app
from deepseek_app.api.auth import AuthManager
from deepseek_app.api.registry import SessionRegistry
from deepseek_app.application.context_compression import (
    TokenCalibrationTracker,
    estimate_message_tokens,
)
from deepseek_app.application.game_service import GameService
from deepseek_app.application.history import build_actor_history, coalesce_user_messages
from deepseek_app.application.persistence import GamePersistenceService
from deepseek_app.application.room_service import RoomManager
from deepseek_app.application.session import GameSessionFactory
from deepseek_app.storage import (
    DEFAULT_DB_NAME,
    SQLiteRoomStore,
    SQLiteSaveStore,
    SQLiteSessionStore,
    SQLiteStateDB,
)
from juben_killer.agents import AIPlayerAgent, HostAgent, PLAYER_TOOL_MAX_ROUNDS
from juben_killer.game_save import GameSaveStore
from juben_killer.game_state import GameState
from juben_killer.multimodal import is_vision_supported, reset_vision_cache


PROJECT_ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))


class _RichFakeScript:
    """Fake ScriptBundle with multi-act host/player texts and real temp images."""

    def __init__(self, temp_dir: str, max_act: int = 5) -> None:
        self.max_act = max_act
        self.player_ids = [1, 2, 3]
        self._dir = temp_dir
        self._img1 = os.path.join(temp_dir, "clue_p1_act0.png")
        self._img2 = os.path.join(temp_dir, "clue_p2_act0.png")
        self._img_future = os.path.join(temp_dir, "clue_p2_act3.png")
        for path, color in (
            (self._img1, (200, 40, 40)),
            (self._img2, (40, 200, 40)),
            (self._img_future, (40, 40, 200)),
        ):
            img = Image.new("RGB", (64, 64), color)
            img.save(path, format="PNG")

    def host_text(self, act: int) -> str:
        if act == 4:
            return "第 4 章主持人剧本：隐藏密室的钥匙在钟表后面。"
        return f"第 {act} 章主持人剧本：关键推理点 K{act}。"

    def player_text(self, pid: int, act: int) -> str:
        if pid == 2 and act == 3:
            return "玩家2第3章秘密：我是当晚最后离开书房的人。"
        return f"玩家{pid}第 {act} 章剧本：你的线索 P{pid}-{act}。"

    def player_name_hint(self, pid: int) -> str:
        return {1: "陆青", 2: "苏晚", 3: "陈恪"}.get(pid, f"角色{pid}")

    def host_system_prompt(self) -> str:
        return "你是剧本杀主持人。"

    def player_system_prompt(self, _pid: int) -> str:
        return "你是剧本杀玩家。"

    def player_image_entries(self, pid: int, act: int) -> List[Tuple[str, str]]:
        if pid == 1 and act == 0:
            return [("1.png", self._img1)]
        if pid == 2 and act == 0:
            return [("map.png", self._img2)]
        if pid == 2 and act == 3:
            return [("secret.png", self._img_future)]
        return []


def _make_chunk(content: str = "", tool_calls=None, finish_reason=None, usage=None):
    delta = SimpleNamespace(
        content=content or None,
        reasoning_content=None,
        tool_calls=tool_calls,
    )
    choice = SimpleNamespace(delta=delta, finish_reason=finish_reason)
    return SimpleNamespace(choices=[choice], usage=usage)


def _make_non_stream_resp(content: str = "", tool_calls=None, prompt_tokens: int = 0):
    msg = SimpleNamespace(
        content=content,
        reasoning_content="",
        tool_calls=tool_calls or [],
    )
    choice = SimpleNamespace(message=msg, finish_reason="tool_calls" if tool_calls else "stop")
    usage = (
        SimpleNamespace(prompt_tokens=prompt_tokens, completion_tokens=16)
        if prompt_tokens > 0
        else None
    )
    return SimpleNamespace(choices=[choice], usage=usage)


def _make_tc_delta(index: int, call_id: str, name: str, arguments: str):
    return SimpleNamespace(
        index=index,
        id=call_id,
        function=SimpleNamespace(name=name, arguments=arguments),
    )


class Topic1MemoryAndStorageTests(unittest.TestCase):
    def setUp(self) -> None:
        reset_vision_cache()

    def tearDown(self) -> None:
        reset_vision_cache()

    def test_sqlite_wal_and_legacy_json_import(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            # Write legacy JSON session & room manifests before opening SQLite stores
            sessions_dir = os.path.join(tmp, "api_sessions")
            rooms_dir = os.path.join(tmp, "api_rooms")
            os.makedirs(sessions_dir, exist_ok=True)
            os.makedirs(rooms_dir, exist_ok=True)

            legacy_sid = "a" * 32
            legacy_rid = "b" * 32
            with open(os.path.join(sessions_dir, f"{legacy_sid}.json"), "w", encoding="utf-8") as f:
                json.dump(
                    {
                        "version": 1,
                        "session_id": legacy_sid,
                        "owner_id": "alice",
                        "created_at": 1.0,
                        "last_seen_at": 2.0,
                        "snapshot": {"script_root": "juben"},
                    },
                    f,
                )
            with open(os.path.join(rooms_dir, f"{legacy_rid}.json"), "w", encoding="utf-8") as f:
                json.dump({"room_id": legacy_rid, "owner_id": "bob", "script_root": "juben"}, f)

            db = SQLiteStateDB(os.path.join(tmp, DEFAULT_DB_NAME))
            # Verify WAL journal mode without leaking an unclosed sqlite3 handle on Windows
            self.assertEqual(db.journal_mode(), "wal")

            session_store = SQLiteSessionStore(tmp, db=db)
            loaded_sessions = session_store.load_all()
            self.assertEqual(len(loaded_sessions), 1)
            self.assertEqual(loaded_sessions[0]["session_id"], legacy_sid)

            room_store = SQLiteRoomStore(tmp, db=db)
            loaded_rooms = room_store.load_all()
            self.assertEqual(len(loaded_rooms), 1)
            self.assertEqual(loaded_rooms[0]["room_id"], legacy_rid)

            # Verify chapter_digests table persistence
            db.upsert_digest("session", legacy_sid, "host", 0, "第0章冻结摘要")
            self.assertEqual(
                db.load_digests("session", legacy_sid),
                {"host": {0: "第0章冻结摘要"}},
            )

            # Verify SQLiteSaveStore scope CRUD & delete_scope
            save_store = SQLiteSaveStore(tmp, scope="session", scope_id=legacy_sid, db=db)
            sid = save_store.save({"current_act": 1}, name="存档1")
            self.assertEqual(len(save_store.list_saves()), 1)
            self.assertEqual(save_store.load(sid)["current_act"], 1)
            save_store.delete_scope()
            self.assertEqual(save_store.list_saves(), [])

    def test_scheme_a_coalescing_and_usage_calibrated_tokens(self) -> None:
        raw = [
            {"role": "user", "content": "[系统提示] 剧本已推进到第 0 章。"},
            {"role": "user", "content": "玩家1(陆青): 我在客厅"},
            {"role": "user", "content": "玩家2(苏晚): 我在花园"},
            {"role": "assistant", "content": "收到，请继续。"},
            {"role": "user", "content": "玩家3(陈恪): 我发现了一把钥匙"},
            {"role": "user", "content": "[工具记录] notes(create) -> 钥匙"},
            {"role": "user", "content": "玩家1(陆青): 钥匙在哪？"},
            {"role": "user", "content": "现在轮到你(玩家2「苏晚」)发言。"},
        ]
        coalesced = coalesce_user_messages(raw)
        # First two ordinary speeches merged; structural markers and trigger prompt NOT merged
        self.assertEqual(len(coalesced), 7)
        self.assertEqual(
            coalesced[1]["content"],
            "玩家1(陆青): 我在客厅\n玩家2(苏晚): 我在花园",
        )
        self.assertTrue(coalesced[4]["content"].startswith("[工具记录]"))
        self.assertTrue(coalesced[6]["content"].startswith("现在轮到你("))

        # Usage-calibrated estimator + tools + multimodal image_url counting
        msgs_text = [{"role": "user", "content": "你好世界"}]
        msgs_img = [
            {
                "role": "user",
                "content": [
                    {"type": "text", "text": "你好世界"},
                    {"type": "image_url", "image_url": {"url": "data:image/png;base64,AAAA"}},
                ],
            }
        ]
        base_tokens = estimate_message_tokens(msgs_text)
        img_tokens = estimate_message_tokens(msgs_img)
        tools_tokens = estimate_message_tokens(
            msgs_text,
            tools=[{"type": "function", "function": {"name": "read_chapter", "description": "Read a chapter"}}],
        )
        self.assertGreater(img_tokens, base_tokens + 200)
        self.assertGreater(tools_tokens, base_tokens)

        tracker = TokenCalibrationTracker()
        self.assertEqual(tracker.ratio_for("host"), 1.0)
        tracker.observe("host", estimated_tokens=100, actual_prompt_tokens=150)
        self.assertGreater(tracker.ratio_for("host"), 1.0)
        self.assertLessEqual(tracker.ratio_for("host"), 1.8)
        calibrated = estimate_message_tokens(
            msgs_text, calibration_ratio=tracker.ratio_for("host")
        )
        self.assertGreaterEqual(calibrated, base_tokens)

    def test_eventized_timeline_and_l2_frozen_chapter_digests(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            script = _RichFakeScript(tmp, max_act=5)
            state = GameState()
            save_store = GameSaveStore(tmp)
            persistence = GamePersistenceService(save_store, state)

            def fake_create(**_kw):
                return _make_non_stream_resp(
                    "【当前幕数】第0章\n【已确认事实】死者死于书房。\n【玩家持证与未公开秘密】无"
                )

            fake_client = SimpleNamespace(
                chat=SimpleNamespace(completions=SimpleNamespace(create=fake_create))
            )
            service = GameService(persistence=persistence, state=state)
            service.set_script(script, "fake")
            service.start_game(human_pid=1, client=fake_client, config={"model": "fake"})

            service.append_discuss("player1", "第0章讨论A")
            # Advance across chapters 0 -> 1 -> 2 -> 3
            service._on_host_advance("答对第0章")
            service.append_discuss("player1", "第1章讨论B")
            service._on_host_advance("答对第1章")
            service._on_host_advance("答对第2章")

            # Generate immutable L2 frozen digest for act 0
            res1 = service.generate_chapter_digest("host", 0)
            self.assertFalse(res1["cached"])
            self.assertIn("死者死于书房", res1["digest"])
            res2 = service.generate_chapter_digest("host", 0)
            self.assertTrue(res2["cached"])

            # Eventized history at act 3 (recent span=2 => acts 2 & 3 hot, act 0 collapsed to digest!)
            ev_hist = service.build_history("host", include_chapter_events=True)
            joined = "\n---\n".join(m["content"] for m in ev_hist)
            self.assertIn("[章节冻结摘要] 第 0 章", joined)
            self.assertNotIn("第0章讨论A", joined)
            self.assertIn("第 2 章主持人剧本", joined)
            self.assertIn("第 3 章主持人剧本", joined)

            # UI session_state must hide chapter_unlock internal events
            ui_msgs = service.session_state()["discuss_messages"]
            self.assertTrue(all("答对" not in m["content"] for m in ui_msgs))
            self.assertEqual([m["content"] for m in ui_msgs], ["第0章讨论A", "第1章讨论B"])

            # Digest persists across snapshot save & restore
            snap = service.build_snapshot()
            self.assertIn("host", snap["chapter_digests"])
            state2 = GameState()
            service2 = GameService(
                persistence=GamePersistenceService(save_store, state2),
                state=state2,
            )
            service2.restore_game(snap, script, fake_client, {"model": "fake"})
            self.assertEqual(state2.get_chapter_digest("host", 0), res1["digest"])

    def test_multimodal_inspect_image_and_graceful_non_vision_degradation(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            script = _RichFakeScript(tmp, max_act=3)
            state = GameState()
            state.set_roles(1, {1: "陆青", 2: "苏晚", 3: "陈恪"})
            state.advance_to(0)
            captured_calls: List[List[Dict[str, Any]]] = []

            class _VisionRejectError(RuntimeError):
                status_code = 400

            def fake_create(**kw):
                msgs = copy.deepcopy(kw["messages"])
                captured_calls.append(msgs)
                if len(captured_calls) == 1:
                    tc = _make_tc_delta(
                        0,
                        "call_img",
                        "inspect_image",
                        json.dumps({"act": 0, "image_name": "1.png", "player_id": 1}),
                    )
                    return iter([_make_chunk(tool_calls=[tc]), _make_chunk(finish_reason="tool_calls")])
                if len(captured_calls) == 2:
                    # First attempt with image_url -> simulate text-only model rejecting vision
                    raise _VisionRejectError("400 Bad Request: unknown variant `image_url`, expected text")
                # Automatic degraded retry succeeds with plain text!
                return iter([_make_chunk(content="收到，模型不支持图片，我按文字线索引导。", finish_reason="stop")])

            client = SimpleNamespace(
                chat=SimpleNamespace(completions=SimpleNamespace(create=fake_create))
            )
            cfg = {"model": "deepseek-text-only", "base_url": "https://api.example.com/v1"}
            host = HostAgent(client=client, config=cfg, script=script, state=state)
            res = host.stream_chat(
                history=[{"role": "user", "content": "玩家1(陆青): 请帮我看看图1"}],
                current_act=0,
                on_token=lambda _t: None,
            )

            self.assertIn("按文字线索引导", res["reply"])
            # Call 2 sent multimodal image_url AFTER role="tool"
            self.assertEqual(captured_calls[1][-2]["role"], "tool")
            self.assertEqual(captured_calls[1][-1]["role"], "user")
            self.assertIsInstance(captured_calls[1][-1]["content"], list)
            # Call 3 retried transparently with stripped plain-text fallback
            self.assertIsInstance(captured_calls[2][-1]["content"], str)
            self.assertIn("已自动降级", captured_calls[2][-1]["content"])
            # Vision cache now remembers this model does not support vision
            self.assertFalse(is_vision_supported(cfg["base_url"], cfg["model"]))


class Topic2HostAndPlayerToolTests(unittest.TestCase):
    def setUp(self) -> None:
        reset_vision_cache()

    def tearDown(self) -> None:
        reset_vision_cache()

    def test_host_unrestricted_read_search_whisper_suggest_and_tool_audit(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            script = _RichFakeScript(tmp, max_act=5)
            state = GameState()
            state.set_roles(1, {1: "陆青", 2: "苏晚", 3: "陈恪"})
            state.advance_to(0)
            captured_tool_results: List[Dict[str, Any]] = []

            round_num = 0

            def fake_create(**kw):
                nonlocal round_num
                round_num += 1
                if round_num == 1:
                    tcs = [
                        _make_tc_delta(0, "c1", "read_chapter", json.dumps({"act": 4})),
                        _make_tc_delta(1, "c2", "search_script", json.dumps({"query": "钟表", "scope": "all"})),
                        _make_tc_delta(
                            2,
                            "c3",
                            "whisper_player",
                            json.dumps({"player_id": 2, "content": "你偷偷看到了怀表"}),
                        ),
                        _make_tc_delta(
                            3,
                            "c4",
                            "suggest_relation_board",
                            json.dumps(
                                {
                                    "summary": "补充陆青与苏晚关系",
                                    "nodes": [{"label": "陆青", "player_id": 1}, {"label": "苏晚", "player_id": 2}],
                                    "edges": [
                                        {
                                            "source_label": "陆青",
                                            "target_label": "苏晚",
                                            "label": "旧相识",
                                            "category": "friend",
                                        }
                                    ],
                                }
                            ),
                        ),
                    ]
                    return iter([_make_chunk(tool_calls=tcs), _make_chunk(finish_reason="tool_calls")])
                # Capture all role="tool" results from round 1
                for m in kw["messages"]:
                    if m.get("role") == "tool":
                        captured_tool_results.append(json.loads(m["content"]))
                return iter([_make_chunk(content="各位请继续讨论。", finish_reason="stop")])

            client = SimpleNamespace(
                chat=SimpleNamespace(completions=SimpleNamespace(create=fake_create))
            )
            host = HostAgent(client=client, config={"model": "fake"}, script=script, state=state)
            res = host.stream_chat(
                history=[{"role": "user", "content": "玩家1(陆青): 请开始"}],
                current_act=0,
                on_token=lambda _t: None,
            )
            self.assertEqual(res["reply"], "各位请继续讨论。")
            self.assertEqual(len(captured_tool_results), 4)
            # 1) read_chapter succeeded on act 4 even when current_act == 0
            self.assertTrue(captured_tool_results[0]["ok"])
            self.assertIn("钟表后面", captured_tool_results[0]["content"])
            # 2) search_script found match in act 4
            self.assertTrue(captured_tool_results[1]["ok"])
            self.assertEqual(captured_tool_results[1]["matches"][0]["act"], 4)
            # 3) whisper_player delivered ONLY to host & player2 (NOT player1 or player3)
            self.assertTrue(captured_tool_results[2]["ok"])
            host_hist = build_actor_history(state, "host", script)
            p1_hist = build_actor_history(state, "player1", script)
            p2_hist = build_actor_history(state, "player2", script)
            p3_hist = build_actor_history(state, "player3", script)
            self.assertTrue(any("怀表" in m["content"] for m in host_hist))
            self.assertTrue(any("怀表" in m["content"] for m in p2_hist))
            self.assertFalse(any("怀表" in m["content"] for m in p1_hist))
            self.assertFalse(any("怀表" in m["content"] for m in p3_hist))
            # 4) tool_audit entries visible ONLY to host
            self.assertTrue(any("[工具记录]" in m["content"] for m in host_hist))
            self.assertFalse(any("[工具记录]" in m["content"] for m in p2_hist))
            # 5) suggest_relation_board stored as pending suggestion
            self.assertTrue(captured_tool_results[3]["ok"])
            suggestions = state.relation_suggestions_snapshot()
            self.assertEqual(len(suggestions), 1)
            self.assertEqual(suggestions[0]["status"], "pending")

    def test_ai_player_tools_anti_spoiler_notebook_and_yield_turn(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            script = _RichFakeScript(tmp, max_act=5)
            state = GameState()
            state.set_roles(1, {1: "陆青", 2: "苏晚", 3: "陈恪"})
            state.advance_to(1)

            seen_tool_results: List[Dict[str, Any]] = []
            round_num = 0

            def fake_create(**kw):
                nonlocal round_num
                round_num += 1
                if round_num == 1:
                    tcs = [
                        # Legal: act 0 <= current_act (1)
                        _make_tc_delta(0, "p1", "read_my_chapter", json.dumps({"act": 0})),
                        # Illegal spoiler attempt: act 3 > current_act (1)
                        _make_tc_delta(1, "p2", "read_my_chapter", json.dumps({"act": 3})),
                        # Illegal image spoiler attempt
                        _make_tc_delta(2, "p3", "inspect_image", json.dumps({"act": 3, "image_name": "secret.png"})),
                        # Write to private AI notebook
                        _make_tc_delta(
                            3,
                            "p4",
                            "my_notebook",
                            json.dumps({"command": "update", "content": "怀疑陈恪隐瞒了时间线"}),
                        ),
                    ]
                    return iter([_make_chunk(tool_calls=tcs), _make_chunk(finish_reason="tool_calls")])
                for m in kw["messages"]:
                    if m.get("role") == "tool":
                        seen_tool_results.append(json.loads(m["content"]))
                return iter([_make_chunk(content="我觉得陈恪的时间线有点可疑。", finish_reason="stop")])

            client = SimpleNamespace(
                chat=SimpleNamespace(completions=SimpleNamespace(create=fake_create))
            )
            ai = AIPlayerAgent(player_id=2, client=client, config={"model": "fake"}, script=script, state=state)
            reply = ai.stream_chat(
                history=[{"role": "user", "content": "玩家1(陆青): 苏晚你怎么看？"}],
                current_act=1,
                on_token=lambda _t: None,
            )
            self.assertEqual(reply, "我觉得陈恪的时间线有点可疑。")
            self.assertTrue(seen_tool_results[0]["ok"])
            self.assertIn("P2-0", seen_tool_results[0]["content"])
            # Spoilers blocked!
            self.assertFalse(seen_tool_results[1]["ok"])
            self.assertFalse(seen_tool_results[2]["ok"])
            # Private notebook persisted on state
            self.assertTrue(seen_tool_results[3]["ok"])
            self.assertEqual(state.get_ai_notebook(2), "怀疑陈恪隐瞒了时间线")

            # Notebook rejects > 1500 chars
            with self.assertRaises(ValueError):
                state.set_ai_notebook(2, "x" * 1501)

            # yield_turn gracefully yields with last_yield_reason and stops immediately
            def yield_create(**_kw):
                tc = _make_tc_delta(0, "y1", "yield_turn", json.dumps({"reason": "赞同刚才的推理"}))
                return iter([_make_chunk(tool_calls=[tc]), _make_chunk(finish_reason="tool_calls")])

            ai_yield = AIPlayerAgent(
                player_id=2,
                client=SimpleNamespace(chat=SimpleNamespace(completions=SimpleNamespace(create=yield_create))),
                config={"model": "fake"},
                script=script,
                state=state,
            )
            yielded_reply = ai_yield.stream_chat(
                history=[],
                current_act=1,
                on_token=lambda _t: None,
            )
            self.assertEqual(yielded_reply, "")
            self.assertEqual(ai_yield.last_yield_reason, "赞同刚才的推理")
            self.assertEqual(PLAYER_TOOL_MAX_ROUNDS, 2)

    def test_api_relation_suggestions_public_whiteboard_and_yield_notice(self) -> None:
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
            with TestClient(app) as alice, TestClient(app) as bob:
                self.assertEqual(
                    alice.post("/api/v1/auth/login", json={"username": "alice", "password": "AlicePass123!"}).status_code,
                    200,
                )
                self.assertEqual(
                    bob.post("/api/v1/auth/login", json={"username": "bob", "password": "BobPass123!"}).status_code,
                    200,
                )

                # --- Single-player session relation suggestion accept/dismiss ---
                sid = alice.post("/api/v1/sessions", json={"script_root": "juben"}).json()["session_id"]
                record = app.state.session_registry.get(sid)
                s1 = record.service.state.add_relation_suggestion(
                    summary="新增两人关系",
                    nodes=[{"label": "甲", "player_id": 1}, {"label": "乙", "player_id": 2}],
                    edges=[{"source_label": "甲", "target_label": "乙", "label": "搭档", "category": "work"}],
                )
                s2 = record.service.state.add_relation_suggestion(summary="待忽略草案")

                listed = alice.get(f"/api/v1/sessions/{sid}/relation-board/suggestions")
                self.assertEqual(listed.status_code, 200)
                self.assertEqual(len(listed.json()), 2)

                accepted = alice.post(f"/api/v1/sessions/{sid}/relation-board/suggestions/{s1['id']}/accept")
                self.assertEqual(accepted.status_code, 200, accepted.text)
                self.assertEqual(accepted.json()["suggestion"]["status"], "accepted")
                self.assertEqual(len(accepted.json()["board"]["nodes"]), 2)
                self.assertEqual(len(accepted.json()["board"]["edges"]), 1)

                dismissed = alice.post(f"/api/v1/sessions/{sid}/relation-board/suggestions/{s2['id']}/dismiss")
                self.assertEqual(dismissed.status_code, 200)
                self.assertEqual(dismissed.json()["status"], "dismissed")

                # --- Multiplayer room Public Whiteboard Notes vs Private Member Notes ---
                room_id = alice.post("/api/v1/rooms", json={"script_root": "juben"}).json()["room_id"]
                inv_code = alice.post(f"/api/v1/rooms/{room_id}/invitations").json()["code"]
                self.assertEqual(bob.post("/api/v1/rooms/join", json={"code": inv_code}).status_code, 200)
                self.assertEqual(
                    alice.patch(f"/api/v1/rooms/{room_id}/members/me", json={"role": 1, "ready": True}).status_code,
                    200,
                )
                self.assertEqual(
                    bob.patch(f"/api/v1/rooms/{room_id}/members/me", json={"role": 2, "ready": True}).status_code,
                    200,
                )
                self.assertEqual(alice.post(f"/api/v1/rooms/{room_id}/start").status_code, 200)

                # Alice creates private note & public whiteboard note
                priv = alice.post(f"/api/v1/rooms/{room_id}/notes", json={"title": "私密推理", "content": "只有Alice看"})
                pub = alice.post(f"/api/v1/rooms/{room_id}/public-notes", json={"title": "公共时间线", "content": "20:00停电"})
                self.assertEqual(priv.status_code, 201)
                self.assertEqual(pub.status_code, 201)

                # Bob sees public whiteboard note, NOT Alice's private note
                bob_priv = bob.get(f"/api/v1/rooms/{room_id}/notes").json()
                bob_pub = bob.get(f"/api/v1/rooms/{room_id}/public-notes").json()
                self.assertEqual(bob_priv, [])
                self.assertEqual(len(bob_pub), 1)
                self.assertEqual(bob_pub[0]["title"], "公共时间线")

                # Room whisper isolation via room_state API
                room_rec = app.state.room_manager._room(room_id, "alice")
                room_rec.service.state.append_whisper(2, "只给玩家2的秘密线索")
                alice_msgs = alice.get(f"/api/v1/rooms/{room_id}").json()["messages"]
                bob_msgs = bob.get(f"/api/v1/rooms/{room_id}").json()["messages"]
                self.assertFalse(any("秘密线索" in m["content"] for m in alice_msgs))
                self.assertTrue(any("秘密线索" in m["content"] for m in bob_msgs))

                # Room AI yield_turn emits graceful system notice instead of error
                ai_pid = room_rec.service.state.ai_player_ids[0]

                class _YieldingAi:
                    last_yield_reason = "目前没有新线索"

                    def stream_chat(self, **_kwargs):
                        return ""

                room_rec.service.ai_player_agents[ai_pid] = _YieldingAi()
                ai_resp = alice.post(
                    f"/api/v1/rooms/{room_id}/turns/ai",
                    json={"player_id": ai_pid},
                )
                self.assertEqual(ai_resp.status_code, 200, ai_resp.text)
                msg = ai_resp.json()["messages"][0]
                self.assertEqual(msg["role"], "system")
                self.assertIn("暂不补充发言", msg["content"])
                self.assertIn("目前没有新线索", msg["content"])


if __name__ == "__main__":
    unittest.main()
