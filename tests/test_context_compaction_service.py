"""Behavior tests for per-actor context compaction orchestration."""
import os
import tempfile
import unittest
from types import SimpleNamespace
from unittest.mock import patch

from deepseek_app.api.registry import SessionRegistry
from deepseek_app.application.context_compression import (
    CONTEXT_HOST_COMPRESSION_PROMPT,
    incremental_compression_prompt_for,
)
from deepseek_app.application.game_service import ContextCompactionError
from deepseek_app.application.session import GameSessionFactory


PROJECT_ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))


class _FakeCompletions:
    def __init__(self) -> None:
        self.calls = []

    def create(self, **kwargs):
        self.calls.append(kwargs)
        return SimpleNamespace(
            choices=[
                SimpleNamespace(
                    message=SimpleNamespace(
                        content="游戏进度: 第7章\n确认事实/公开线索: 无"
                    ),
                    finish_reason="stop",
                )
            ],
            usage=SimpleNamespace(prompt_tokens=123, completion_tokens=12),
        )


class _FakeClient:
    def __init__(self) -> None:
        self.completions = _FakeCompletions()
        self.chat = SimpleNamespace(completions=self.completions)


class _StubTurnAgent:
    def __init__(self) -> None:
        self.config = {"model": "fake-model", "max_tokens": 512}
        self._last_injected_act = -1
        self._chapter_anchors = []
        self._context_compaction = None
        self.seen_history = None

    def build_messages(self, history, current_act, **_kwargs):
        if self._context_compaction is None:
            return [
                {"role": "system", "content": "system"},
                {"role": "user", "content": "long context " * 20},
            ]
        return [
            {"role": "system", "content": "system"},
            *list(history),
        ]

    def stream_chat(self, *, history, on_token, **_kwargs):
        self.seen_history = history
        on_token("ok")
        return {"reply": "ok", "advance": None}


