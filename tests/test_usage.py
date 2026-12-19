"""Tests for model usage logging and read-only statistics endpoints."""
import json
import os
import tempfile
import time
import unittest
from unittest.mock import patch

from fastapi.testclient import TestClient

from deepseek_app import api_log
from deepseek_app.api.app import create_app
from deepseek_app.api.auth import AuthManager, AuthUser
from deepseek_app.usage_stats import (
    build_timeseries,
    query_records,
    summarize_window,
)


PROJECT_ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))


def _record(
    timestamp: float,
    *,
    username: str = "alice",
    status: str = "success",
    total_tokens: int = 100,
    latency_ms: int = 1000,
    actor: str = "host",
    kind: str = "stream",
    model: str = "test-model",
    cache_input_tokens: int = 0,
    error_code: str = "",
) -> dict:
    return {
        "timestamp": timestamp,
        "started_at": timestamp,
        "call_id": f"call-{timestamp}-{status}",
        "endpoint": "chat.completions.create",
        "username": username,
        "actor": actor,
        "kind": kind,
        "model": model,
        "status": status,
        "error_code": error_code,
        "http_status": 429 if error_code == "rate_limited" else None,
        "latency_ms": latency_ms,
        "usage_available": status == "success",
        "input_tokens": total_tokens // 2,
        "output_tokens": total_tokens // 2,
        "cache_input_tokens": cache_input_tokens,
        "total_tokens": total_tokens,
        "legacy": False,
    }


