"""Tests for incremental L2-on-compaction, robust parsing, budget downgrade, and lossless /undocompact."""
import os
import tempfile
import unittest
from types import SimpleNamespace
from unittest.mock import patch

from deepseek_app.api.registry import SessionRegistry
from deepseek_app.application.context_compression import (
    COMPRESSION_MAX_TOKENS_CAP,
    CONTEXT_HOST_COMPRESSION_PROMPT,
    ContextCompactionCheckpoint,
    incremental_compression_prompt_for,
    parse_incremental_compaction_output,
)
from deepseek_app.application.session import GameSessionFactory


PROJECT_ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))


class _ScriptedCompletions:
    def __init__(self, responses) -> None:
        self._responses = list(responses)
        self.calls = []

    def create(self, **kwargs):
        self.calls.append(kwargs)
        text = self._responses.pop(0) if self._responses else "兜底精简摘要"
        return SimpleNamespace(
            choices=[
                SimpleNamespace(
                    message=SimpleNamespace(content=text),
                    finish_reason="stop",
                )
            ],
            usage=SimpleNamespace(prompt_tokens=200, completion_tokens=80),
        )


def _make_client(responses):
    completions = _ScriptedCompletions(responses)
    return SimpleNamespace(
        completions=completions,
        chat=SimpleNamespace(completions=completions),
    )


def _format_l2_reply(acts, global_state="- 游戏进度: 正常推进\n- 未解决问题: 查明凶手"):
    parts = []
    for act in acts:
        parts.append(
            f"=== CHAPTER {act} ===\n"
            f"第{act}章详实冻结摘要：本幕关键时间线、物证细节、人物互动与未解伏笔均已完整归档记录。"
        )
    if global_state:
        parts.append(f"=== GLOBAL_STATE ===\n{global_state}")
    return "\n\n".join(parts)