class ContextCompactionServiceTests(unittest.TestCase):
    def _started_session(self, tmp):
        client = _FakeClient()
        registry = SessionRegistry(
            GameSessionFactory(PROJECT_ROOT),
            tmp,
            client=client,
            config={"model": "fake-model", "max_tokens": 512},
        )
        record = registry.create("juben", owner_id="alice")
        record.service.start_game(
            human_pid=1,
            client=client,
            config={"model": "fake-model", "max_tokens": 512},
        )
        record.service.state.current_act = 7
        return record, client

    def test_auto_compaction_uses_host_prompt_and_keeps_raw_messages(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            record, client = self._started_session(tmp)
            service = record.service
            host = service.host_agent
            self.assertIsNotNone(host)
            service.append_discuss("player1", "我认为凶手在仓库")
            service.append_discuss("host", "请继续调查")
            raw_before = service.state.discuss_messages_snapshot()

            service.set_context_compaction_token_limit(100)
            with patch(
                "deepseek_app.application.game_service.estimate_message_tokens",
                side_effect=[101, 50],
            ):
                compacted = service._maybe_auto_compress("host")

            self.assertTrue(compacted)
            self.assertEqual(len(client.completions.calls), 1)
            call = client.completions.calls[0]
            self.assertFalse(call["stream"])
            self.assertEqual(
                call["messages"][-1],
                {
                    "role": "user",
                    "content": incremental_compression_prompt_for(
                        "host", [0, 1, 2, 3, 4]
                    ),
                },
            )
            checkpoint = host._context_compaction
            self.assertIsNotNone(checkpoint)
            self.assertEqual(checkpoint.actor, "host")
            self.assertEqual(checkpoint.summarized_raw_message_count, 2)
            self.assertGreaterEqual(checkpoint.recent_start_act, 5)
            snapshot = service.state.discuss_messages_snapshot()
            # 原始消息一条不动，只在末尾追加一条系统提示
            self.assertEqual(snapshot[: len(raw_before)], raw_before)
            self.assertEqual(len(snapshot), len(raw_before) + 1)
            notice = snapshot[-1]
            self.assertEqual(notice.role, "system")
            self.assertIn("自动压缩", notice.content)

            history = service.build_history("host")
            self.assertEqual(history[0]["role"], "user")
            self.assertTrue(
                history[0]["content"].startswith("[历史压缩摘要]")
            )

    def test_restore_clears_checkpoint_and_replays_new_raw_messages(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            record, _client = self._started_session(tmp)
            service = record.service
            host = service.host_agent
            self.assertIsNotNone(host)
            service.append_discuss("player1", "旧消息")
            service.compress_context("host")

            service.append_discuss("player1", "压缩后的新消息")
            result = service.restore_context_compaction("host")

            self.assertTrue(result["restored"])
            self.assertEqual(result["replayed_raw_message_count"], 1)
            self.assertIsNone(host._context_compaction)
            history = service.build_history("host")
            self.assertEqual(len(history), 2)
            self.assertTrue(history[0]["content"].endswith("旧消息"))
            self.assertTrue(
                history[1]["content"].endswith("压缩后的新消息")
            )

    def test_host_turn_triggers_auto_compaction_before_generation(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            record, _client = self._started_session(tmp)
            service = record.service
            stub = _StubTurnAgent()
            service.host_agent = stub
            service.set_context_compaction_token_limit(100)
            service.append_discuss("player1", "本轮发言")

            with patch(
                "deepseek_app.application.game_service.estimate_message_tokens",
                side_effect=[101, 20],
            ):
                result = service.run_host_turn(
                    user_message="",
                    is_opening=False,
                    on_token=lambda _token: None,
                )

            self.assertEqual(result["reply"], "ok")
            self.assertIsNotNone(stub._context_compaction)
            self.assertEqual(
                stub.seen_history[0]["content"].splitlines()[0],
                "[历史压缩摘要]",
            )

    def test_snapshot_and_restore_keep_compaction_checkpoint(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            record, client = self._started_session(tmp)
            record.service.append_discuss("player1", "旧消息")
            record.service.compress_context("host")
            snapshot = record.service.build_snapshot()
            record.persist()

            restored = SessionRegistry(
                GameSessionFactory(PROJECT_ROOT),
                tmp,
                client=client,
                config={"model": "fake-model", "max_tokens": 512},
            ).get(record.session_id)

            self.assertEqual(
                restored.service.context_compaction_snapshot()["actors"]["host"],
                snapshot["context_compaction"]["actors"]["host"],
            )
            self.assertIn(
                "[历史压缩摘要]",
                restored.service.build_history("host")[0]["content"],
            )

    def test_refresh_agents_preserves_compaction_checkpoint(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            record, _client = self._started_session(tmp)
            service = record.service
            service.append_discuss("player1", "旧消息")
            service.compress_context("host")

            self.assertTrue(service.refresh_agents())
            self.assertIsNotNone(service.host_agent)
            self.assertIsNotNone(service.host_agent._context_compaction)
            self.assertIn(
                "[历史压缩摘要]",
                service.build_history("host")[0]["content"],
            )

    def test_scope_compression_separates_host_from_players(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            record, client = self._started_session(tmp)
            service = record.service
            service.append_discuss("player1", "旧消息")

            host_result = service.compress_context_scope("host")
            self.assertEqual(host_result["scope"], "host")
            self.assertEqual(host_result["count"], 1)
            self.assertIsNotNone(service.host_agent._context_compaction)
            self.assertTrue(
                all(
                    agent._context_compaction is None
                    for agent in service.ai_player_agents.values()
                )
            )

            service.restore_context_scope("host")
            self.assertIsNone(service.host_agent._context_compaction)
            self.assertEqual(len(client.completions.calls), 1)

    def test_scope_compression_players_and_restore(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            record, client = self._started_session(tmp)
            service = record.service
            service.append_discuss("player1", "旧消息")

            player_result = service.compress_context_scope("players")
            self.assertEqual(player_result["scope"], "players")
            self.assertEqual(
                player_result["count"],
                len(service.ai_player_agents),
            )
            self.assertIsNone(service.host_agent._context_compaction)
            self.assertTrue(
                all(
                    agent._context_compaction is not None
                    for agent in service.ai_player_agents.values()
                )
            )

            restored = service.restore_context_scope("players")
            self.assertEqual(restored["action"], "restore")
            self.assertEqual(restored["scope"], "players")
            self.assertEqual(restored["count"], len(service.ai_player_agents))
            self.assertTrue(
                all(
                    agent._context_compaction is None
                    for agent in service.ai_player_agents.values()
                )
            )
            self.assertEqual(
                len(client.completions.calls),
                len(service.ai_player_agents),
            )

    def test_missing_prompt_returns_clear_error(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            record, _client = self._started_session(tmp)
            with patch(
                "deepseek_app.application.context_compression."
                "CONTEXT_HOST_COMPRESSION_PROMPT",
                "",
            ):
                with self.assertRaises(ContextCompactionError) as caught:
                    record.service.compress_context("host")
            self.assertEqual(
                caught.exception.code,
                "context_compression_prompt_missing",
            )

    def test_compress_preserves_agent_tools_for_prefix_cache_when_same_model(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            record, client = self._started_session(tmp)
            service = record.service
            service.append_discuss("player1", "我认为凶手在仓库")

            service.compress_context("host")
            self.assertEqual(len(client.completions.calls), 1)
            host_call = client.completions.calls[0]
            self.assertEqual(host_call.get("tools"), service.host_agent._active_tools())
            self.assertNotIn("tool_choice", host_call)

            service.compress_context("player2")
            self.assertEqual(len(client.completions.calls), 2)
            player_call = client.completions.calls[1]
            self.assertEqual(
                player_call.get("tools"),
                service.ai_player_agents[2]._active_tools(),
            )
            self.assertNotIn("tool_choice", player_call)

    def test_compress_omits_tools_when_dedicated_utility_model_differs(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            client = _FakeClient()
            cfg = {
                "model": "main-model",
                "utility_model": "cheap-utility-model",
                "max_tokens": 512,
            }
            registry = SessionRegistry(
                GameSessionFactory(PROJECT_ROOT),
                tmp,
                client=client,
                config=cfg,
            )
            record = registry.create("juben", owner_id="alice")
            record.service.start_game(human_pid=1, client=client, config=cfg)
            record.service.append_discuss("player1", "测试")

            record.service.compress_context("host")
            self.assertEqual(len(client.completions.calls), 1)
            self.assertNotIn("tools", client.completions.calls[0])

    def test_compress_retries_without_tools_if_first_response_has_empty_content(self) -> None:
        class _ToolThenTextCompletions:
            def __init__(self) -> None:
                self.calls = []

            def create(self, **kwargs):
                self.calls.append(kwargs)
                if len(self.calls) == 1:
                    return SimpleNamespace(
                        choices=[
                            SimpleNamespace(
                                message=SimpleNamespace(content="", tool_calls=[{"id": "c1"}]),
                                finish_reason="tool_calls",
                            )
                        ],
                        usage=SimpleNamespace(prompt_tokens=100, completion_tokens=10),
                    )
                return SimpleNamespace(
                    choices=[
                        SimpleNamespace(
                            message=SimpleNamespace(content="游戏进度: 第7章\n确认事实/公开线索: 无"),
                            finish_reason="stop",
                        )
                    ],
                    usage=SimpleNamespace(prompt_tokens=90, completion_tokens=15),
                )

        with tempfile.TemporaryDirectory() as tmp:
            completions = _ToolThenTextCompletions()
            client = SimpleNamespace(chat=SimpleNamespace(completions=completions))
            cfg = {"model": "fake-model", "max_tokens": 512}
            registry = SessionRegistry(
                GameSessionFactory(PROJECT_ROOT),
                tmp,
                client=client,
                config=cfg,
            )
            record = registry.create("juben", owner_id="alice")
            record.service.start_game(human_pid=1, client=client, config=cfg)
            record.service.append_discuss("player1", "测试")

            result = record.service.compress_context("host")
            self.assertGreater(result["summary_chars"], 0)
            self.assertEqual(len(completions.calls), 2)
            self.assertIn("tools", completions.calls[0])
            self.assertNotIn("tools", completions.calls[1])


if __name__ == "__main__":
    unittest.main()
