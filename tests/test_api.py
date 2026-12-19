"""HTTP-level tests for the in-process FastAPI adapter."""
import io
import json
import os
import tempfile
import unittest
from unittest.mock import patch

from fastapi.testclient import TestClient
from PIL import Image

from deepseek_app import api_log
from deepseek_app.api.app import create_app
from deepseek_app.api.registry import SessionRegistry
from deepseek_app.application.session import GameSessionFactory


PROJECT_ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
_usage_tmp = None
_usage_patches = []


def setUpModule() -> None:
    """Keep all fake model calls out of the workspace usage log."""
    global _usage_tmp, _usage_patches
    _usage_tmp = tempfile.TemporaryDirectory()
    usage_path = os.path.join(_usage_tmp.name, "api_usage.log")
    _usage_patches = [
        patch.object(api_log, "_USAGE_LOG_PATH", usage_path),
        patch.object(api_log, "_USAGE_FILE_HANDLE", None),
        patch.object(api_log, "_USAGE_CACHE", {}),
    ]
    for patcher in _usage_patches:
        patcher.start()


def tearDownModule() -> None:
    api_log.close()
    for patcher in reversed(_usage_patches):
        patcher.stop()
    if _usage_tmp is not None:
        _usage_tmp.cleanup()


class FastApiAdapterTests(unittest.TestCase):
    def test_started_agents_use_session_state(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            registry = SessionRegistry(
                GameSessionFactory(PROJECT_ROOT),
                tmp,
                client=object(),
                config={"model": "fake-model"},
            )
            app = create_app(
                PROJECT_ROOT,
                registry=registry,
                config={"model": "fake-model"},
            )

            with TestClient(app) as client:
                created = client.post("/api/v1/sessions", json={})
                self.assertEqual(created.status_code, 201)
                session_id = created.json()["session_id"]
                started = client.post(
                    f"/api/v1/sessions/{session_id}/start",
                    json={"human_pid": 1},
                )
                self.assertEqual(started.status_code, 200)
                self.assertTrue(started.json()["agent_ready"])

                record = registry.get(session_id)
                self.assertIs(record.service.host_agent.state, record.service.state)
                self.assertTrue(record.service.ai_player_agents)
                self.assertTrue(
                    all(
                        agent.state is record.service.state
                        for agent in record.service.ai_player_agents.values()
                    )
                )

    def test_config_save_rebuilds_agents_for_started_session(self) -> None:
        """回归：先开局、后配置 API 时，会话要原地变就绪。

        以前 ``SessionRegistry.update_runtime`` 只是把 Agents 丢掉，已开局的
        会话 ``agent_ready`` 会永远停在 false，前端一直显示「模型客户端未就绪」，
        用户被迫「重置并切换角色」才能救回来（代价是清空进度）。
        """
        with tempfile.TemporaryDirectory() as tmp:
            registry = SessionRegistry(GameSessionFactory(PROJECT_ROOT), tmp)
            app = create_app(PROJECT_ROOT, registry=registry)
            app.state.project_root = tmp

            with TestClient(app) as client:
                created = client.post("/api/v1/sessions", json={})
                self.assertEqual(created.status_code, 201)
                session_id = created.json()["session_id"]

                started = client.post(
                    f"/api/v1/sessions/{session_id}/start",
                    json={"human_pid": 1},
                )
                self.assertEqual(started.status_code, 200)
                self.assertFalse(started.json()["agent_ready"])
                before = client.get(f"/api/v1/sessions/{session_id}").json()
                self.assertFalse(before["agent_ready"])
                self.assertTrue(before["started"])

                saved = client.post(
                    "/api/v1/config",
                    json={
                        "api_key": "test-key",
                        "model": "deepseek-chat",
                        "base_url": "http://127.0.0.1:9/v1",
                    },
                )
                self.assertEqual(saved.status_code, 200)
                self.assertTrue(saved.json()["configured"])

                after = client.get(f"/api/v1/sessions/{session_id}").json()
                self.assertTrue(after["agent_ready"])
                self.assertTrue(after["started"])
                # 进度、角色、讨论记录都不能被重建 Agents 这一步重置
                self.assertEqual(after["current_act"], before["current_act"])
                self.assertEqual(after["human_player_id"], 1)
                self.assertEqual(
                    after["discuss_messages"],
                    before["discuss_messages"],
                )

                record = registry.get(session_id)
                self.assertIsNotNone(record.service.host_agent)
                self.assertTrue(record.service.ai_player_agents)
                self.assertIs(
                    record.service.host_agent.client,
                    app.state.client,
                )

    def test_config_save_keeps_chapter_anchors(self) -> None:
        """热更新重建 Agents 时，章节注入锚点必须原样带过去。

        丢了锚点会让已经注入过的剧本正文再塞一遍，token 成本翻倍。
        """
        with tempfile.TemporaryDirectory() as tmp:
            registry = SessionRegistry(
                GameSessionFactory(PROJECT_ROOT),
                tmp,
                client=object(),
                config={"model": "fake-model"},
            )
            app = create_app(
                PROJECT_ROOT,
                registry=registry,
                client=registry.client,
                config=registry.config,
            )
            app.state.project_root = tmp

            with TestClient(app) as client:
                session_id = client.post("/api/v1/sessions", json={}).json()[
                    "session_id"
                ]
                client.post(
                    f"/api/v1/sessions/{session_id}/start",
                    json={"human_pid": 1},
                )

                record = registry.get(session_id)
                old_host = record.service.host_agent
                self.assertIsNotNone(old_host)
                old_host._last_injected_act = 1
                old_host._chapter_anchors = [(3, {"title": "第一章"})]
                for agent in record.service.ai_player_agents.values():
                    agent._last_injected_act = 1
                    agent._chapter_anchors = [(2, {"title": "第二章"})]

                saved = client.post(
                    "/api/v1/config",
                    json={
                        "api_key": "test-key",
                        "model": "deepseek-chat",
                        "base_url": "http://127.0.0.1:9/v1",
                    },
                )
                self.assertTrue(saved.json()["configured"])

                record = registry.get(session_id)
                host = record.service.host_agent
                self.assertIsNotNone(host)
                self.assertIsNot(host, old_host)  # 确实换成了新客户端上的新 Agent
                self.assertEqual(host._last_injected_act, 1)
                self.assertEqual(host._chapter_anchors, [(3, {"title": "第一章"})])
                for agent in record.service.ai_player_agents.values():
                    self.assertEqual(agent._last_injected_act, 1)
                    self.assertEqual(
                        agent._chapter_anchors,
                        [(2, {"title": "第二章"})],
                    )

    def test_session_notes_and_isolation(self) -> None:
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
                health = client.get("/api/v1/health")
                self.assertEqual(health.status_code, 200)
                self.assertEqual(health.json()["sessions"], 0)
                self.assertFalse(health.json()["api_configured"])

                first = client.post(
                    "/api/v1/sessions",
                    json={"script_root": "juben"},
                )
                second = client.post(
                    "/api/v1/sessions",
                    json={"script_root": "juben"},
                )
                self.assertEqual(first.status_code, 201)
                self.assertEqual(second.status_code, 201)
                first_id = first.json()["session_id"]
                second_id = second.json()["session_id"]
                self.assertNotEqual(first_id, second_id)

                listed_sessions = client.get("/api/v1/sessions")
                self.assertEqual(listed_sessions.status_code, 200)
                self.assertEqual(
                    [item["session_id"] for item in listed_sessions.json()],
                    [first_id, second_id],
                )

                started = client.post(
                    f"/api/v1/sessions/{first_id}/start",
                    json={"human_pid": 1},
                )
                self.assertEqual(started.status_code, 200)
                self.assertFalse(started.json()["agent_ready"])

                created = client.post(
                    f"/api/v1/sessions/{first_id}/notes",
                    json={"title": "时间线", "content": "第一幕：登岛"},
                )
                self.assertEqual(created.status_code, 201)
                note = created.json()
                self.assertEqual(note["revision"], 1)

                detail = client.get(
                    f"/api/v1/sessions/{first_id}/notes/{note['id']}"
                )
                self.assertEqual(detail.status_code, 200)
                self.assertEqual(detail.json()["content"], note["content"])

                listed = client.get(
                    f"/api/v1/sessions/{first_id}/notes",
                    params={"query": "登岛"},
                )
                self.assertEqual(listed.status_code, 200)
                self.assertEqual([item["id"] for item in listed.json()], [note["id"]])

                second_notes = client.get(
                    f"/api/v1/sessions/{second_id}/notes"
                )
                self.assertEqual(second_notes.status_code, 200)
                self.assertEqual(second_notes.json(), [])

                updated = client.patch(
                    f"/api/v1/sessions/{first_id}/notes/{note['id']}",
                    json={
                        "title": "时间线",
                        "content": "第一幕：登岛；第二幕：停电",
                        "expected_revision": 1,
                    },
                )
                self.assertEqual(updated.status_code, 200)
                self.assertEqual(updated.json()["revision"], 2)

                conflict = client.patch(
                    f"/api/v1/sessions/{first_id}/notes/{note['id']}",
                    json={
                        "title": "时间线",
                        "content": "过期修改",
                        "expected_revision": 1,
                    },
                )
                self.assertEqual(conflict.status_code, 409)
                self.assertEqual(
                    conflict.json()["error"]["code"],
                    "note_revision_conflict",
                )

                first_state = client.get(
                    f"/api/v1/sessions/{first_id}"
                ).json()
                second_state = client.get(
                    f"/api/v1/sessions/{second_id}"
                ).json()
                self.assertEqual(first_state["current_act"], 0)
                self.assertEqual(second_state["current_act"], -1)
                self.assertEqual(first_state["notes"][0]["revision"], 2)
                self.assertEqual(second_state["notes"], [])

                temporary = client.post(
                    f"/api/v1/sessions/{first_id}/notes",
                    json={"title": "临时笔记", "content": "待删除"},
                )
                self.assertEqual(temporary.status_code, 201)
                temporary_id = temporary.json()["id"]
                deleted_note = client.delete(
                    f"/api/v1/sessions/{first_id}/notes/{temporary_id}"
                )
                self.assertEqual(deleted_note.status_code, 200)
                self.assertEqual(
                    deleted_note.json(),
                    {"note_id": temporary_id, "deleted": True},
                )
                missing_note = client.get(
                    f"/api/v1/sessions/{first_id}/notes/{temporary_id}"
                )
                self.assertEqual(missing_note.status_code, 404)
                self.assertEqual(
                    missing_note.json()["error"]["code"],
                    "note_not_found",
                )

                invalid_player = client.post(
                    f"/api/v1/sessions/{first_id}/start",
                    json={"human_pid": 9999},
                )
                self.assertEqual(invalid_player.status_code, 400)
                self.assertEqual(
                    invalid_player.json()["error"]["code"],
                    "invalid_human_player",
                )

                deleted = client.delete(f"/api/v1/sessions/{first_id}")
                self.assertEqual(deleted.status_code, 200)
                missing = client.get(f"/api/v1/sessions/{first_id}")
                self.assertEqual(missing.status_code, 404)

    def test_session_limit_returns_429(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            registry = SessionRegistry(
                GameSessionFactory(PROJECT_ROOT),
                tmp,
                max_sessions=1,
            )
            app = create_app(
                PROJECT_ROOT,
                registry=registry,
                client=None,
                config={},
            )

            with TestClient(app) as client:
                self.assertEqual(
                    client.post("/api/v1/sessions", json={}).status_code,
                    201,
                )
                limited = client.post("/api/v1/sessions", json={})
                self.assertEqual(limited.status_code, 429)
                self.assertEqual(
                    limited.json()["error"]["code"],
                    "session_limit_reached",
                )

    def test_invalid_script_root_returns_client_error(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            registry = SessionRegistry(
                GameSessionFactory(PROJECT_ROOT),
                tmp,
            )
            app = create_app(
                PROJECT_ROOT,
                registry=registry,
                config={},
            )

            with TestClient(app, raise_server_exceptions=False) as client:
                for script_root in ("missing-script", "../juben"):
                    with self.subTest(script_root=script_root):
                        response = client.post(
                            "/api/v1/sessions",
                            json={"script_root": script_root},
                        )
                        self.assertIn(
                            response.status_code,
                            {400, 404, 422},
                            response.text,
                        )



class CatalogApiTests(unittest.TestCase):
    """覆盖为 Web adapter 新增的只读目录类接口。"""

    def _build_app(self, tmp, client=None, config=None):
        runtime_config = config or {}
        registry = SessionRegistry(
            GameSessionFactory(PROJECT_ROOT),
            tmp,
            client=client,
            config=runtime_config,
        )
        app = create_app(
            PROJECT_ROOT,
            registry=registry,
            client=client,
            config=runtime_config,
        )
        return app, registry

    def test_bootstrap_lists_all_roles_before_start(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            app, _registry = self._build_app(tmp)
            with TestClient(app) as client:
                created = client.post("/api/v1/sessions", json={})
                self.assertEqual(created.status_code, 201)
                session_id = created.json()["session_id"]

                boot = client.get(f"/api/v1/sessions/{session_id}/bootstrap")
                self.assertEqual(boot.status_code, 200)
                body = boot.json()
                self.assertEqual(body["script_root"], "demo_lighthouse")
                self.assertEqual(
                    [item["pid"] for item in body["players"]],
                    [1, 2, 3, 4, 5, 6],
                )
                self.assertTrue(all(item["name"] for item in body["players"]))
                self.assertFalse(body["started"])
                self.assertIsNone(body["human_player_id"])
                self.assertGreater(body["max_act"], 0)

    def test_clue_chapter_checks_start_lock_and_human_view(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            app, _registry = self._build_app(tmp)
            with TestClient(app) as client:
                created = client.post("/api/v1/sessions", json={})
                session_id = created.json()["session_id"]

                not_started = client.get(f"/api/v1/sessions/{session_id}/clues/0")
                self.assertEqual(not_started.status_code, 409)
                self.assertEqual(
                    not_started.json()["error"]["code"],
                    "session_not_started",
                )

                started = client.post(
                    f"/api/v1/sessions/{session_id}/start",
                    json={"human_pid": 1},
                )
                self.assertEqual(started.status_code, 200)

                chapter = client.get(f"/api/v1/sessions/{session_id}/clues/0")
                self.assertEqual(chapter.status_code, 200)
                body = chapter.json()
                self.assertEqual(body["act"], 0)
                self.assertTrue(body["title"])
                self.assertTrue(body["content"].strip())
                self.assertTrue(all(i["name"] and i["url"] for i in body["images"]))

                human_script = os.path.join(PROJECT_ROOT, "juben", "demo_lighthouse", "1", "0.md")
                with open(human_script, encoding="utf-8") as handle:
                    self.assertEqual(
                        body["content"].strip(),
                        handle.read().strip(),
                    )

                locked = client.get(f"/api/v1/sessions/{session_id}/clues/1")
                self.assertEqual(locked.status_code, 403)
                self.assertEqual(locked.json()["error"]["code"], "chapter_locked")

                missing = client.get(f"/api/v1/sessions/{session_id}/clues/99")
                self.assertEqual(missing.status_code, 404)

                self.assertNotIn("system.md", locked.text)

    def test_clue_images_are_whitelisted(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            app, registry = self._build_app(tmp)
            with TestClient(app) as client:
                created = client.post("/api/v1/sessions", json={})
                session_id = created.json()["session_id"]
                client.post(
                    f"/api/v1/sessions/{session_id}/start",
                    json={"human_pid": 1},
                )
                registry.get(session_id).service.state.advance_to(3)

                chapter = client.get(f"/api/v1/sessions/{session_id}/clues/3")
                self.assertEqual(chapter.status_code, 200)
                images = chapter.json()["images"]
                self.assertTrue(images)
                first = images[0]
                self.assertTrue(first["url"].endswith(first["name"]))

                fetched = client.get(first["url"])
                self.assertEqual(fetched.status_code, 200)
                self.assertEqual(fetched.headers["content-type"], "image/jpeg")
                self.assertGreater(len(fetched.content), 0)

                preview = client.get(f"{first['url']}?variant=preview")
                self.assertEqual(preview.status_code, 200)
                self.assertEqual(preview.headers["content-type"], "image/webp")
                with Image.open(io.BytesIO(preview.content)) as image:
                    self.assertLessEqual(image.width, 1920)
                    self.assertLessEqual(image.height, 1080)

                invalid_variant = client.get(f"{first['url']}?variant=thumb")
                self.assertEqual(invalid_variant.status_code, 422)

                unknown = client.get(
                    f"/api/v1/sessions/{session_id}/clues/3/images/missing.jpg"
                )
                self.assertEqual(unknown.status_code, 404)

                traversal = client.get(
                    f"/api/v1/sessions/{session_id}/clues/3/images/..%2F..%2Fsystem.md"
                )
                self.assertIn(traversal.status_code, {400, 404, 422})

    def test_clue_relative_assets_are_served_by_whitelist(self) -> None:
        with tempfile.TemporaryDirectory() as root:
            script_root = os.path.join(root, "script")
            host_dir = os.path.join(script_root, "0")
            player_dir = os.path.join(script_root, "1")
            asset_dir = os.path.join(player_dir, "悖论链条.assets", "imgs")
            os.makedirs(host_dir)
            os.makedirs(asset_dir)
            with open(os.path.join(host_dir, "0.md"), "w", encoding="utf-8") as handle:
                handle.write("# host")
            with open(os.path.join(player_dir, "0.md"), "w", encoding="utf-8") as handle:
                handle.write(
                    '<div style="text-align: center;">'
                    '<img src="悖论链条.assets/imgs/demo.jpg" alt="demo" width="100%" />'
                    "</div>"
                )
            image_path = os.path.join(asset_dir, "demo.jpg")
            Image.new("RGB", (20, 20), color=(20, 40, 60)).save(image_path)

            storage_root = os.path.join(root, "storage")
            registry = SessionRegistry(GameSessionFactory(root), storage_root)
            app = create_app(root, registry=registry)
            with TestClient(app) as client:
                created = client.post(
                    "/api/v1/sessions",
                    json={"script_root": "script"},
                )
                self.assertEqual(created.status_code, 201, created.text)
                session_id = created.json()["session_id"]
                started = client.post(
                    f"/api/v1/sessions/{session_id}/start",
                    json={"human_pid": 1},
                )
                self.assertEqual(started.status_code, 200, started.text)

                chapter = client.get(f"/api/v1/sessions/{session_id}/clues/0")
                self.assertEqual(chapter.status_code, 200, chapter.text)
                images = chapter.json()["images"]
                self.assertEqual(
                    [image["name"] for image in images],
                    ["悖论链条.assets/imgs/demo.jpg"],
                )

                fetched = client.get(images[0]["url"])
                self.assertEqual(fetched.status_code, 200, fetched.text)
                self.assertEqual(fetched.headers["content-type"], "image/jpeg")
                self.assertGreater(len(fetched.content), 0)

                preview = client.get(f"{images[0]['url']}?variant=preview")
                self.assertEqual(preview.status_code, 200, preview.text)
                self.assertEqual(preview.headers["content-type"], "image/webp")

                traversal = client.get(
                    f"/api/v1/sessions/{session_id}/clues/0/images/../0.md"
                )
                self.assertIn(traversal.status_code, {400, 404, 422})

    def test_config_status_never_exposes_api_key(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            app, _registry = self._build_app(
                tmp,
                client=object(),
                config={"model": "fake-model", "api_key": "secret-key-value"},
            )
            with TestClient(app) as client:
                response = client.get("/api/v1/config/status")
                self.assertEqual(response.status_code, 200)
                body = response.json()
                self.assertTrue(body["configured"])
                self.assertEqual(body["model"], "fake-model")
                self.assertNotIn("secret-key-value", response.text)
                self.assertNotIn("api_key", body)


if __name__ == "__main__":
    unittest.main()


class _StubAgent:
    """最小可用的 Agent 替身：把固定文本逐字推给 on_token。"""

    def __init__(self, text: str) -> None:
        self.text = text

    def stream_chat(self, history, current_act, on_token, **kwargs):
        for char in self.text:
            on_token(char)
        return {"reply": self.text, "advance": None}


class _RecordingAgent(_StubAgent):
    """在 ``_StubAgent`` 基础上记录被调用的次数。"""

    def __init__(self, text: str) -> None:
        super().__init__(text)
        self.calls = 0

    def stream_chat(self, history, current_act, on_token, **kwargs):
        self.calls += 1
        return super().stream_chat(history, current_act, on_token, **kwargs)


class TurnAndSaveApiTests(unittest.TestCase):
    """覆盖主持人回合、讨论回合与对局存档接口。"""

    def _build_app(self, tmp):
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
        return app, registry

    def _started_session(self, client, registry):
        created = client.post("/api/v1/sessions", json={})
        self.assertEqual(created.status_code, 201)
        session_id = created.json()["session_id"]
        started = client.post(
            f"/api/v1/sessions/{session_id}/start",
            json={"human_pid": 1},
        )
        self.assertEqual(started.status_code, 200)

        record = registry.get(session_id)
        record.service.host_agent = _StubAgent("【主持人】测试回复")
        record.service.ai_player_agents = {
            pid: _StubAgent(f"【玩家{pid}】测试发言")
            for pid in record.service.state.ai_player_ids
        }
        return session_id, record

    def test_host_turn_writes_human_and_host_messages(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            app, registry = self._build_app(tmp)
            with TestClient(app) as client:
                session_id, record = self._started_session(client, registry)
                response = client.post(
                    f"/api/v1/sessions/{session_id}/turns/host",
                    json={"message": "我先去看看尸体"},
                )
                self.assertEqual(response.status_code, 200)
                body = response.json()
                self.assertEqual(body["reply"], "【主持人】测试回复")
                self.assertEqual(body["actor"], "host")

                messages = record.service.state.discuss_messages_snapshot()
                self.assertEqual(
                    [(m.role, m.content) for m in messages],
                    [
                        ("player1", "我先去看看尸体"),
                        ("host", "【主持人】测试回复"),
                    ],
                )

    def test_slash_statement_is_rejected_before_reaching_the_model(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            app, registry = self._build_app(tmp)
            with TestClient(app) as client:
                session_id, record = self._started_session(client, registry)
                agent = _RecordingAgent("【主持人】测试回复")
                record.service.host_agent = agent

                unknown = client.post(
                    f"/api/v1/sessions/{session_id}/turns/host",
                    json={"message": "/nope"},
                )
                self.assertEqual(unknown.status_code, 400)
                self.assertEqual(
                    unknown.json()["error"]["code"],
                    "invalid_command",
                )

                supported = client.post(
                    f"/api/v1/sessions/{session_id}/turns/discuss",
                    json={"content": "/compact"},
                )
                self.assertEqual(supported.status_code, 400)
                body = supported.json()["error"]
                self.assertEqual(body["code"], "invalid_command")
                self.assertIn(
                    "/compact",
                    body["details"]["supported_commands"],
                )

                # 指令既不能落进历史，也不能触发模型调用
                self.assertEqual(
                    record.service.state.discuss_messages_snapshot(),
                    [],
                )
                self.assertEqual(agent.calls, 0)

    def test_host_turn_requires_started_agents(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            app, _registry = self._build_app(tmp)
            with TestClient(app) as client:
                created = client.post("/api/v1/sessions", json={})
                session_id = created.json()["session_id"]
                response = client.post(
                    f"/api/v1/sessions/{session_id}/turns/host",
                    json={"message": "在吗"},
                )
                self.assertEqual(response.status_code, 409)
                self.assertEqual(
                    response.json()["error"]["code"],
                    "session_not_started",
                )

    def test_host_turn_stream_emits_tokens_then_done(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            app, registry = self._build_app(tmp)
            with TestClient(app) as client:
                session_id, _record = self._started_session(client, registry)
                response = client.post(
                    f"/api/v1/sessions/{session_id}/turns/host/stream",
                    json={"message": "开始吧"},
                )
                self.assertEqual(response.status_code, 200)
                self.assertIn(
                    "text/event-stream", response.headers["content-type"]
                )

                events = [
                    json.loads(line[len("data: "):])
                    for line in response.text.splitlines()
                    if line.startswith("data: ")
                ]
                types = [event["type"] for event in events]
                self.assertEqual(types[0], "message")
                self.assertEqual(events[1], {"type": "begin", "actor": "host"})
                self.assertIn("token", types)
                self.assertEqual(types[-1], "done")
                self.assertEqual(
                    "".join(
                        event["text"]
                        for event in events
                        if event["type"] == "token"
                    ),
                    "【主持人】测试回复",
                )

    def test_discuss_turn_lets_ai_players_reply(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            app, registry = self._build_app(tmp)
            with TestClient(app) as client:
                session_id, record = self._started_session(client, registry)
                response = client.post(
                    f"/api/v1/sessions/{session_id}/turns/discuss",
                    json={"content": "大家怎么看？", "ai_replies": 2},
                )
                self.assertEqual(response.status_code, 200)
                body = response.json()
                self.assertEqual(len(body["players"]), 2)

                messages = record.service.state.discuss_messages_snapshot()
                self.assertEqual(messages[0].role, "player1")
                self.assertEqual(messages[0].content, "大家怎么看？")
                self.assertEqual(
                    [m.role for m in messages[1:]],
                    [f"player{pid}" for pid in body["players"]],
                )

    def test_discuss_rejects_empty_payload(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            app, registry = self._build_app(tmp)
            with TestClient(app) as client:
                session_id, _record = self._started_session(client, registry)
                response = client.post(
                    f"/api/v1/sessions/{session_id}/turns/discuss",
                    json={},
                )
                self.assertEqual(response.status_code, 400)
                self.assertEqual(
                    response.json()["error"]["code"],
                    "empty_discuss_message",
                )

    def test_save_roundtrip_isolated_per_session(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            app, registry = self._build_app(tmp)
            with TestClient(app) as client:
                session_id, record = self._started_session(client, registry)
                client.post(
                    f"/api/v1/sessions/{session_id}/turns/host",
                    json={"message": "第一幕开始"},
                )

                empty = client.get(f"/api/v1/sessions/{session_id}/saves")
                self.assertEqual(empty.status_code, 200)
                self.assertEqual(empty.json()["saves"], [])

                saved = client.post(
                    f"/api/v1/sessions/{session_id}/saves",
                    json={"name": "第一幕存档"},
                )
                self.assertEqual(saved.status_code, 201)
                saves = saved.json()["saves"]
                self.assertEqual(len(saves), 1)
                self.assertEqual(saves[0]["name"], "第一幕存档")
                save_id = saves[0]["save_id"]

                client.post(
                    f"/api/v1/sessions/{session_id}/turns/host",
                    json={"message": "继续调查"},
                )
                self.assertEqual(
                    len(record.service.state.discuss_messages_snapshot()),
                    4,
                )

                loaded = client.post(
                    f"/api/v1/sessions/{session_id}/saves/{save_id}/load",
                    json={},
                )
                self.assertEqual(loaded.status_code, 200)
                self.assertEqual(
                    [m["role"] for m in loaded.json()["discuss_messages"]],
                    ["player1", "host"],
                )
                self.assertEqual(
                    len(record.service.state.discuss_messages_snapshot()),
                    2,
                )

                removed = client.delete(
                    f"/api/v1/sessions/{session_id}/saves/{save_id}"
                )
                self.assertEqual(removed.status_code, 200)
                self.assertTrue(removed.json()["deleted"])
                self.assertEqual(
                    client.get(
                        f"/api/v1/sessions/{session_id}/saves"
                    ).json()["saves"],
                    [],
                )

                missing = client.post(
                    f"/api/v1/sessions/{session_id}/saves/deadbeef/load",
                    json={},
                )
                self.assertEqual(missing.status_code, 404)


class LlmFactoryTests(unittest.TestCase):
    """回归：领域层 Agent 直接调用 client.chat.completions.create(...)。

    API 层曾经把包装对象当作客户端传给会话，导致真实回合缺少 ``chat``
    属性；使用桩 Agent 的测试覆盖不到这条边界。
    """

    CONFIG = {
        "api_key": "test-key",
        "model": "deepseek-chat",
        "base_url": "http://127.0.0.1:9/v1",
        "beta_base_url": "http://127.0.0.1:9/beta",
    }

    def test_returns_native_openai_client(self) -> None:
        from openai import OpenAI

        from deepseek_app.llm import build_llm_client

        built = build_llm_client(dict(self.CONFIG))
        self.assertIsInstance(built, OpenAI)
        self.assertTrue(callable(built.chat.completions.create))

    def test_returns_none_without_credentials(self) -> None:
        from deepseek_app.llm import build_llm_client

        self.assertIsNone(
            build_llm_client({"api_key": "", "model": "", "base_url": ""})
        )

    def test_config_route_rebuilds_native_openai_client(self) -> None:
        from openai import OpenAI

        with tempfile.TemporaryDirectory() as tmp:
            app = create_app(PROJECT_ROOT, config=dict(self.CONFIG))
            app.state.project_root = tmp
            with TestClient(app) as client:
                saved = client.post("/api/v1/config", json=dict(self.CONFIG))
                self.assertEqual(saved.status_code, 200)
                self.assertTrue(saved.json()["configured"])
                self.assertIsInstance(app.state.client, OpenAI)
            self.assertTrue(os.path.isfile(os.path.join(tmp, "config.ini")))

class _FakeDelta:
    def __init__(self, content: str = "", tool_calls=None) -> None:
        self.content = content
        self.tool_calls = tool_calls
        self.reasoning_content = None


class _FakeChoice:
    def __init__(self, delta: _FakeDelta, finish_reason=None) -> None:
        self.delta = delta
        self.finish_reason = finish_reason


class _FakeChunk:
    def __init__(self, content: str = "", finish_reason=None) -> None:
        self.choices = [_FakeChoice(_FakeDelta(content), finish_reason)]
        self.usage = None


class _FakeCompletions:
    def __init__(self, owner: "_FakeOpenAIClient") -> None:
        self._owner = owner

    def create(self, **kwargs):
        self._owner.calls.append(kwargs)
        chunks = [_FakeChunk(ch) for ch in self._owner.text]
        chunks.append(_FakeChunk("", "stop"))
        return iter(chunks)


class _FakeChat:
    def __init__(self, owner: "_FakeOpenAIClient") -> None:
        self.completions = _FakeCompletions(owner)


class _FakeOpenAIClient:
    """最小 OpenAI 兼容客户端：记录每次请求，流式吐回固定文本。"""

    def __init__(self, text: str = "【主持人】开场白") -> None:
        self.text = text
        self.calls = []
        self.chat = _FakeChat(self)


class HostOpeningTurnTests(unittest.TestCase):
    """回归：开场回合必须发一条**非空**的 user 触发语。

    API 版以前把前端传来的空字符串原样塞进 ``messages``，OpenAI 兼容网关会
    直接 400 ``user message must have content``，表现为「主持人开场必失败」。
    """

    def _started(self, tmp):
        fake = _FakeOpenAIClient()
        registry = SessionRegistry(
            GameSessionFactory(PROJECT_ROOT),
            tmp,
            client=fake,
            config={"model": "fake-model"},
        )
        app = create_app(
            PROJECT_ROOT,
            registry=registry,
            client=fake,
            config={"model": "fake-model"},
        )
        return app, fake

    def test_opening_turn_sends_non_empty_user_message(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            app, fake = self._started(tmp)
            with TestClient(app) as client:
                session_id = client.post("/api/v1/sessions", json={}).json()[
                    "session_id"
                ]
                client.post(
                    f"/api/v1/sessions/{session_id}/start",
                    json={"human_pid": 1},
                )
                response = client.post(
                    f"/api/v1/sessions/{session_id}/turns/host",
                    json={"message": "", "opening": True},
                )
                self.assertEqual(response.status_code, 200, response.text)
                self.assertTrue(response.json()["reply"])

            self.assertTrue(fake.calls)
            for call in fake.calls:
                for message in call["messages"]:
                    if message.get("role") == "user":
                        self.assertTrue(
                            str(message.get("content") or "").strip(),
                            f"开场回合发了空 user 消息：{message}",
                        )

    def test_normal_turn_still_forwards_human_message(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            app, fake = self._started(tmp)
            with TestClient(app) as client:
                session_id = client.post("/api/v1/sessions", json={}).json()[
                    "session_id"
                ]
                client.post(
                    f"/api/v1/sessions/{session_id}/start",
                    json={"human_pid": 1},
                )
                response = client.post(
                    f"/api/v1/sessions/{session_id}/turns/host",
                    json={"message": "我觉得张三有问题", "opening": False},
                )
                self.assertEqual(response.status_code, 200, response.text)

            contents = [
                str(message.get("content") or "")
                for call in fake.calls
                for message in call["messages"]
                if message.get("role") == "user"
            ]
            self.assertTrue(
                any("张三" in content for content in contents),
                contents,
            )


class SessionPersistenceTests(unittest.TestCase):
    """回归：关闭服务（重建注册表）后对局不能消失。

    会话清单写在项目根下的 ``api_sessions/``；测试用临时目录，因此「重启」
    就是在同一个临时目录上再建一个 ``SessionRegistry`` + ``create_app``。
    """

    def _apps(self, tmp, client=None, config=None):
        runtime_config = config or {}
        registry = SessionRegistry(
            GameSessionFactory(PROJECT_ROOT),
            tmp,
            client=client,
            config=runtime_config,
        )
        app = create_app(
            PROJECT_ROOT,
            registry=registry,
            client=client,
            config=runtime_config,
        )
        return app, registry

    def test_session_survives_restart(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            app1, registry1 = self._apps(tmp)
            with TestClient(app1) as client:
                sid = client.post("/api/v1/sessions", json={}).json()["session_id"]
                client.post(
                    f"/api/v1/sessions/{sid}/start", json={"human_pid": 1}
                )
                client.post(
                    f"/api/v1/sessions/{sid}/notes",
                    json={"title": "线索", "content": "灯灭了"},
                )
                record = registry1.get(sid)
                with record.lock:
                    record.service.append_discuss("host", "【主持人】欢迎来到猫岛")
                    record.service.append_discuss("player1", "我来了")
                    record.service.state.advance_to(2)
                    record.persist()

            app2, _registry2 = self._apps(tmp)
            with TestClient(app2) as client:
                sessions = client.get("/api/v1/sessions").json()
                self.assertEqual([s["session_id"] for s in sessions], [sid])

                state = client.get(f"/api/v1/sessions/{sid}").json()
                self.assertEqual(state["current_act"], 2)
                self.assertEqual(state["human_player_id"], 1)
                self.assertTrue(state["started"])
                self.assertEqual(
                    [m["role"] for m in state["discuss_messages"]],
                    ["host", "player1"],
                )
                self.assertEqual([n["title"] for n in state["notes"]], ["线索"])

    def test_player_names_keep_int_keys_after_restart(self) -> None:
        """JSON 往返会把 int 键变字符串，恢复时必须转回 int。

        否则 ``state.player_names.get(pid)`` 全部落空，讨论区 AI 玩家丢名字。
        """
        with tempfile.TemporaryDirectory() as tmp:
            app1, registry1 = self._apps(tmp)
            with TestClient(app1) as client:
                sid = client.post("/api/v1/sessions", json={}).json()["session_id"]
                client.post(
                    f"/api/v1/sessions/{sid}/start", json={"human_pid": 1}
                )
                before = registry1.get(sid).service.state.player_names
                self.assertTrue(before)
                self.assertIn(1, before)
                self.assertTrue(all(isinstance(k, int) for k in before))

            app2, registry2 = self._apps(tmp)
            after = registry2.get(sid).service.state.player_names
            self.assertEqual(after, before)
            self.assertIn(1, after)
            self.assertTrue(all(isinstance(k, int) for k in after))

    def test_save_and_load_work_after_restart(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            app1, registry1 = self._apps(tmp)
            with TestClient(app1) as client:
                sid = client.post("/api/v1/sessions", json={}).json()["session_id"]
                client.post(
                    f"/api/v1/sessions/{sid}/start", json={"human_pid": 1}
                )
                saved = client.post(
                    f"/api/v1/sessions/{sid}/saves", json={"name": "第一幕"}
                )
                self.assertEqual(saved.status_code, 201)
                save_id = saved.json()["saves"][0]["save_id"]

                record = registry1.get(sid)
                with record.lock:
                    record.service.state.advance_to(1)
                    record.persist()

            app2, _registry2 = self._apps(tmp)
            with TestClient(app2) as client:
                self.assertEqual(
                    [s["session_id"] for s in client.get("/api/v1/sessions").json()],
                    [sid],
                )
                saves = client.get(
                    f"/api/v1/sessions/{sid}/saves"
                ).json()["saves"]
                self.assertEqual([s["save_id"] for s in saves], [save_id])

                loaded = client.post(
                    f"/api/v1/sessions/{sid}/saves/{save_id}/load", json={}
                )
                self.assertEqual(loaded.status_code, 200)
                self.assertEqual(loaded.json()["current_act"], 0)

    def test_delete_removes_manifest(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            app1, _registry1 = self._apps(tmp)
            with TestClient(app1) as client:
                sid = client.post("/api/v1/sessions", json={}).json()["session_id"]
                deleted = client.delete(f"/api/v1/sessions/{sid}")
                self.assertEqual(deleted.status_code, 200)

            app2, _registry2 = self._apps(tmp)
            with TestClient(app2) as client:
                self.assertEqual(client.get("/api/v1/sessions").json(), [])


if __name__ == "__main__":
    unittest.main()
