"""HTTP-level authentication and per-user session isolation tests."""
import json
import os
import tempfile
import unittest

from fastapi.testclient import TestClient

from deepseek_app.api.app import create_app
from deepseek_app.api.auth import AuthManager
from deepseek_app.api.registry import SessionRegistry
from deepseek_app.application.session import GameSessionFactory


PROJECT_ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))


AUTH_CONFIG = {
    "sessions": {
        "idle_minutes": 120,
        "absolute_hours": 12,
    },
    "login": {
        "max_failures": 5,
        "window_minutes": 15,
    },
    "users": {
        "admin": {
            "password": "admin-password-secret",
            "role": "admin",
        },
        "alice": {
            "password": "alice-password-secret",
            "role": "user",
        },
        "bob": {
            "password": "bob-password-secret",
            "role": "user",
        },
    },
}


class AuthApiTests(unittest.TestCase):
    """Authentication contract for ``create_app(..., auth=manager)``."""

    def _build_app(self, tmp):
        auth_path = os.path.join(tmp, "auth.json")
        with open(auth_path, "w", encoding="utf-8") as handle:
            json.dump(AUTH_CONFIG, handle, ensure_ascii=False)

        auth = AuthManager.from_file(auth_path)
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
            auth=auth,
        )
        return app

    @staticmethod
    def _login(client, username, password, *, as_json=True):
        if as_json:
            return client.post(
                "/api/v1/auth/login",
                json={"username": username, "password": password},
            )
        return client.post(
            "/api/v1/auth/login",
            data={"username": username, "password": password},
        )

    @staticmethod
    def _session_ids(client):
        response = client.get("/api/v1/sessions")
        if response.status_code != 200:
            raise AssertionError(
                f"GET /api/v1/sessions returned {response.status_code}: "
                f"{response.text}"
            )
        return [item["session_id"] for item in response.json()]

    def test_login_pages_api_guard_and_logout(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            app = self._build_app(tmp)

            with TestClient(app, follow_redirects=False) as client:
                login_page = client.get("/login")
                self.assertEqual(login_page.status_code, 200)
                self.assertTrue(
                    login_page.headers["content-type"].startswith("text/html")
                )

                protected = client.get("/api/v1/sessions")
                self.assertEqual(protected.status_code, 401)
                self.assertEqual(
                    protected.json()["error"]["code"],
                    "authentication_required",
                )

                root = client.get("/")
                self.assertIn(root.status_code, {302, 303, 307, 308})
                self.assertTrue(
                    root.headers["location"].startswith("/login")
                )

            with TestClient(app) as client:
                logged_in = self._login(
                    client,
                    "alice",
                    AUTH_CONFIG["users"]["alice"]["password"],
                )
                self.assertEqual(logged_in.status_code, 200, logged_in.text)

                set_cookie = logged_in.headers.get("set-cookie", "")
                self.assertIn("HttpOnly", set_cookie)
                self.assertRegex(set_cookie, r"(?i)samesite=lax")
                self.assertNotIn(
                    AUTH_CONFIG["users"]["alice"]["password"],
                    logged_in.text,
                )
                self.assertNotIn(
                    AUTH_CONFIG["users"]["alice"]["password"],
                    set_cookie,
                )

                me = client.get("/api/v1/auth/me")
                self.assertEqual(me.status_code, 200)
                self.assertEqual(me.json()["username"], "alice")
                self.assertEqual(me.json()["role"], "user")
                self.assertNotIn(
                    AUTH_CONFIG["users"]["alice"]["password"],
                    me.text,
                )

                cookies = {
                    cookie.name: cookie.value
                    for cookie in client.cookies.jar
                }
                self.assertTrue(cookies)
                self.assertFalse(
                    any(
                        AUTH_CONFIG["users"]["alice"]["password"] in value
                        for value in cookies.values()
                    )
                )

                logged_out = client.post("/api/v1/auth/logout")
                self.assertIn(logged_out.status_code, {200, 204})
                self.assertEqual(
                    client.get("/api/v1/auth/me").status_code,
                    401,
                )

            with TestClient(app, cookies=cookies) as replayed:
                self.assertEqual(
                    replayed.get("/api/v1/auth/me").status_code,
                    401,
                )

    def test_json_and_form_login_are_both_supported(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            app = self._build_app(tmp)

            with TestClient(app) as json_client:
                response = self._login(
                    json_client,
                    "admin",
                    AUTH_CONFIG["users"]["admin"]["password"],
                    as_json=True,
                )
                self.assertEqual(response.status_code, 200, response.text)
                self.assertEqual(
                    json_client.get("/api/v1/auth/me").json()["role"],
                    "admin",
                )

            with TestClient(app) as form_client:
                response = form_client.post(
                    "/api/v1/auth/login",
                    data={
                        "username": "bob",
                        "password": AUTH_CONFIG["users"]["bob"]["password"],
                    },
                    follow_redirects=False,
                )
                self.assertIn(response.status_code, (200, 303), response.text)
                body = form_client.get("/api/v1/auth/me").json()
                self.assertEqual(body["username"], "bob")
                self.assertEqual(body["role"], "user")

    def test_wrong_password_and_login_rate_limit(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            app = self._build_app(tmp)
            wrong_password = "definitely-not-the-password"

            with TestClient(app) as client:
                failed = self._login(client, "alice", wrong_password)
                self.assertEqual(failed.status_code, 401)
                self.assertEqual(dict(client.cookies), {})
                self.assertNotIn(
                    AUTH_CONFIG["users"]["alice"]["password"],
                    failed.text,
                )
                self.assertNotIn(wrong_password, failed.text)

                max_failures = AUTH_CONFIG["login"]["max_failures"]
                for _ in range(max_failures - 2):
                    response = self._login(client, "alice", wrong_password)
                    self.assertEqual(response.status_code, 401, response.text)

                # 第 5 次失败即达到上限，直接返回限流。
                limited = self._login(client, "alice", wrong_password)
                self.assertEqual(limited.status_code, 429, limited.text)
                self.assertTrue(limited.headers.get("retry-after"))
                self.assertGreater(int(limited.headers["retry-after"]), 0)
                self.assertNotIn(
                    AUTH_CONFIG["users"]["alice"]["password"],
                    limited.text,
                )
                self.assertNotIn(wrong_password, limited.text)

    def test_multi_account_session_isolation_and_admin_access(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            app = self._build_app(tmp)

            with (
                TestClient(app) as alice_client,
                TestClient(app) as bob_client,
                TestClient(app) as admin_client,
            ):
                for client, username in (
                    (alice_client, "alice"),
                    (bob_client, "bob"),
                    (admin_client, "admin"),
                ):
                    response = self._login(
                        client,
                        username,
                        AUTH_CONFIG["users"][username]["password"],
                    )
                    self.assertEqual(response.status_code, 200, response.text)

                alice_created = alice_client.post(
                    "/api/v1/sessions",
                    json={},
                )
                self.assertEqual(alice_created.status_code, 201)
                alice_session_id = alice_created.json()["session_id"]

                alice_note = alice_client.post(
                    f"/api/v1/sessions/{alice_session_id}/notes",
                    json={"title": "Alice note", "content": "private"},
                )
                self.assertEqual(alice_note.status_code, 201)
                note_id = alice_note.json()["id"]

                bob_created = bob_client.post("/api/v1/sessions", json={})
                self.assertEqual(bob_created.status_code, 201)
                bob_session_id = bob_created.json()["session_id"]

                self.assertEqual(
                    self._session_ids(alice_client),
                    [alice_session_id],
                )
                self.assertEqual(
                    self._session_ids(bob_client),
                    [bob_session_id],
                )

                hidden_paths = [
                    f"/api/v1/sessions/{alice_session_id}",
                    f"/api/v1/sessions/{alice_session_id}/notes",
                    (
                        f"/api/v1/sessions/{alice_session_id}"
                        f"/notes/{note_id}"
                    ),
                ]
                for path in hidden_paths:
                    response = bob_client.get(path)
                    self.assertEqual(response.status_code, 404, response.text)

                hidden_patch = bob_client.patch(
                    f"/api/v1/sessions/{alice_session_id}/notes/{note_id}",
                    json={
                        "title": "Stolen note",
                        "content": "should not be written",
                        "expected_revision": 1,
                    },
                )
                self.assertEqual(hidden_patch.status_code, 404)
                self.assertEqual(
                    bob_client.delete(
                        f"/api/v1/sessions/{alice_session_id}/notes/{note_id}"
                    ).status_code,
                    404,
                )
                self.assertEqual(
                    bob_client.delete(
                        f"/api/v1/sessions/{alice_session_id}"
                    ).status_code,
                    404,
                )

                self.assertEqual(
                    alice_client.get(
                        f"/api/v1/sessions/{alice_session_id}"
                    ).status_code,
                    200,
                )
                self.assertEqual(
                    alice_client.get(
                        f"/api/v1/sessions/{alice_session_id}/notes/{note_id}"
                    ).status_code,
                    200,
                )

                admin_sessions = set(self._session_ids(admin_client))
                self.assertEqual(
                    admin_sessions,
                    {alice_session_id, bob_session_id},
                )
                self.assertEqual(
                    admin_client.get(
                        f"/api/v1/sessions/{alice_session_id}"
                    ).status_code,
                    200,
                )
                self.assertEqual(
                    admin_client.get("/api/v1/config").status_code,
                    200,
                )
                self.assertEqual(
                    bob_client.get("/api/v1/config").status_code,
                    403,
                )

    def test_session_owner_survives_restart(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            auth_path = os.path.join(tmp, "auth.json")
            with open(auth_path, "w", encoding="utf-8") as handle:
                json.dump(AUTH_CONFIG, handle, ensure_ascii=False)

            first_registry = SessionRegistry(
                GameSessionFactory(PROJECT_ROOT),
                tmp,
                client=None,
                config={},
            )
            first_app = create_app(
                PROJECT_ROOT,
                registry=first_registry,
                client=None,
                config={},
                auth=AuthManager.from_file(auth_path),
            )
            with TestClient(first_app) as alice:
                self.assertEqual(
                    self._login(
                        alice,
                        "alice",
                        AUTH_CONFIG["users"]["alice"]["password"],
                    ).status_code,
                    200,
                )
                created = alice.post("/api/v1/sessions", json={})
                self.assertEqual(created.status_code, 201)
                session_id = created.json()["session_id"]

            second_registry = SessionRegistry(
                GameSessionFactory(PROJECT_ROOT),
                tmp,
                client=None,
                config={},
            )
            second_app = create_app(
                PROJECT_ROOT,
                registry=second_registry,
                client=None,
                config={},
                auth=AuthManager.from_file(auth_path),
            )
            with (
                TestClient(second_app) as alice,
                TestClient(second_app) as bob,
            ):
                for client, username in ((alice, "alice"), (bob, "bob")):
                    response = self._login(
                        client,
                        username,
                        AUTH_CONFIG["users"][username]["password"],
                    )
                    self.assertEqual(response.status_code, 200, response.text)

                self.assertEqual(self._session_ids(alice), [session_id])
                self.assertEqual(self._session_ids(bob), [])

    def test_auth_disabled_preserves_existing_api_behavior(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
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

            with TestClient(app) as client:
                self.assertEqual(
                    client.get("/api/v1/health").status_code,
                    200,
                )
                created = client.post("/api/v1/sessions", json={})
                self.assertEqual(created.status_code, 201, created.text)
                self.assertEqual(
                    self._session_ids(client),
                    [created.json()["session_id"]],
                )


if __name__ == "__main__":
    unittest.main()
