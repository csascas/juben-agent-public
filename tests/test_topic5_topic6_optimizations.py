"""Unit and API tests for Round 4 optimizations:
- Topic 4.2: Manual advance safety valve (single-player & room owner-only)
- Topic 5: 3-tier model routing & ProviderProfile capability auto-degradation
- Topic 6: Room cancel_event propagation, Hot/Cold LRU cache with lazy restore,
  and tier/scope/cache-hit-rate/compaction-savings observability.
"""
from __future__ import annotations

import os
import tempfile
import threading
import time
import unittest
from types import SimpleNamespace
from unittest.mock import patch

from fastapi.testclient import TestClient

from deepseek_app import api_log
from deepseek_app.api.app import create_app
from deepseek_app.api.auth import AuthManager
from deepseek_app.api.registry import SessionRegistry
from deepseek_app.application.room_service import RoomManager
from deepseek_app.application.session import GameSessionFactory
from deepseek_app.config import resolve_tier_config
from deepseek_app.llm import (
    adapt_chat_kwargs,
    clear_provider_capability_cache,
    create_chat_completion,
    resolve_provider_profile,
)
from deepseek_app.usage_stats import build_timeseries, summarize_window

PROJECT_ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))


class _BadRequestError(RuntimeError):
    def __init__(self, message: str, status_code: int = 400) -> None:
        super().__init__(message)
        self.status_code = status_code


class _FakeCompletions:
    def __init__(self, handler) -> None:
        self._handler = handler
        self.calls = []

    def create(self, **kwargs):
        self.calls.append(dict(kwargs))
        return self._handler(kwargs)


class _FakeClient:
    def __init__(self, handler) -> None:
        self.completions = _FakeCompletions(handler)
        self.chat = SimpleNamespace(completions=self.completions)


def _ok_completion(text: str = "ok"):
    return SimpleNamespace(
        choices=[
            SimpleNamespace(
                message=SimpleNamespace(content=text, tool_calls=None),
                finish_reason="stop",
            )
        ],
        usage=SimpleNamespace(
            prompt_tokens=100,
            completion_tokens=20,
            prompt_cache_hit_tokens=80,
            total_tokens=120,
        ),
    )


