"""Tests for upstream API key/quota error classification, runtime health tracking, and /config/test."""
from __future__ import annotations

import json
import os
import tempfile
import unittest
from types import SimpleNamespace
from unittest.mock import patch

from fastapi.testclient import TestClient

from deepseek_app.api.app import create_app
from deepseek_app.api.auth import AuthManager, AuthUser
from deepseek_app.api.registry import SessionRegistry
from deepseek_app.api_log import classify_error, public_error_message
from deepseek_app.application.room_service import RoomManager
from deepseek_app.application.session import GameSessionFactory
from deepseek_app.llm import (
    clear_provider_capability_cache,
    clear_provider_health,
    create_chat_completion,
    get_provider_health,
    probe_llm_connection,
)
from juben_killer.agents import _should_fallback_stream_to_non_stream

PROJECT_ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))


class _HttpError(Exception):
    def __init__(self, status_code: int, message: str) -> None:
        super().__init__(message)
        self.status_code = status_code


class _FailingClient:
    def __init__(self, exc: Exception) -> None:
        self._exc = exc
        self.calls = 0
        self.chat = SimpleNamespace(
            completions=SimpleNamespace(create=self._create)
        )

    def _create(self, **kwargs):
        self.calls += 1
        raise self._exc


class _OkClient:
    def __init__(self) -> None:
        self.calls = 0
        self.chat = SimpleNamespace(
            completions=SimpleNamespace(create=self._create)
        )

    def _create(self, **kwargs):
        self.calls += 1
        return SimpleNamespace(
            choices=[SimpleNamespace(message=SimpleNamespace(content="ok"))]
        )


class _FailingAgent:
    def __init__(self, exc: Exception) -> None:
        self._exc = exc
        self.calls = 0

    def stream_chat(self, *args, **kwargs):
        self.calls += 1
        raise self._exc

    def stream_reply(self, *args, **kwargs):
        self.calls += 1
        raise self._exc