class UsageStatsTests(unittest.TestCase):
    def test_summary_windows_and_previous_period_delta(self) -> None:
        now = 1_750_000_000.0
        records = [
            _record(now - 100, total_tokens=30, latency_ms=100),
            _record(
                now - 200,
                status="error",
                total_tokens=0,
                latency_ms=300,
                error_code="rate_limited",
            ),
            _record(now - 25 * 60 * 60, total_tokens=20, latency_ms=200),
            _record(now - 8 * 24 * 60 * 60, total_tokens=90, latency_ms=900),
        ]

        summary = summarize_window(records, window="24h", now=now)

        self.assertEqual(summary["requests"], 2)
        self.assertEqual(summary["successful_requests"], 1)
        self.assertEqual(summary["failed_requests"], 1)
        self.assertEqual(summary["total_tokens"], 30)
        self.assertEqual(summary["avg_latency_ms"], 200.0)
        self.assertEqual(summary["delta"]["total_tokens_pct"], 50.0)
        self.assertEqual(summary["delta"]["requests_pct"], 100.0)

        no_previous = summarize_window(
            [records[0]],
            window="24h",
            now=now,
        )
        self.assertIsNone(no_previous["delta"]["cache_hit_rate_points"])

        all_time = summarize_window(records, window="all", now=now)
        self.assertEqual(all_time["requests"], 4)
        self.assertEqual(all_time["total_tokens"], 140)
        self.assertIsNone(all_time["from"])

    def test_timeseries_is_zero_filled_and_aligned(self) -> None:
        now = 1_750_000_000.0
        records = [
            _record(now - 60, total_tokens=30, latency_ms=100),
            _record(now - 30 * 60, total_tokens=70, latency_ms=300),
            _record(now - 3 * 24 * 60 * 60, total_tokens=50, latency_ms=500),
        ]

        hourly = build_timeseries(records, window="24h", now=now)
        self.assertEqual(hourly["bucket"], "1h")
        self.assertEqual(len(hourly["points"]), 24)
        self.assertEqual(sum(point["requests"] for point in hourly["points"]), 2)
        self.assertEqual(
            sum(point["total_tokens"] for point in hourly["points"]),
            100,
        )

        daily = build_timeseries(records, window="7d", now=now)
        self.assertEqual(daily["bucket"], "1d")
        self.assertEqual(len(daily["points"]), 7)
        self.assertEqual(sum(point["requests"] for point in daily["points"]), 3)

    def test_records_filter_sort_and_paginate(self) -> None:
        now = 1_750_000_000.0
        records = [
            _record(now - 30, actor="host", total_tokens=10),
            _record(now - 20, actor="player1", total_tokens=30),
            _record(
                now - 10,
                actor="player1",
                status="error",
                total_tokens=0,
                error_code="timeout",
            ),
        ]

        result = query_records(
            records,
            window="24h",
            page=1,
            size=1,
            actor="player1",
            sort="timestamp",
            order="desc",
            now=now,
        )
        self.assertEqual(result["total"], 2)
        self.assertEqual(len(result["items"]), 1)
        self.assertEqual(result["items"][0]["status"], "error")

        errors = query_records(
            records,
            window="24h",
            status="error",
            now=now,
        )
        self.assertEqual(errors["total"], 1)
        self.assertEqual(errors["items"][0]["error_code"], "timeout")

    def test_usage_log_records_success_failure_and_legacy_rows(self) -> None:
        class RateLimited(Exception):
            status_code = 429

        with tempfile.TemporaryDirectory() as tmp:
            path = os.path.join(tmp, "api_usage.log")
            with (
                patch.object(api_log, "_USAGE_LOG_PATH", path),
                patch.object(api_log, "_USAGE_FILE_HANDLE", None),
                patch.object(api_log, "_USAGE_CACHE", {}),
            ):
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
                    usage={
                        "prompt_tokens": 20,
                        "completion_tokens": 10,
                        "prompt_cache_hit_tokens": 5,
                        "total_tokens": 30,
                    },
                )

                failed_id = api_log.record_request(
                    "player1",
                    "stream",
                    {"model": "test-model"},
                )
                api_log.record_response_done(
                    "player1",
                    "stream",
                    failed_id,
                    "",
                    error=RateLimited("rate limit"),
                )
                api_log.close()

                records = api_log.read_usage_records(path)

            self.assertEqual(len(records), 2)
            success = records[0]
            failure = records[1]
            self.assertEqual(success["status"], "success")
            self.assertTrue(success["usage_available"])
            self.assertEqual(success["cache_input_tokens"], 5)
            self.assertIsNotNone(success["latency_ms"])
            self.assertEqual(failure["status"], "error")
            self.assertEqual(failure["error_code"], "rate_limited")
            self.assertEqual(failure["http_status"], 429)
            self.assertFalse(failure["usage_available"])

            with open(path, "a", encoding="utf-8") as handle:
                handle.write(
                    json.dumps(
                        {
                            "timestamp": "2026-09-19 00:00:00.000",
                            "call_id": "legacy",
                            "actor": "host",
                            "kind": "stream",
                            "model": "old-model",
                            "input_tokens": 1,
                            "output_tokens": 2,
                            "cache_input_tokens": 3,
                            "total_tokens": 6,
                        }
                    )
                    + "\n"
                )
            legacy = api_log.read_usage_records(path)[-1]
            self.assertTrue(legacy["legacy"])
            self.assertEqual(legacy["status"], "success")
            self.assertIsNone(legacy["latency_ms"])