class Topic5ModelTieringAndProviderTests(unittest.TestCase):
    def setUp(self) -> None:
        clear_provider_capability_cache()

    def tearDown(self) -> None:
        clear_provider_capability_cache()

    def test_resolve_tier_config_inherits_and_protects_cross_origin_keys(self) -> None:
        cfg = {
            "api_key": "sk-main",
            "base_url": "https://api.deepseek.com",
            "model": "deepseek-reasoner",
            "thinking": "enabled",
            "reasoning_effort": "high",
            "player_model": "deepseek-chat",
            "player_thinking": "disabled",
            "utility_model": "gpt-4o-mini",
            "utility_base_url": "https://api.openai.com/v1",
            "utility_api_key": "",
        }
        host = resolve_tier_config(cfg, "host")
        self.assertEqual(host["model"], "deepseek-reasoner")
        self.assertEqual(host["thinking"], "enabled")
        self.assertEqual(host["api_key"], "sk-main")

        player = resolve_tier_config(cfg, "player")
        self.assertEqual(player["model"], "deepseek-chat")
        self.assertEqual(player["thinking"], "disabled")
        # Same origin -> safely inherits main key
        self.assertEqual(player["api_key"], "sk-main")

        utility = resolve_tier_config(cfg, "utility")
        self.assertEqual(utility["model"], "gpt-4o-mini")
        self.assertEqual(utility["thinking"], "disabled")
        self.assertEqual(utility["reasoning_effort"], "")
        # Different origin with empty utility_api_key -> MUST NOT leak main api_key
        self.assertEqual(utility["api_key"], "")

    def test_provider_dialect_adaptation_for_deepseek_openai_compatible(self) -> None:
        ds_kw = adapt_chat_kwargs(
            {"model": "deepseek-chat", "messages": [], "stream": True},
            base_url="https://api.deepseek.com",
            thinking="enabled",
            reasoning_effort="high",
        )
        self.assertIn("extra_body", ds_kw)
        self.assertEqual(ds_kw["extra_body"]["thinking"]["type"], "enabled")
        self.assertEqual(ds_kw["stream_options"], {"include_usage": True})

        oa_kw = adapt_chat_kwargs(
            {"model": "o3-mini", "messages": [], "stream": False},
            base_url="https://api.openai.com/v1",
            thinking="enabled",
            reasoning_effort="xhigh",
        )
        self.assertNotIn("extra_body", oa_kw)
        self.assertEqual(oa_kw["reasoning_effort"], "high")
        self.assertNotIn("stream_options", oa_kw)

        compat_kw = adapt_chat_kwargs(
            {"model": "qwen2.5:14b", "messages": [], "stream": True},
            base_url="http://127.0.0.1:11434/v1",
            thinking="enabled",
        )
        self.assertNotIn("extra_body", compat_kw)
        self.assertNotIn("reasoning_effort", compat_kw)
        self.assertEqual(compat_kw["stream_options"], {"include_usage": True})

    def test_provider_auto_degrades_and_caches_unsupported_params_on_400(self) -> None:
        def handler(kw):
            if "stream_options" in kw:
                raise _BadRequestError("Unrecognized request argument: stream_options", 400)
            if "extra_body" in kw and "thinking" in (kw["extra_body"] or {}):
                raise _BadRequestError("Unknown field: extra_body.thinking", 400)
            return _ok_completion("adapted-ok")

        client = _FakeClient(handler)
        cfg = {
            "base_url": "https://api.deepseek.com",
            "model": "deepseek-chat",
            "api_dialect": "deepseek",
            "thinking": "enabled",
        }
        resp1 = create_chat_completion(
            client,
            {"model": "deepseek-chat", "messages": [{"role": "user", "content": "hi"}], "stream": True},
            config=cfg,
        )
        self.assertEqual(resp1.choices[0].message.content, "adapted-ok")
        # 1st fails stream_options, 2nd fails extra_body.thinking, 3rd succeeds
        self.assertEqual(len(client.completions.calls), 3)

        # Cached profile now knows both are unsupported -> next call succeeds on 1st attempt!
        profile = resolve_provider_profile("https://api.deepseek.com", "deepseek-chat", "deepseek")
        self.assertFalse(profile.supports_stream_options)
        self.assertFalse(profile.supports_extra_thinking)

        resp2 = create_chat_completion(
            client,
            {"model": "deepseek-chat", "messages": [{"role": "user", "content": "hi2"}], "stream": True},
            config=cfg,
        )
        self.assertEqual(resp2.choices[0].message.content, "adapted-ok")
        self.assertEqual(len(client.completions.calls), 4)

    def test_config_api_persists_tiered_routing_without_leaking_keys(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            app = create_app(tmp, client=None, config={}, local_mode=True)
            with TestClient(app) as client:
                saved = client.post(
                    "/api/v1/config",
                    json={
                        "base_url": "https://api.deepseek.com",
                        "api_key": "sk-main-secret",
                        "model": "deepseek-reasoner",
                        "api_dialect": "auto",
                        "player_model": "deepseek-chat",
                        "player_thinking": "disabled",
                        "player_base_url": "https://api.openai.com/v1",
                        "player_api_key": "sk-player-secret",
                        "utility_model": "gpt-4o-mini",
                        "utility_api_dialect": "openai",
                    },
                )
                self.assertEqual(saved.status_code, 200, saved.text)
                detail = client.get("/api/v1/config")
                self.assertEqual(detail.status_code, 200)
                body = detail.json()
                self.assertTrue(body["api_key_set"])
                self.assertTrue(body["player_api_key_set"])
                self.assertFalse(body["utility_api_key_set"])
                self.assertEqual(body["player_model"], "deepseek-chat")
                self.assertEqual(body["player_thinking"], "disabled")
                self.assertEqual(body["utility_model"], "gpt-4o-mini")
                self.assertEqual(body["utility_api_dialect"], "openai")
                self.assertNotIn("sk-main-secret", detail.text)
                self.assertNotIn("sk-player-secret", detail.text)

                # Invalid dialect rejected cleanly
                bad = client.post(
                    "/api/v1/config",
                    json={"api_dialect": "unsupported-dialect"},
                )
                self.assertEqual(bad.status_code, 400)
                self.assertEqual(bad.json()["error"]["code"], "invalid_api_dialect")


class Topic4And6RuntimeGovernanceTests(unittest.TestCase):
    def _build_auth_app(self, tmp: str, *, max_hot_sessions: int = 32, max_hot_rooms: int = 32):
        auth_path = os.path.join(tmp, "auth.json")
        with open(auth_path, "w", encoding="utf-8") as fh:
            fh.write(
                '{"sessions":{"idle_minutes":60,"absolute_hours":12},'
                '"login":{"max_failures":10,"window_minutes":15},'
                '"users":{"alice":{"password":"pw","role":"admin"},'
                '"bob":{"password":"pw","role":"user"}}}'
            )
        auth = AuthManager.from_file(auth_path)
        factory = GameSessionFactory(PROJECT_ROOT)
        registry = SessionRegistry(
            factory,
            tmp,
            client=None,
            config={},
            max_hot_sessions=max_hot_sessions,
        )
        rooms = RoomManager(
            PROJECT_ROOT,
            factory,
            storage_root=tmp,
            client=None,
            config={},
            max_hot_rooms=max_hot_rooms,
        )
        app = create_app(
            PROJECT_ROOT,
            registry=registry,
            room_manager=rooms,
            auth=auth,
            client=None,
            config={},
        )
        return app, registry, rooms

    @staticmethod
    def _login(client: TestClient, username: str) -> None:
        resp = client.post(
            "/api/v1/auth/login",
            json={"username": username, "password": "pw"},
        )
        assert resp.status_code == 200, resp.text

    def test_manual_advance_single_player_and_room_owner_only(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            app, registry, _rooms = self._build_auth_app(tmp)
            with TestClient(app) as alice, TestClient(app) as bob:
                self._login(alice, "alice")
                self._login(bob, "bob")

                # Single-player manual advance
                sid = alice.post("/api/v1/sessions", json={}).json()["session_id"]
                self.assertEqual(
                    alice.post(f"/api/v1/sessions/{sid}/start", json={"human_pid": 1}).status_code,
                    200,
                )
                rec = registry.get(sid)
                rec.service.state.bump_hint_level(3)
                self.assertEqual(rec.service.state.hint_level, 1)

                adv = alice.post(
                    f"/api/v1/sessions/{sid}/advance",
                    json={"reason": "卡关测试放行"},
                )
                self.assertEqual(adv.status_code, 200, adv.text)
                data = adv.json()
                self.assertEqual(data["previous_act"], 0)
                self.assertEqual(data["current_act"], 1)
                self.assertEqual(data["hint_level"], 0)

                # Multiplayer manual advance: owner-only
                room_id = alice.post("/api/v1/rooms", json={}).json()["room_id"]
                code = alice.post(f"/api/v1/rooms/{room_id}/invitations").json()["code"]
                self.assertEqual(bob.post("/api/v1/rooms/join", json={"code": code}).status_code, 200)
                self.assertEqual(
                    alice.patch(f"/api/v1/rooms/{room_id}/members/me", json={"role": 1, "ready": True}).status_code,
                    200,
                )
                self.assertEqual(
                    bob.patch(f"/api/v1/rooms/{room_id}/members/me", json={"role": 2, "ready": True}).status_code,
                    200,
                )
                self.assertEqual(alice.post(f"/api/v1/rooms/{room_id}/start", json={}).status_code, 200)

                forbidden = bob.post(f"/api/v1/rooms/{room_id}/advance", json={})
                self.assertEqual(forbidden.status_code, 403)

                ok = alice.post(f"/api/v1/rooms/{room_id}/advance", json={"reason": "房主应急"})
                self.assertEqual(ok.status_code, 200, ok.text)
                self.assertEqual(ok.json()["current_act"], 1)

    def test_session_and_room_hot_cold_lru_cache_removes_32_ceiling(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            app, registry, rooms = self._build_auth_app(
                tmp, max_hot_sessions=2, max_hot_rooms=2
            )
            with TestClient(app) as alice:
                self._login(alice, "alice")

                # Create 4 sessions with hot limit = 2 -> zero 429 errors!
                sids = []
                for _ in range(4):
                    res = alice.post("/api/v1/sessions", json={})
                    self.assertEqual(res.status_code, 201, res.text)
                    sids.append(res.json()["session_id"])

                self.assertEqual(registry.hot_count(), 2)
                self.assertEqual(registry.count(), 4)

                # Start the oldest (evicted cold) session -> lazy restore seamlessly!
                listed = alice.get("/api/v1/sessions").json()
                self.assertEqual(len(listed), 4)
                # Listing summaries did not hydrate all 4 into RAM
                self.assertEqual(registry.hot_count(), 2)

                cold_sid = sids[0]
                started = alice.post(
                    f"/api/v1/sessions/{cold_sid}/start",
                    json={"human_pid": 1},
                )
                self.assertEqual(started.status_code, 200, started.text)
                self.assertEqual(registry.hot_count(), 2)

                # Create 4 rooms with hot limit = 2 -> zero 429 errors!
                rids = []
                for _ in range(4):
                    res = alice.post("/api/v1/rooms", json={})
                    self.assertEqual(res.status_code, 201, res.text)
                    rids.append(res.json()["room_id"])
                self.assertEqual(rooms.hot_count(), 2)
                self.assertEqual(rooms.count(), 4)

                room_list = alice.get("/api/v1/rooms").json()
                self.assertEqual(len(room_list), 4)
                self.assertEqual(rooms.hot_count(), 2)

                # Accessing evicted cold room lazily restores it
                cold_room = alice.get(f"/api/v1/rooms/{rids[0]}")
                self.assertEqual(cold_room.status_code, 200)
                self.assertEqual(cold_room.json()["room_id"], rids[0])
                self.assertEqual(rooms.hot_count(), 2)

    def test_room_turn_cancel_propagates_to_running_generation(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            app, _registry, rooms = self._build_auth_app(tmp)
            with TestClient(app) as alice:
                self._login(alice, "alice")
                room_id = alice.post("/api/v1/rooms", json={}).json()["room_id"]
                alice.patch(f"/api/v1/rooms/{room_id}/members/me", json={"role": 1, "ready": True})
                alice.post(f"/api/v1/rooms/{room_id}/start", json={})

                started_evt = threading.Event()
                cancelled_seen = threading.Event()

                class _SlowHostAgent:
                    def stream_chat(
                        self,
                        history,
                        current_act,
                        on_token,
                        extra_user_messages=None,
                        discuss_snapshot=None,
                        cancel_event=None,
                        chapter_events_in_history=False,
                    ):
                        on_token("第一段")
                        started_evt.set()
                        deadline = time.time() + 5.0
                        while time.time() < deadline:
                            if cancel_event is not None and cancel_event.is_set():
                                cancelled_seen.set()
                                return {"reply": "第一段", "advance": None}
                            time.sleep(0.02)
                        return {"reply": "超时未取消", "advance": None}

                rec = rooms._room(room_id, "alice")
                rec.service.host_agent = _SlowHostAgent()

                holder = {}

                def run_turn():
                    holder["result"] = rooms.host_turn(
                        room_id, "alice", message="测试中止"
                    )

                worker = threading.Thread(target=run_turn)
                worker.start()
                self.assertTrue(started_evt.wait(timeout=3.0))

                cancel_resp = alice.post(f"/api/v1/rooms/{room_id}/turns/cancel")
                self.assertEqual(cancel_resp.status_code, 200, cancel_resp.text)
                self.assertTrue(cancel_resp.json()["cancelled"])

                worker.join(timeout=3.0)
                self.assertTrue(cancelled_seen.is_set())
                self.assertTrue(holder["result"].get("cancelled"))

    def test_usage_observability_tier_scope_cache_curve_and_compaction_savings(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            usage_path = os.path.join(tmp, "api_usage.log")
            with (
                patch.object(api_log, "_USAGE_LOG_PATH", usage_path),
                patch.object(api_log, "_USAGE_FILE_HANDLE", None),
            ):
                api_log._USAGE_CACHE.clear()
                with api_log.usage_user_scope("alice"), api_log.usage_game_scope("session", "abc12345"):
                    c1 = api_log.record_request("host", "stream", {"model": "deepseek-reasoner"})
                    api_log.record_response_done(
                        "host",
                        "stream",
                        c1,
                        "ok",
                        usage={"prompt_tokens": 1000, "prompt_cache_hit_tokens": 800, "completion_tokens": 200, "total_tokens": 1200},
                    )
                    c2 = api_log.record_request("player2", "stream", {"model": "deepseek-chat"})
                    api_log.record_response_done(
                        "player2",
                        "stream",
                        c2,
                        "ok",
                        usage={"prompt_tokens": 500, "prompt_cache_hit_tokens": 300, "completion_tokens": 100, "total_tokens": 600},
                    )
                    c3 = api_log.record_request("host", "context_compress", {"model": "deepseek-chat"})
                    api_log.record_response_done(
                        "host",
                        "context_compress",
                        c3,
                        "summary",
                        usage={"prompt_tokens": 400, "prompt_cache_hit_tokens": 0, "completion_tokens": 100, "total_tokens": 500},
                        compaction_saved_tokens=3200,
                    )
                api_log.close()

                records = api_log.read_usage_records(usage_path)
                self.assertEqual(len(records), 3)
                self.assertEqual(records[0]["provider_tier"], "host")
                self.assertEqual(records[1]["provider_tier"], "player")
                self.assertEqual(records[2]["provider_tier"], "utility")
                self.assertTrue(records[0]["scope_id"].startswith("session:"))
                # Raw session id must not appear in log
                self.assertNotIn("abc12345", records[0]["scope_id"])

                summary = summarize_window(records, window="all")
                self.assertEqual(summary["compaction_saved_tokens"], 3200)
                self.assertGreater(summary["estimated_cost_cny"], 0.0)
                by_tier = {row["tier"]: row for row in summary["by_tier"]}
                self.assertEqual(by_tier["host"]["requests"], 1)
                self.assertEqual(by_tier["player"]["requests"], 1)
                self.assertEqual(by_tier["utility"]["requests"], 1)
                self.assertEqual(len(summary["by_scope"]), 1)
                self.assertEqual(summary["by_scope"][0]["compaction_saved_tokens"], 3200)

                ts = build_timeseries(records, window="24h")
                self.assertTrue(any(pt["cache_hit_rate"] > 0 for pt in ts["points"]))


if __name__ == "__main__":
    unittest.main()