class ProviderHealthTests(unittest.TestCase):
    def setUp(self) -> None:
        clear_provider_health()
        clear_provider_capability_cache()

    def tearDown(self) -> None:
        clear_provider_health()
        clear_provider_capability_cache()

    def test_classify_error_distinguishes_quota_auth_and_rate_limit(self) -> None:
        err_402 = _HttpError(402, "Error code: 402 - Insufficient Balance")
        self.assertEqual(classify_error(err_402), ("insufficient_quota", 402))
        self.assertIn("余额", public_error_message(err_402))

        err_429_quota = _HttpError(
            429, "You exceeded your current quota, please check your billing details."
        )
        self.assertEqual(classify_error(err_429_quota), ("insufficient_quota", 429))

        err_429_rate = _HttpError(429, "Rate limit reached for requests per min")
        self.assertEqual(classify_error(err_429_rate), ("rate_limited", 429))

        err_401 = _HttpError(401, "Incorrect API key provided")
        self.assertEqual(classify_error(err_401), ("authentication_error", 401))
        self.assertIn("API Key", public_error_message(err_401))

    def test_stream_fallback_skips_402_and_quota_errors(self) -> None:
        self.assertFalse(
            _should_fallback_stream_to_non_stream(_HttpError(402, "Insufficient Balance"))
        )
        self.assertFalse(
            _should_fallback_stream_to_non_stream(
                RuntimeError("exceeded your current quota")
            )
        )
        self.assertFalse(
            _should_fallback_stream_to_non_stream(_HttpError(401, "invalid_api_key"))
        )

    def test_create_chat_completion_and_probe_update_health_state(self) -> None:
        cfg = {
            "base_url": "https://api.deepseek.com",
            "api_key": "sk-dead-key",
            "model": "deepseek-chat",
        }
        snap = get_provider_health(cfg, client=object())
        self.assertEqual(snap["api_status"], "unknown")

        failing = _FailingClient(_HttpError(402, "Insufficient Balance"))
        with self.assertRaises(_HttpError):
            create_chat_completion(
                failing,
                {"model": "deepseek-chat", "messages": [{"role": "user", "content": "hi"}]},
                config=cfg,
            )
        snap = get_provider_health(cfg, client=failing)
        self.assertEqual(snap["api_status"], "quota_error")
        self.assertEqual(snap["api_error_code"], "insufficient_quota")
        self.assertTrue(snap["api_error_message"])

        # Changing the key yields a fresh fingerprint (no stale quota error)
        new_cfg = {**cfg, "api_key": "sk-new-key"}
        self.assertEqual(
            get_provider_health(new_cfg, client=object())["api_status"],
            "unknown",
        )

        # Probe with 401 sets auth_error; subsequent ok probe clears it
        bad_probe = probe_llm_connection(
            new_cfg,
            client=_FailingClient(_HttpError(401, "Invalid API key")),
        )
        self.assertFalse(bad_probe["ok"])
        self.assertEqual(bad_probe["api_status"], "auth_error")
        self.assertEqual(
            get_provider_health(new_cfg, client=object())["api_status"],
            "auth_error",
        )

        ok_probe = probe_llm_connection(new_cfg, client=_OkClient())
        self.assertTrue(ok_probe["ok"])
        self.assertEqual(ok_probe["api_status"], "ok")
        self.assertEqual(
            get_provider_health(new_cfg, client=object())["api_status"],
            "ok",
        )

    def test_sse_turn_quota_error_emits_real_code_and_flips_health(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            cfg = {
                "base_url": "https://api.deepseek.com",
                "api_key": "sk-broke-key",
                "model": "deepseek-chat",
            }
            registry = SessionRegistry(
                GameSessionFactory(PROJECT_ROOT),
                tmp,
                client=object(),
                config=cfg,
            )
            app = create_app(
                PROJECT_ROOT,
                registry=registry,
                client=object(),
                config=cfg,
            )
            with TestClient(app) as client:
                created = client.post("/api/v1/sessions", json={"script_root": "juben"})
                sid = created.json()["session_id"]
                client.post(f"/api/v1/sessions/{sid}/start", json={"human_pid": 1})

                record = registry.get(sid)
                record.service.host_agent = _FailingAgent(
                    _HttpError(402, "Insufficient Balance")
                )

                resp = client.post(
                    f"/api/v1/sessions/{sid}/turns/host/stream",
                    json={"opening": True},
                )
                self.assertEqual(resp.status_code, 200)
                events = [
                    json.loads(line[5:].strip())
                    for line in resp.text.splitlines()
                    if line.startswith("data:")
                ]
                err_events = [e for e in events if e.get("type") == "error"]
                self.assertEqual(len(err_events), 1)
                self.assertEqual(err_events[0]["code"], "insufficient_quota")
                self.assertIn("余额", err_events[0]["message"])

                # /health and /config/status immediately reflect quota_error
                health = client.get("/api/v1/health").json()
                self.assertTrue(health["api_configured"])
                self.assertEqual(health["api_status"], "quota_error")
                self.assertEqual(health["api_error_code"], "insufficient_quota")

                status_body = client.get("/api/v1/config/status").json()
                self.assertEqual(status_body["api_status"], "quota_error")

                # Discuss turn with 401 stops immediately on first AI player (no repeated calls)
                first_ai = _FailingAgent(_HttpError(401, "Invalid API key"))
                second_ai = _FailingAgent(_HttpError(401, "Invalid API key"))
                ai_ids = list(record.service.state.ai_player_ids)
                self.assertGreaterEqual(len(ai_ids), 2)
                record.service.ai_player_agents[ai_ids[0]] = first_ai
                record.service.ai_player_agents[ai_ids[1]] = second_ai

                disc = client.post(
                    f"/api/v1/sessions/{sid}/turns/discuss/stream",
                    json={"content": "大家怎么看", "mode": "all"},
                )
                self.assertEqual(disc.status_code, 200)
                disc_events = [
                    json.loads(line[5:].strip())
                    for line in disc.text.splitlines()
                    if line.startswith("data:")
                ]
                disc_errors = [e for e in disc_events if e.get("type") == "error"]
                self.assertEqual(len(disc_errors), 1)
                self.assertEqual(disc_errors[0]["code"], "authentication_error")
                self.assertEqual(first_ai.calls, 1)
                self.assertEqual(second_ai.calls, 0)

                health_after = client.get("/api/v1/health").json()
                self.assertEqual(health_after["api_status"], "auth_error")

    def test_config_test_endpoint_and_cross_origin_protection(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            cfg = {
                "base_url": "https://api.deepseek.com",
                "api_key": "sk-saved-key",
                "model": "deepseek-chat",
            }
            registry = SessionRegistry(
                GameSessionFactory(PROJECT_ROOT),
                tmp,
                client=object(),
                config=cfg,
            )
            app = create_app(
                PROJECT_ROOT,
                registry=registry,
                client=object(),
                config=cfg,
            )
            with TestClient(app) as client:
                # Cross-origin URL without explicit api_key must be rejected
                blocked = client.post(
                    "/api/v1/config/test",
                    json={"base_url": "https://evil.example.com/v1", "model": "gpt-4o"},
                )
                self.assertEqual(blocked.status_code, 400)
                self.assertEqual(
                    blocked.json()["error"]["code"],
                    "api_key_required_for_new_endpoint",
                )

                with patch(
                    "deepseek_app.api.routes.probe_llm_connection",
                    return_value={
                        "ok": False,
                        "api_status": "quota_error",
                        "error_code": "insufficient_quota",
                        "message": "模型账号余额或额度不足，请充值或更换可用 API Key。",
                        "model": "deepseek-chat",
                        "latency_ms": 42,
                    },
                ):
                    tested = client.post("/api/v1/config/test", json={})
                    self.assertEqual(tested.status_code, 200)
                    body = tested.json()
                    self.assertFalse(body["ok"])
                    self.assertEqual(body["api_status"], "quota_error")
                    self.assertEqual(body["error_code"], "insufficient_quota")

    def test_room_host_turn_quota_error_returns_502_and_broadcasts_turn_error(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            cfg = {
                "base_url": "https://api.deepseek.com",
                "api_key": "sk-room-broke-key",
                "model": "deepseek-chat",
            }
            auth = AuthManager(
                users={
                    "alice": AuthUser(username="alice", role="admin"),
                },
                passwords={"alice": "secret123"},
                idle_seconds=3600,
                absolute_seconds=7200,
                max_failures=10,
                window_seconds=60,
            )
            rooms = RoomManager(
                PROJECT_ROOT,
                GameSessionFactory(PROJECT_ROOT),
                storage_root=tmp,
                client=object(),
                config=cfg,
            )
            app = create_app(
                PROJECT_ROOT,
                room_manager=rooms,
                auth=auth,
                client=object(),
                config=cfg,
            )
            with TestClient(app) as client:
                login = client.post(
                    "/api/v1/auth/login",
                    json={"username": "alice", "password": "secret123"},
                )
                self.assertEqual(login.status_code, 200)
                room = client.post(
                    "/api/v1/rooms", json={"script_root": "juben"}
                ).json()
                room_id = room["room_id"]
                client.patch(
                    f"/api/v1/rooms/{room_id}/members/me",
                    json={"role": 1, "ready": True},
                )
                client.post(f"/api/v1/rooms/{room_id}/start")

                record = rooms._room(room_id, "alice")
                record.service.host_agent = _FailingAgent(
                    _HttpError(402, "Insufficient Balance")
                )

                res = client.post(
                    f"/api/v1/rooms/{room_id}/turns/host",
                    json={"opening": True},
                )
                self.assertEqual(res.status_code, 502)
                self.assertEqual(res.json()["error"]["code"], "insufficient_quota")

                # Verify turn.error event was broadcast so clients exit turnActive
                sub = record.events.subscribe(after_seq=0)
                try:
                    turn_errors = [e for e in sub.replay if e.type == "turn.error"]
                finally:
                    record.events.unsubscribe(sub)
                self.assertTrue(turn_errors)
                self.assertEqual(turn_errors[-1].data["code"], "insufficient_quota")

                health = client.get("/api/v1/health").json()
                self.assertEqual(health["api_status"], "quota_error")


if __name__ == "__main__":
    unittest.main()
