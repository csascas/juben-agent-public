"""Regression tests for request-body logging in the FastAPI composition root."""
import os
import json
import tempfile
import unittest
from unittest.mock import patch

from fastapi.testclient import TestClient
from starlette.concurrency import run_in_threadpool

from deepseek_app import api_log
from deepseek_app.api.app import create_app
from deepseek_app.api.auth import AuthManager, AuthUser


class ApiRequestLogDebugTests(unittest.TestCase):
    def setUp(self) -> None:
        self._tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)
        self.request_log_path = os.path.join(self._tmp.name, "api_requests.log")
        self.usage_log_path = os.path.join(self._tmp.name, "api_usage.log")

        patches = [
            patch.object(api_log, "_LOG_PATH", self.request_log_path),
            patch.object(api_log, "_USAGE_LOG_PATH", self.usage_log_path),
            patch.object(api_log, "_FILE_HANDLE", None),
            patch.object(api_log, "_USAGE_FILE_HANDLE", None),
            patch.object(api_log, "_CALL_META", {}),
            patch.object(api_log, "_pending_chunks", {}),
            patch.object(api_log, "_USAGE_CACHE", {}),
            patch.object(api_log, "_DEBUG_ENABLED", False),
        ]
        for patcher in patches:
            patcher.start()
        for patcher in reversed(patches):
            self.addCleanup(patcher.stop)
        self.addCleanup(api_log.close)

    def _app(self, debug: int):
        return create_app(
            self._tmp.name,
            config={"debug": debug},
            client=object(),
        )

    def test_create_app_enables_full_request_logging_when_debug_is_one(self) -> None:
        self._app(1)
        api_log.record_request(
            "host",
            "stream",
            {
                "model": "test-model",
                "messages": [
                    {"role": "system", "content": "debug request body"},
                ],
                "tools": [{"type": "function", "function": {"name": "advance_script"}}],
                "stream": True,
            },
        )
        api_log.close()

        with open(self.request_log_path, encoding="utf-8") as handle:
            request_log = handle.read()

        self.assertIn("messages=1", request_log)
        self.assertIn('"content": "debug request body"', request_log)
        self.assertIn('"name": "advance_script"', request_log)

    def test_create_app_keeps_request_body_disabled_when_debug_is_zero(self) -> None:
        self._app(0)
        call_id = api_log.record_request(
            "host",
            "stream",
            {
                "model": "test-model",
                "messages": [{"role": "user", "content": "must stay private"}],
                "tools": [{"type": "function", "function": {"name": "advance_script"}}],
                "stream": True,
            },
        )
        api_log.record_response_done(
            "host",
            "stream",
            call_id,
            "ok",
        )
        api_log.close()

        self.assertFalse(os.path.exists(self.request_log_path))
        self.assertTrue(os.path.exists(self.usage_log_path))

    def test_usage_log_records_authenticated_username(self) -> None:
        self._app(0)
        with api_log.usage_user_scope("alice"):
            call_id = api_log.record_request(
                "host",
                "stream",
                {"model": "test-model"},
            )
        api_log.record_response_done(
            "host",
            "stream",
            call_id,
            "ok",
        )
        api_log.close()

        with open(self.usage_log_path, encoding="utf-8") as handle:
            record = json.loads(handle.readline())

        self.assertEqual(record["username"], "alice")

    def test_auth_middleware_propagates_user_to_model_logging_thread(self) -> None:
        auth = AuthManager(
            users={"alice": AuthUser(username="alice", role="user")},
            passwords={"alice": "alice-password"},
            idle_seconds=3600,
            absolute_seconds=7200,
            max_failures=5,
            window_seconds=300,
        )
        app = create_app(
            self._tmp.name,
            config={"debug": 0},
            client=object(),
            auth=auth,
        )

        @app.get("/api/v1/__usage_context")
        async def usage_context() -> dict:
            def record() -> None:
                call_id = api_log.record_request(
                    "host",
                    "stream",
                    {"model": "test-model"},
                )
                api_log.record_response_done(
                    "host",
                    "stream",
                    call_id,
                    "ok",
                )

            await run_in_threadpool(record)
            return {"ok": True}

        with TestClient(app) as client:
            login = client.post(
                "/api/v1/auth/login",
                json={"username": "alice", "password": "alice-password"},
            )
            self.assertEqual(login.status_code, 200, login.text)
            response = client.get("/api/v1/__usage_context")
            self.assertEqual(response.status_code, 200, response.text)

        api_log.close()
        with open(self.usage_log_path, encoding="utf-8") as handle:
            record = json.loads(handle.readline())
        self.assertEqual(record["username"], "alice")


if __name__ == "__main__":
    unittest.main()