class UsageApiTests(unittest.TestCase):
    def _app(self, tmp):
        auth = AuthManager(
            users={
                "alice": AuthUser(username="alice", role="user"),
                "admin": AuthUser(username="admin", role="admin"),
            },
            passwords={"alice": "alice-password", "admin": "admin-password"},
            idle_seconds=3600,
            absolute_seconds=7200,
            max_failures=5,
            window_seconds=300,
        )
        return create_app(tmp, config={}, auth=auth)

    def test_all_logged_in_users_can_query_usage(self) -> None:
        now = time.time()
        records = [
            _record(now - 60, total_tokens=90),
            _record(now - 120, status="error", total_tokens=0),
        ]
        with tempfile.TemporaryDirectory() as tmp:
            app = self._app(tmp)
            with TestClient(app) as client:
                self.assertEqual(
                    client.get("/api/v1/usage/summary").status_code,
                    401,
                )
                logged_in = client.post(
                    "/api/v1/auth/login",
                    json={
                        "username": "alice",
                        "password": "alice-password",
                    },
                )
                self.assertEqual(logged_in.status_code, 200, logged_in.text)

                with patch(
                    "deepseek_app.api.usage_routes.read_usage_records",
                    return_value=records,
                ):
                    summary = client.get(
                        "/api/v1/usage/summary?window=24h"
                    )
                    self.assertEqual(summary.status_code, 200, summary.text)
                    body = summary.json()
                    self.assertEqual(body["requests"], 2)
                    self.assertEqual(body["failed_requests"], 1)
                    self.assertIn("from", body)
                    self.assertNotIn("from_", body)

                    timeseries = client.get(
                        "/api/v1/usage/timeseries?window=7d"
                    )
                    self.assertEqual(timeseries.status_code, 200)
                    self.assertEqual(timeseries.json()["bucket"], "1d")

                    records_response = client.get(
                        "/api/v1/usage/records"
                        "?window=24h&status=error&page=1&size=10"
                    )
                    self.assertEqual(records_response.status_code, 200)
                    self.assertEqual(records_response.json()["total"], 1)

    def test_usage_is_scoped_to_current_user_with_admin_override(self) -> None:
        now = time.time()
        records = [
            _record(now - 60, username="alice", total_tokens=90),
            _record(now - 50, username="mimimi", total_tokens=60),
            _record(now - 40, username="", total_tokens=30),
        ]
        with tempfile.TemporaryDirectory() as tmp:
            app = self._app(tmp)
            with TestClient(app) as client:
                alice_login = client.post(
                    "/api/v1/auth/login",
                    json={
                        "username": "alice",
                        "password": "alice-password",
                    },
                )
                self.assertEqual(alice_login.status_code, 200, alice_login.text)

                with patch(
                    "deepseek_app.api.usage_routes.read_usage_records",
                    return_value=records,
                ):
                    own = client.get(
                        "/api/v1/usage/summary?window=all"
                    )
                    self.assertEqual(own.status_code, 200, own.text)
                    self.assertEqual(own.json()["requests"], 1)
                    self.assertEqual(own.json()["total_tokens"], 90)
                    self.assertEqual(own.json()["available_users"], ["alice"])

                    forbidden = client.get(
                        "/api/v1/usage/records?window=all&username=mimimi"
                    )
                    self.assertEqual(forbidden.status_code, 403, forbidden.text)

                client.post("/api/v1/auth/logout", json={})
                admin_login = client.post(
                    "/api/v1/auth/login",
                    json={
                        "username": "admin",
                        "password": "admin-password",
                    },
                )
                self.assertEqual(admin_login.status_code, 200, admin_login.text)

                with patch(
                    "deepseek_app.api.usage_routes.read_usage_records",
                    return_value=records,
                ):
                    all_users = client.get(
                        "/api/v1/usage/summary?window=all"
                    )
                    self.assertEqual(all_users.status_code, 200, all_users.text)
                    self.assertEqual(all_users.json()["requests"], 3)
                    self.assertEqual(
                        all_users.json()["available_users"],
                        ["alice", "mimimi"],
                    )

                    one_user = client.get(
                        "/api/v1/usage/summary?window=all&username=mimimi"
                    )
                    self.assertEqual(one_user.status_code, 200, one_user.text)
                    self.assertEqual(one_user.json()["requests"], 1)
                    self.assertEqual(one_user.json()["total_tokens"], 60)

                    records_page = client.get(
                        "/api/v1/usage/records?window=all&username=mimimi"
                    )
                    self.assertEqual(records_page.status_code, 200)
                    self.assertEqual(records_page.json()["total"], 1)
                    self.assertEqual(
                        records_page.json()["items"][0]["username"],
                        "mimimi",
                    )


if __name__ == "__main__":
    unittest.main()