class IncrementalL2CompactionTests(unittest.TestCase):
    def test_parser_supports_multiple_formats_and_falls_back_on_missing_chapter(self) -> None:
        # 1. Standard === CHAPTER N === format
        raw_std = _format_l2_reply([0, 1, 2])
        chapters, gstate, ok = parse_incremental_compaction_output(raw_std, [0, 1, 2])
        self.assertTrue(ok)
        self.assertEqual(sorted(chapters.keys()), [0, 1, 2])
        self.assertIn("未解决问题", gstate)

        # 2. Markdown heading + fenced code block variant
        raw_md = (
            "```markdown\n"
            "### 第 0 章 序幕\n"
            "第0章详细内容：众人齐聚猫岛，交代人物背景与规则。\n\n"
            "【第1章冻结摘要】\n"
            "第1章详细内容：发现第一具尸体与关键门锁线索。\n\n"
            "### 跨章主线状态\n"
            "- 游戏进度: 已进入第4章\n"
            "```"
        )
        chapters_md, gstate_md, ok_md = parse_incremental_compaction_output(raw_md, [0, 1])
        self.assertTrue(ok_md)
        self.assertEqual(sorted(chapters_md.keys()), [0, 1])
        self.assertIn("第4章", gstate_md)

        # 3. JSON output fallback tolerance
        raw_json = (
            '{"chapters": {"0": "第0章详实摘要内容超过八个字。", '
            '"1": "第1章详实摘要内容超过八个字。"}, '
            '"global_state": "- 未解决问题: 密钥来源"}'
        )
        chapters_j, gstate_j, ok_j = parse_incremental_compaction_output(raw_json, [0, 1])
        self.assertTrue(ok_j)
        self.assertEqual(sorted(chapters_j.keys()), [0, 1])
        self.assertIn("密钥来源", gstate_j)

        # 4. Missing chapter -> strict fallback to single L3
        raw_incomplete = _format_l2_reply([0, 2])
        chapters_bad, fallback_txt, ok_bad = parse_incremental_compaction_output(
            raw_incomplete, [0, 1, 2]
        )
        self.assertFalse(ok_bad)
        self.assertEqual(chapters_bad, {})
        self.assertEqual(fallback_txt, raw_incomplete.strip())

    def test_prompt_specifies_350_to_450_chars_and_max_tokens_scales_up_to_65536(self) -> None:
        prompt = incremental_compression_prompt_for("host", [0, 1, 2])
        self.assertIn("350-450 字", prompt)
        self.assertIn("=== CHAPTER 0 ===", prompt)
        self.assertIn("=== GLOBAL_STATE ===", prompt)
        self.assertEqual(COMPRESSION_MAX_TOKENS_CAP, 65536)

        with tempfile.TemporaryDirectory() as tmp:
            client = _make_client([])
            cfg = {"model": "fake-model", "max_tokens": 4096}
            registry = SessionRegistry(
                GameSessionFactory(PROJECT_ROOT), tmp, client=client, config=cfg
            )
            record = registry.create("juben", owner_id="alice")
            service = record.service
            service.start_game(human_pid=1, client=client, config=cfg)

            # Non-batch keeps <= 2048
            kw0 = service._context_compression_request_kwargs(
                service.host_agent, [{"role": "user", "content": "x"}], pending_l2_count=0
            )
            self.assertLessEqual(kw0["max_tokens"], 2048)

            # Medium batch scales dynamically
            kw10 = service._context_compression_request_kwargs(
                service.host_agent, [{"role": "user", "content": "x"}], pending_l2_count=10
            )
            self.assertGreaterEqual(kw10["max_tokens"], 10000)
            self.assertLessEqual(kw10["max_tokens"], 65536)

            # Huge batch caps cleanly at 65536
            kw100 = service._context_compression_request_kwargs(
                service.host_agent, [{"role": "user", "content": "x"}], pending_l2_count=100
            )
            self.assertEqual(kw100["max_tokens"], 65536)

    def test_first_3_acts_compression_uses_single_l3_without_l2(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            client = _make_client(["- 游戏进度: 第2章\n- 确认事实/公开线索: 钥匙"])
            cfg = {"model": "fake-model", "thinking": "disabled", "max_tokens": 4096}
            registry = SessionRegistry(
                GameSessionFactory(PROJECT_ROOT), tmp, client=client, config=cfg
            )
            record = registry.create("juben", owner_id="alice")
            service = record.service
            service.start_game(human_pid=1, client=client, config=cfg)
            service.state.current_act = 2
            service.append_discuss("player1", "刚进入第2章")

            res = service.compress_context("host")
            self.assertEqual(res["l2_mode"], "l3_only")
            self.assertEqual(res["frozen_acts"], [])
            self.assertEqual(service.state.actor_chapter_digests("host"), {})
            # Must use standard L3 prompt and <= 2048 max_tokens
            call = client.completions.calls[0]
            self.assertEqual(call["messages"][-1]["content"], CONTEXT_HOST_COMPRESSION_PROMPT)
            self.assertLessEqual(call["max_tokens"], 2048)

    def test_incremental_l2_across_two_compactions_and_lossless_undocompact(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            # 1st compaction at act 6 -> pending [1, 2, 3] (act 0 pre-populated manually)
            # 2nd compaction at act 10 -> pending [4, 5, 6, 7]
            client = _make_client([
                _format_l2_reply([1, 2, 3], "- 游戏进度: 第6章\n- 未解决问题: 谜题A"),
                _format_l2_reply([4, 5, 6, 7], "- 游戏进度: 第10章\n- 未解决问题: 谜题B"),
            ])
            cfg = {"model": "fake-model", "max_tokens": 8192}
            registry = SessionRegistry(
                GameSessionFactory(PROJECT_ROOT), tmp, client=client, config=cfg
            )
            record = registry.create("juben", owner_id="alice")
            service = record.service
            service.start_game(human_pid=1, client=client, config=cfg)

            # Simulate user manually archiving act 0 earlier
            service.state.set_chapter_digest("host", 0, "手动归档的第0章摘要，不应被撤销删除。")

            for act in range(1, 7):
                service.state.advance_to(act)
                service.state.append_chapter_unlock(act, f"推进到第{act}章")
                service.append_discuss("player1", f"第{act}章讨论")
                service.append_discuss("host", f"第{act}章主持回应")

            res1 = service.compress_context("host")
            self.assertEqual(res1["l2_mode"], "incremental_l2")
            self.assertEqual(res1["frozen_acts"], [0, 1, 2, 3])
            cp1 = service.host_agent._context_compaction
            self.assertEqual(cp1.frozen_acts, [0, 1, 2, 3])
            self.assertEqual(cp1.added_frozen_acts, [1, 2, 3])

            hist1 = service.build_history("host", include_chapter_events=True)
            self.assertTrue(hist1[0]["content"].startswith("[章节冻结摘要] 第 0 章"))
            self.assertTrue(hist1[3]["content"].startswith("[章节冻结摘要] 第 3 章"))
            self.assertTrue(hist1[4]["content"].startswith("[历史压缩摘要]"))

            # Advance to act 10 and trigger 2nd compaction
            for act in range(7, 11):
                service.state.advance_to(act)
                service.state.append_chapter_unlock(act, f"推进到第{act}章")
                service.append_discuss("player1", f"第{act}章讨论")
                service.append_discuss("host", f"第{act}章主持回应")

            res2 = service.compress_context("host")
            self.assertEqual(res2["l2_mode"], "incremental_l2")
            self.assertEqual(res2["frozen_acts"], [0, 1, 2, 3, 4, 5, 6, 7])
            # 2nd compaction prompt must ONLY ask to freeze new acts 4..7, not re-freeze 0..3
            call2_prompt = client.completions.calls[1]["messages"][-1]["content"]
            self.assertIn("第 4 章", call2_prompt)
            self.assertIn("第 7 章", call2_prompt)
            self.assertNotIn("=== CHAPTER 0 ===", call2_prompt)

            # Act 1..3 digests must remain untouched from 1st compaction
            cp2 = service.host_agent._context_compaction
            self.assertEqual(cp2.added_frozen_acts, [1, 2, 3, 4, 5, 6, 7])

            # /undocompact must remove 1..7 added by compactions, while preserving manual act 0!
            undo = service.restore_context_compaction("host")
            self.assertTrue(undo["restored"])
            self.assertEqual(undo["removed_frozen_acts"], [1, 2, 3, 4, 5, 6, 7])
            self.assertIsNone(service.host_agent._context_compaction)
            self.assertEqual(
                sorted(service.state.actor_chapter_digests("host").keys()),
                [0],
            )

    def test_parse_failure_falls_back_cleanly_to_single_l3_without_polluting_digests(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            # Model ignores === CHAPTER === format and returns plain L3 summary
            client = _make_client(["- 游戏进度: 第6章\n- 确认事实/公开线索: 纯L3兜底"])
            cfg = {"model": "fake-model", "max_tokens": 4096}
            registry = SessionRegistry(
                GameSessionFactory(PROJECT_ROOT), tmp, client=client, config=cfg
            )
            record = registry.create("juben", owner_id="alice")
            service = record.service
            service.start_game(human_pid=1, client=client, config=cfg)
            for act in range(1, 7):
                service.state.advance_to(act)
                service.state.append_chapter_unlock(act, f"推进{act}")
                service.append_discuss("player1", f"发言{act}")

            res = service.compress_context("host")
            self.assertEqual(res["l2_mode"], "fallback_l3")
            self.assertEqual(res["frozen_acts"], [])
            self.assertEqual(service.state.actor_chapter_digests("host"), {})
            hist = service.build_history("host", include_chapter_events=True)
            self.assertTrue(hist[0]["content"].startswith("[历史压缩摘要]"))
            self.assertIn("纯L3兜底", hist[0]["content"])

    def test_tight_budget_collapses_frozen_l2_to_compact_l3(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            client = _make_client([
                _format_l2_reply([0, 1, 2, 3], "- 游戏进度: 第6章"),
                "- 游戏进度: 第6章\n- 核心摘要: 全部L2已折叠为单条紧凑L3",
            ])
            cfg = {"model": "fake-model", "max_tokens": 4096}
            registry = SessionRegistry(
                GameSessionFactory(PROJECT_ROOT), tmp, client=client, config=cfg
            )
            record = registry.create("juben", owner_id="alice")
            service = record.service
            service.start_game(human_pid=1, client=client, config=cfg)
            for act in range(1, 7):
                service.state.advance_to(act)
                service.state.append_chapter_unlock(act, f"推进{act}")
                service.append_discuss("player1", f"发言{act}")

            service.set_context_compaction_token_limit(100)

            # Force tokens: initial > 100, while frozen_acts present > 100, after L2->L3 collapse <= 100
            def fake_estimate(_actor, _agent, messages):
                has_digest = any(
                    str(m.get("content") or "").startswith("[章节冻结摘要]")
                    for m in messages
                )
                has_summary = any(
                    str(m.get("content") or "").startswith("[历史压缩摘要]")
                    for m in messages
                )
                if not has_summary:
                    return 500
                if has_digest:
                    return 180  # L2 list alone exceeds 100
                return 60  # Collapsed single L3 fits under 100

            with patch.object(service, "_estimate_actor_tokens", side_effect=fake_estimate):
                triggered = service._maybe_auto_compress("host")

            self.assertTrue(triggered)
            cp = service.host_agent._context_compaction
            self.assertIsNotNone(cp)
            self.assertEqual(cp.frozen_acts, [])
            self.assertEqual(cp.added_frozen_acts, [0, 1, 2, 3])
            self.assertIn("紧凑L3", cp.summary)
            # /undocompact still cleans up the L2 digests written during this compaction
            undo = service.restore_context_compaction("host")
            self.assertEqual(undo["removed_frozen_acts"], [0, 1, 2, 3])
            self.assertEqual(service.state.actor_chapter_digests("host"), {})

    def test_checkpoint_roundtrip_and_legacy_deserialization(self) -> None:
        legacy = {
            "actor": "host",
            "summary": "旧版摘要",
            "summarized_raw_message_count": 5,
            "last_injected_act": 4,
            "recent_start_act": 2,
            "recent_context": [],
            "previous_full_context": [],
            "previous_raw_message_count": 5,
            "previous_last_injected_act": 4,
            "previous_chapter_anchors": [],
            "created_at": 123.0,
        }
        cp_legacy = ContextCompactionCheckpoint.from_dict(legacy)
        self.assertEqual(cp_legacy.frozen_acts, [])
        self.assertEqual(cp_legacy.added_frozen_acts, [])

        cp_new = ContextCompactionCheckpoint.from_dict(
            {**legacy, "frozen_acts": [2, 0, 1, 1], "added_frozen_acts": [1, 2]}
        )
        self.assertEqual(cp_new.frozen_acts, [0, 1, 2])
        self.assertEqual(cp_new.added_frozen_acts, [1, 2])
        d = cp_new.to_dict()
        self.assertEqual(d["frozen_acts"], [0, 1, 2])
        self.assertEqual(d["added_frozen_acts"], [1, 2])

    def test_compaction_preserves_agent_thinking_mode_and_effort_for_kv_cache(self) -> None:
        """When utility tier shares the same model/endpoint as the agent, context_compress must
        match the agent's exact thinking type + reasoning_effort (as well as tools) so upstream
        KV Prefix Cache does not split into a separate cold bucket."""
        with tempfile.TemporaryDirectory() as tmp:
            client = _make_client([])
            cfg = {
                "model": "deepseek-flash",
                "base_url": "https://api.deepseek.com",
                "thinking": "enabled",
                "reasoning_effort": "high",
                "player_thinking": "disabled",
                "player_reasoning_effort": "low",
                "max_tokens": 30000,
            }
            registry = SessionRegistry(
                GameSessionFactory(PROJECT_ROOT), tmp, client=client, config=cfg
            )
            record = registry.create("juben", owner_id="alice")
            service = record.service
            service.start_game(human_pid=1, client=client, config=cfg)

            sample_msgs = [{"role": "system", "content": "sys"}, {"role": "user", "content": "hi"}]
            host_normal_kw = service.host_agent._request_kwargs(sample_msgs, tools=True, stream=True)
            host_compress_kw = service._context_compression_request_kwargs(
                service.host_agent,
                sample_msgs,
                utility_config={**cfg, "thinking": "disabled"},
                preserve_prefix_tools=True,
                pending_l2_count=8,
            )
            # Host compression matches host's exact extra_body.thinking & tools for full KV cache hit
            self.assertEqual(host_compress_kw["extra_body"], host_normal_kw["extra_body"])
            self.assertEqual(
                host_compress_kw["extra_body"],
                {"thinking": {"type": "enabled", "effort": "high"}},
            )
            self.assertEqual(host_compress_kw["tools"], host_normal_kw["tools"])
            self.assertGreaterEqual(host_compress_kw["max_tokens"], 1200 + 900 * 8 + 4096)

            # Non-batch host compression with thinking=enabled also gets reasoning headroom (<= 8192)
            host_l3_kw = service._context_compression_request_kwargs(
                service.host_agent,
                sample_msgs,
                utility_config={**cfg, "thinking": "disabled"},
                preserve_prefix_tools=True,
                pending_l2_count=0,
            )
            self.assertEqual(host_l3_kw["extra_body"], host_normal_kw["extra_body"])
            self.assertEqual(host_l3_kw["max_tokens"], 8192)

            # Player with thinking=disabled keeps thinking=disabled
            p2_agent = service.ai_player_agents[2]
            p2_normal_kw = p2_agent._request_kwargs(sample_msgs, tools=True, stream=True)
            p2_compress_kw = service._context_compression_request_kwargs(
                p2_agent,
                sample_msgs,
                utility_config={**cfg, "thinking": "disabled"},
                preserve_prefix_tools=True,
                pending_l2_count=5,
            )
            self.assertEqual(p2_compress_kw["extra_body"], p2_normal_kw["extra_body"])
            self.assertEqual(p2_compress_kw["extra_body"], {"thinking": {"type": "disabled"}})

            # Different utility model or non-prefix call keeps thinking=disabled
            diff_model_kw = service._context_compression_request_kwargs(
                service.host_agent,
                sample_msgs,
                utility_config={**cfg, "model": "deepseek-chat", "thinking": "disabled"},
                preserve_prefix_tools=True,
                pending_l2_count=0,
            )
            self.assertEqual(diff_model_kw["extra_body"], {"thinking": {"type": "disabled"}})
            self.assertNotIn("tools", diff_model_kw)
            self.assertLessEqual(diff_model_kw["max_tokens"], 2048)

            no_prefix_kw = service._context_compression_request_kwargs(
                service.host_agent,
                sample_msgs,
                utility_config={**cfg, "thinking": "disabled"},
                preserve_prefix_tools=False,
                pending_l2_count=0,
            )
            self.assertEqual(no_prefix_kw["extra_body"], {"thinking": {"type": "disabled"}})
            self.assertLessEqual(no_prefix_kw["max_tokens"], 2048)


if __name__ == "__main__":
    unittest.main()
