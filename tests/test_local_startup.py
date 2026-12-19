"""Local startup works without credentials; configured/network access keeps login."""
import contextlib
import io
import json
import os
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from fastapi.testclient import TestClient

from deepseek_app.api.app import create_default_app
from deepseek_app.api.auth import AuthConfigError, load_auth_for_host
from deepseek_app.server import main


class LocalStartupTests(unittest.TestCase):
    def test_local_startup_has_identity_and_can_create_a_game(self):
        with tempfile.TemporaryDirectory() as tmp, patch.dict(os.environ, {}, clear=True):
            root = Path(tmp)
            for pid in (0, 1):
                role = root / "juben" / str(pid)
                role.mkdir(parents=True)
                (role / "0.md").write_text("# 本地试用\n\n原文", encoding="utf-8")
            app = create_default_app(tmp, host="127.0.0.1")
            with TestClient(app) as client:
                identity = client.get("/api/v1/auth/me")
                self.assertEqual(identity.status_code, 200)
                self.assertTrue(identity.json()["local_mode"])
                self.assertEqual(identity.json()["role"], "admin")
                self.assertEqual(client.get("/api/v1/config").status_code, 200)
                catalog = client.get("/api/v1/scripts").json()
                created = client.post(
                    "/api/v1/sessions", json={"script_root": catalog[0]["script_root"]}
                )
                self.assertEqual(created.status_code, 201, created.text)
                sid = created.json()["session_id"]
                self.assertEqual(app.state.session_registry.get(sid).owner_id, "local")
                self.assertEqual(client.get(f"/api/v1/sessions/{sid}/bootstrap").status_code, 200)
                self.assertEqual(client.post("/api/v1/auth/logout").status_code, 204)
                self.assertEqual(client.get("/login", follow_redirects=False).headers["location"], "/dashboard")
            self.assertFalse((root / "auth.json").exists())

    def test_existing_accounts_keep_login(self):
        with tempfile.TemporaryDirectory() as tmp, patch.dict(os.environ, {}, clear=True):
            config = {
                "sessions": {"idle_minutes": 120, "absolute_hours": 12},
                "login": {"max_failures": 5, "window_minutes": 15},
                "users": {"tester": {"password": "test-password", "role": "admin"}},
            }
            Path(tmp, "auth.json").write_text(json.dumps(config), encoding="utf-8")
            with TestClient(create_default_app(tmp, host="127.0.0.1")) as client:
                self.assertEqual(client.get("/api/v1/auth/me").status_code, 401)
                self.assertEqual(client.get("/api/v1/scripts").status_code, 401)
                login = client.post("/api/v1/auth/login", json={"username": "tester", "password": "test-password"})
                self.assertEqual(login.status_code, 200)
                self.assertNotIn("local_mode", client.get("/api/v1/auth/me").json())

    def test_fallback_only_for_missing_default_config_on_loopback(self):
        with tempfile.TemporaryDirectory() as tmp, patch.dict(os.environ, {}, clear=True):
            for host in ("127.0.0.1", "localhost", "::1"):
                self.assertIsNone(load_auth_for_host(tmp, host))
            for host in ("0.0.0.0", "::", "192.168.1.2"):
                with self.subTest(host=host), self.assertRaises(AuthConfigError):
                    create_default_app(tmp, host=host)
            with self.assertRaises(AuthConfigError):
                create_default_app(tmp)
            with patch.dict(os.environ, {"JUBEN_AUTH_FILE": "missing-auth.json"}):
                with self.assertRaises(AuthConfigError):
                    create_default_app(tmp, host="127.0.0.1")
            Path(tmp, "auth.json").write_text("invalid", encoding="utf-8")
            with self.assertRaises(AuthConfigError):
                create_default_app(tmp, host="127.0.0.1")

    def test_reload_factory_uses_actual_cli_host(self):
        with tempfile.TemporaryDirectory() as tmp, patch.dict(os.environ, {"JUBEN_HOST": "0.0.0.0"}, clear=True):
            with patch("deepseek_app.server.uvicorn.run") as run, contextlib.redirect_stdout(io.StringIO()), contextlib.redirect_stderr(io.StringIO()):
                code = main(["--project-root", tmp, "--host", "127.0.0.1", "--port", "18625", "--no-port-fallback", "--no-browser", "--reload"])
                self.assertEqual(code, 0)
                self.assertTrue(run.call_args.kwargs["reload"])
                self.assertEqual(os.environ["JUBEN_HOST"], "127.0.0.1")
                with TestClient(create_default_app()) as client:
                    self.assertEqual(client.get("/api/v1/auth/me").status_code, 200)


if __name__ == "__main__":
    unittest.main()
