"""HTTP tests for context-compaction settings and restore endpoints."""
import os
import tempfile
import unittest
from types import SimpleNamespace

from fastapi.testclient import TestClient

from deepseek_app.api.app import create_app
from deepseek_app.api.registry import SessionRegistry
from deepseek_app.application.context_compression import build_checkpoint
from deepseek_app.application.session import GameSessionFactory


PROJECT_ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))


class _FakeClient:
    def __init__(self) -> None:
        self.calls = []
        self.chat = SimpleNamespace(
            completions=SimpleNamespace(create=self._create),
        )

    def _create(self, **kwargs):
        self.calls.append(kwargs)
        return SimpleNamespace(
            choices=[
                SimpleNamespace(
                    message=SimpleNamespace(
                        content="游戏进度: 第7章\n确认事实/公开线索: 无",
                    ),
                    finish_reason="stop",
                )
            ],
            usage=SimpleNamespace(prompt_tokens=10, completion_tokens=5),
        )


class ContextCompactionApiTests(unittest.TestCase):
    def _build_app(self, tmp, client=None):
        runtime_client = client or object()
        registry = SessionRegistry(
            GameSessionFactory(PROJECT_ROOT),
            tmp,
            client=runtime_client,
            config={"model": "fake-model"},
        )
        app = create_app(
            PROJECT_ROOT,
            registry=registry,
            client=runtime_client,
            config=registry.config,
        )
        return app, registry

    def test_settings_roundtrip_and_restore_endpoint(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            app, registry = self._build_app(tmp)
            with TestClient(app) as client:
                session_id = client.post("/api/v1/sessions", json={}).json()[
                    "session_id"
                ]
                client.post(
                    f"/api/v1/sessions/{session_id}/start",
                    json={"human_pid": 1},
                )

                initial = client.get(
                    f"/api/v1/sessions/{session_id}/context/compaction"
                )
                self.assertEqual(initial.status_code, 200, initial.text)
                self.assertEqual(
                    initial.json()["auto_compress_token_limit"],
                    0,
                )

                updated = client.put(
                    f"/api/v1/sessions/{session_id}/context/compaction",
                    json={"auto_compress_token_limit": 64000},
                )
                self.assertEqual(updated.status_code, 200, updated.text)
                self.assertEqual(
                    updated.json()["auto_compress_token_limit"],
                    64000,
                )

                record = registry.get(session_id)
                host = record.service.host_agent
                self.assertIsNotNone(host)
                host._last_injected_act = 1
                host._chapter_anchors = [(1, {"role": "user", "content": "旧章节"})]
                host._context_compaction = build_checkpoint(
                    actor="host",
                    summary="旧摘要",
                    summarized_raw_message_count=0,
                    last_injected_act=2,
                    recent_start_act=0,
                    recent_context=[
                        {"role": "user", "content": "最近消息"},
                    ],
                    previous_full_context=[
                        {"role": "system", "content": "system"},
                    ],
                    previous_raw_message_count=0,
                    previous_last_injected_act=1,
                    previous_chapter_anchors=[
                        [1, {"role": "user", "content": "旧章节"}],
                    ],
                )

                restored = client.post(
                    f"/api/v1/sessions/{session_id}"
                    "/context/compaction/restore",
                    json={"actor": "host"},
                )
                self.assertEqual(restored.status_code, 200, restored.text)
                self.assertTrue(restored.json()["restored"])
                self.assertIsNone(host._context_compaction)
                self.assertEqual(host._last_injected_act, 1)

                missing = client.post(
                    f"/api/v1/sessions/{session_id}"
                    "/context/compaction/restore",
                    json={"actor": "host"},
                )
                self.assertEqual(missing.status_code, 409)
                self.assertEqual(
                    missing.json()["error"]["code"],
                    "context_compaction_not_found",
                )

            restored_registry = SessionRegistry(
                GameSessionFactory(PROJECT_ROOT),
                tmp,
                client=object(),
                config={"model": "fake-model"},
            )
            restored_record = restored_registry.get(session_id)
            self.assertEqual(
                restored_record.service.context_compaction_token_limit_value(),
                64000,
            )

    def test_scope_compress_and_undo_endpoints(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            app, registry = self._build_app(tmp, client=_FakeClient())
            with TestClient(app) as client:
                session_id = client.post("/api/v1/sessions", json={}).json()[
                    "session_id"
                ]
                client.post(
                    f"/api/v1/sessions/{session_id}/start",
                    json={"human_pid": 1},
                )
                record = registry.get(session_id)
                record.service.append_discuss("player1", "旧消息")

                compressed = client.post(
                    f"/api/v1/sessions/{session_id}/context/compaction/compress",
                    json={"scope": "host"},
                )
                self.assertEqual(compressed.status_code, 200, compressed.text)
                self.assertEqual(compressed.json()["action"], "compress")
                self.assertEqual(compressed.json()["scope"], "host")
                self.assertEqual(compressed.json()["count"], 1)

                state = client.get(f"/api/v1/sessions/{session_id}").json()
                notices = [
                    message
                    for message in state["discuss_messages"]
                    if message["role"] == "system"
                ]
                self.assertEqual(len(notices), 1)
                self.assertIn("已压缩上下文", notices[0]["content"])
                self.assertIn("主持人", notices[0]["content"])
                # 系统提示只面向界面，不进入任何 actor 的上下文
                self.assertTrue(
                    all(
                        "已压缩上下文" not in item["content"]
                        for item in record.service.build_history("host")
                    )
                )

                undone = client.post(
                    f"/api/v1/sessions/{session_id}/context/compaction/undo",
                    json={"scope": "host"},
                )
                self.assertEqual(undone.status_code, 200, undone.text)
                self.assertEqual(undone.json()["action"], "restore")
                self.assertEqual(undone.json()["scope"], "host")
                self.assertEqual(undone.json()["count"], 1)

                restored_state = client.get(
                    f"/api/v1/sessions/{session_id}"
                ).json()
                restored_notices = [
                    message
                    for message in restored_state["discuss_messages"]
                    if message["role"] == "system"
                ]
                self.assertEqual(len(restored_notices), 2)
                self.assertIn(
                    "已恢复压缩前的完整上下文",
                    restored_notices[-1]["content"],
                )

            # 压缩提示必须落到会话文件里，重开进程后仍然可见
            reloaded = SessionRegistry(
                GameSessionFactory(PROJECT_ROOT),
                tmp,
                client=object(),
                config={"model": "fake-model"},
            ).get(session_id)
            persisted = [
                message
                for message in reloaded.service.state.discuss_messages_snapshot()
                if message.role == "system"
            ]
            self.assertEqual(len(persisted), 2)


if __name__ == "__main__":
    unittest.main()
