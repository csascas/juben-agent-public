"""Dashboard catalog, original covers, and selection-to-session integration."""
import json
import tempfile
import unittest
from pathlib import Path

from fastapi.testclient import TestClient
from PIL import Image

from deepseek_app.api.app import create_app, create_default_app


class ScriptCatalogTests(unittest.TestCase):
    def _script(self, root: Path, directory: str, name: str | None = None) -> Path:
        script = root / directory
        for pid in (0, 1, 2):
            role = script / str(pid)
            role.mkdir(parents=True)
            (role / "0.md").write_text(
                f"# 《{directory}》\n\n角色 {pid}\n", encoding="utf-8"
            )
            (role / "1.md").write_text("# 第二章\n\n正文", encoding="utf-8")
        if name:
            (script / "script.json").write_text(
                json.dumps({"name": name}), encoding="utf-8"
            )
        Image.new("RGB", (90, 120), "red").save(script / "cover.jpg")
        return script

    def test_catalog_selection_creates_the_selected_script(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            self._script(root, "juben", "猫岛谋杀循环")
            second = self._script(root, "juben_shuangchi", "双炽岛斩首诸因")
            (root / "other-files").mkdir()
            with TestClient(create_app(tmp, config={})) as client:
                response = client.get("/api/v1/scripts")
                self.assertEqual(response.status_code, 200)
                scripts = {item["script_root"]: item for item in response.json()}
                self.assertEqual(set(scripts), {"juben", "juben_shuangchi"})
                selected = scripts["juben_shuangchi"]
                self.assertEqual(selected["name"], "双炽岛斩首诸因")
                self.assertEqual(selected["player_count"], 2)
                self.assertEqual(selected["chapter_count"], 2)
                preview = client.get(selected["cover_url"])
                self.assertEqual(preview.status_code, 200)
                self.assertEqual(preview.headers["content-type"], "image/webp")
                original = client.get("/api/v1/scripts/juben_shuangchi/cover")
                self.assertEqual(original.content, (second / "cover.jpg").read_bytes())
                created = client.post(
                    "/api/v1/sessions", json={"script_root": selected["script_root"]}
                )
                self.assertEqual(created.status_code, 201, created.text)
                sid = created.json()["session_id"]
                bootstrap = client.get(f"/api/v1/sessions/{sid}/bootstrap").json()
                self.assertEqual(bootstrap["script_root"], "juben_shuangchi")
                self.assertEqual(bootstrap["max_act"], 1)
                self.assertEqual(len(bootstrap["players"]), 2)

    def test_catalog_fallbacks_and_cover_bounds(self):
        with tempfile.TemporaryDirectory() as tmp, tempfile.TemporaryDirectory() as outside:
            root = Path(tmp)
            script = self._script(root, "existing")
            (script / "script.json").write_text("invalid json", encoding="utf-8")
            external = Path(outside)
            self._script(external, "escaped")
            (root / "linked-script").symlink_to(external / "escaped", target_is_directory=True)
            (script / "cover.jpg").unlink()
            (script / "cover.jpg").symlink_to(external / "escaped" / "cover.jpg")
            (root / "not-a-script").mkdir()
            Image.new("RGB", (10, 10)).save(root / "not-a-script" / "cover.jpg")
            with TestClient(create_app(tmp, config={})) as client:
                scripts = client.get("/api/v1/scripts").json()
                self.assertEqual(len(scripts), 1)
                self.assertEqual(scripts[0]["name"], "existing")
                self.assertIsNone(scripts[0]["cover_url"])
                self.assertEqual(client.get("/api/v1/scripts/existing/cover").status_code, 404)
                self.assertEqual(client.get("/api/v1/scripts/not-a-script/cover").status_code, 404)
                self.assertEqual(client.get("/api/v1/scripts/linked-script/cover").status_code, 400)
                (script / "cover.jpg").unlink()
                Image.new("RGB", (10, 10)).save(script / "cover.jpg")
                self.assertEqual(
                    client.get("/api/v1/scripts/existing/cover?variant=unknown").status_code,
                    422,
                )

    def test_juben_container_layout_and_legacy_aliases(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            cat = self._script(root / "juben", "猫岛谋杀循环", "猫岛谋杀循环")
            (cat / "script.json").write_text(
                json.dumps(
                    {
                        "id": "juben",
                        "name": "猫岛谋杀循环",
                        "legacy_ids": ["juben"],
                    },
                    ensure_ascii=False,
                ),
                encoding="utf-8",
            )
            shuangchi = self._script(root / "juben", "双炽岛斩首诸因", "双炽岛斩首诸因")
            (shuangchi / "script.json").write_text(
                json.dumps(
                    {"id": "juben_shuangchi", "name": "双炽岛斩首诸因"},
                    ensure_ascii=False,
                ),
                encoding="utf-8",
            )
            with TestClient(create_default_app(tmp, host="127.0.0.1")) as client:
                resp = client.get("/api/v1/scripts")
                self.assertEqual(resp.status_code, 200)
                scripts = {item["script_root"]: item for item in resp.json()}
                self.assertEqual(set(scripts), {"猫岛谋杀循环", "双炽岛斩首诸因"})

                # Cover URL works with Chinese folder name and explicit juben/<name> path
                self.assertEqual(client.get(scripts["猫岛谋杀循环"]["cover_url"]).status_code, 200)
                self.assertEqual(
                    client.get("/api/v1/scripts/juben/双炽岛斩首诸因/cover").status_code,
                    200,
                )

                # Default / legacy "juben" resolves to 猫岛谋杀循环
                default_sess = client.post("/api/v1/sessions", json={})
                self.assertEqual(default_sess.status_code, 201, default_sess.text)
                self.assertEqual(default_sess.json()["script_root"], "猫岛谋杀循环")

                legacy_sess = client.post("/api/v1/sessions", json={"script_root": "juben_shuangchi"})
                self.assertEqual(legacy_sess.status_code, 201, legacy_sess.text)
                self.assertEqual(legacy_sess.json()["script_root"], "双炽岛斩首诸因")

                explicit_sess = client.post(
                    "/api/v1/sessions", json={"script_root": "juben/双炽岛斩首诸因"}
                )
                self.assertEqual(explicit_sess.status_code, 201, explicit_sess.text)
                self.assertEqual(explicit_sess.json()["script_root"], "双炽岛斩首诸因")

                # Room creation works with Chinese folder name and legacy alias
                room = client.post("/api/v1/rooms", json={"script_root": "双炽岛斩首诸因"})
                self.assertEqual(room.status_code, 201, room.text)
                self.assertEqual(room.json()["script_root"], "双炽岛斩首诸因")


if __name__ == "__main__":
    unittest.main()
