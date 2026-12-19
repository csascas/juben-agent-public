"""Unit tests for the standalone context-compression base module."""
import json
import pickle
import unittest
from types import SimpleNamespace
from unittest.mock import patch

from deepseek_app.application import context_compression as cc


class CompressionPromptTests(unittest.TestCase):
    def test_prompts_are_non_empty_and_distinct(self) -> None:
        host = cc.CONTEXT_HOST_COMPRESSION_PROMPT
        player = cc.CONTEXT_PLAYER_COMPRESSION_PROMPT

        self.assertIsInstance(host, str)
        self.assertIsInstance(player, str)
        self.assertTrue(host.strip())
        self.assertTrue(player.strip())
        self.assertNotEqual(host, player)

    def test_prompts_require_structured_sections(self) -> None:
        required = [
            "游戏进度",
            "确认事实",
            "人物关系",
            "未解决问题",
            "连续性约束",
            "不确定信息",
        ]
        for keyword in required:
            with self.subTest(keyword=keyword):
                self.assertIn(keyword, cc.CONTEXT_HOST_COMPRESSION_PROMPT)
                self.assertIn(keyword, cc.CONTEXT_PLAYER_COMPRESSION_PROMPT)

    def test_player_prompt_stays_within_visible_context(self) -> None:
        # AI 玩家压缩只能基于自己可见的上下文，不能补写未知秘密。
        self.assertIn("可见", cc.CONTEXT_PLAYER_COMPRESSION_PROMPT)
        self.assertIn("秘密", cc.CONTEXT_PLAYER_COMPRESSION_PROMPT)
        # 主持人版应覆盖全局剧情。
        self.assertIn("全局", cc.CONTEXT_HOST_COMPRESSION_PROMPT)

    def test_compression_prompt_for_selects_by_actor(self) -> None:
        self.assertEqual(
            cc.compression_prompt_for("host"),
            cc.CONTEXT_HOST_COMPRESSION_PROMPT,
        )
        self.assertEqual(
            cc.compression_prompt_for("player2"),
            cc.CONTEXT_PLAYER_COMPRESSION_PROMPT,
        )
        self.assertTrue(cc.is_host_actor("host"))
        self.assertFalse(cc.is_host_actor("player1"))

    def test_compression_prompt_for_raises_missing_code(self) -> None:
        with patch.object(cc, "CONTEXT_HOST_COMPRESSION_PROMPT", "   "):
            with self.assertRaises(ValueError) as ctx:
                cc.compression_prompt_for("host")
        self.assertEqual(
            str(ctx.exception), cc.CONTEXT_COMPRESSION_PROMPT_MISSING
        )

    def test_missing_prompt_error_code_is_non_empty_string(self) -> None:
        self.assertIsInstance(cc.CONTEXT_COMPRESSION_PROMPT_MISSING, str)
        self.assertTrue(cc.CONTEXT_COMPRESSION_PROMPT_MISSING.strip())


class TokenEstimationTests(unittest.TestCase):
    def test_empty_input_is_zero(self) -> None:
        self.assertEqual(cc.estimate_message_tokens([]), 0)
        self.assertEqual(cc.estimate_message_tokens(None), 0)

    def test_estimation_is_deterministic_and_monotonic(self) -> None:
        short = [{"role": "user", "content": "你好"}]
        long = [{"role": "user", "content": "你好" * 50}]

        self.assertEqual(
            cc.estimate_message_tokens(short),
            cc.estimate_message_tokens(short),
        )
        self.assertGreater(
            cc.estimate_message_tokens(long),
            cc.estimate_message_tokens(short),
        )

    def test_chinese_and_english_are_both_counted(self) -> None:
        chinese = [{"role": "user", "content": "这是一段中文文本" * 10}]
        english = [
            {"role": "user", "content": "this is an english sentence " * 10}
        ]

        chinese_tokens = cc.estimate_message_tokens(chinese)
        english_tokens = cc.estimate_message_tokens(english)

        self.assertGreater(chinese_tokens, 0)
        self.assertGreater(english_tokens, 0)
        # 中文按字估算、英文按约 4 字符 1 token，这里只验证数量级相近而非相等。
        self.assertLess(
            abs(chinese_tokens - english_tokens), chinese_tokens * 2
        )

    def test_multiple_messages_accumulate(self) -> None:
        one = [{"role": "user", "content": "abc"}]
        two = [
            {"role": "user", "content": "abc"},
            {"role": "assistant", "content": "def"},
        ]
        self.assertGreater(
            cc.estimate_message_tokens(two),
            cc.estimate_message_tokens(one),
        )

    def test_tool_calls_are_counted(self) -> None:
        without = [
            {
                "role": "assistant",
                "content": "",
            }
        ]
        with_tool = [
            {
                "role": "assistant",
                "content": "",
                "tool_calls": [
                    {
                        "id": "call_1",
                        "type": "function",
                        "function": {
                            "name": "advance_script",
                            "arguments": '{"reason": "推理正确"}',
                        },
                    }
                ],
            }
        ]
        self.assertGreater(
            cc.estimate_message_tokens(with_tool),
            cc.estimate_message_tokens(without),
        )


class SummaryMessageTests(unittest.TestCase):
    def test_summary_message_uses_user_role_and_prefix(self) -> None:
        message = cc.summary_message("游戏进度：第 2 章。")

        self.assertEqual(message["role"], "user")
        self.assertTrue(
            message["content"].startswith(cc.SUMMARY_MESSAGE_PREFIX)
        )
        self.assertIn("第 2 章", message["content"])

    def test_summary_message_strips_whitespace(self) -> None:
        message = cc.summary_message("  摘要内容  ")
        self.assertEqual(
            message["content"],
            f"{cc.SUMMARY_MESSAGE_PREFIX}\n摘要内容",
        )

    def test_summary_message_rejects_empty(self) -> None:
        for bad in ["", "   ", None, 123]:
            with self.subTest(bad=bad):
                with self.assertRaises(ValueError):
                    cc.summary_message(bad)


class ExtractSummaryTests(unittest.TestCase):
    def test_extracts_from_object_choice(self) -> None:
        choice = SimpleNamespace(
            message=SimpleNamespace(content="  结构化摘要  ")
        )
        self.assertEqual(
            cc.extract_summary_from_choice(choice), "结构化摘要"
        )

    def test_extracts_from_dict_choice(self) -> None:
        choice = {"message": {"content": "dict 摘要"}}
        self.assertEqual(
            cc.extract_summary_from_choice(choice), "dict 摘要"
        )

    def test_empty_content_raises(self) -> None:
        empty_cases = [
            None,
            SimpleNamespace(message=SimpleNamespace(content=None)),
            SimpleNamespace(message=SimpleNamespace(content="")),
            SimpleNamespace(message=SimpleNamespace(content="   ")),
            SimpleNamespace(message=None),
            {"message": {"content": ""}},
        ]
        for choice in empty_cases:
            with self.subTest(choice=choice):
                with self.assertRaises(ValueError):
                    cc.extract_summary_from_choice(choice)


class ContextCompactionCheckpointTests(unittest.TestCase):
    def _sample_payload(self) -> dict:
        return {
            "actor": "player2",
            "summary": "游戏进度：第 3 章。\n不确定信息：无。",
            "summarized_raw_message_count": 42,
            "last_injected_act": 3,
            "recent_start_act": 1,
            "recent_context": [
                {"role": "user", "content": "主持人: 新线索"},
                {"role": "assistant", "content": "我是苏晚"},
            ],
            "previous_full_context": [
                {"role": "user", "content": "第一章"},
                {"role": "assistant", "content": "自我介绍"},
            ],
            "previous_raw_message_count": 100,
            "previous_last_injected_act": 5,
            "previous_chapter_anchors": [
                [2, {"role": "user", "content": "[系统提示] 第 1 章"}],
            ],
            "created_at": 1234.5,
        }

    def test_round_trip_through_dict_and_json(self) -> None:
        checkpoint = cc.ContextCompactionCheckpoint.from_dict(
            self._sample_payload()
        )
        restored = cc.ContextCompactionCheckpoint.from_dict(
            json.loads(json.dumps(checkpoint.to_dict()))
        )

        self.assertEqual(restored, checkpoint)
        self.assertEqual(restored.to_dict(), checkpoint.to_dict())

    def test_round_trip_through_pickle(self) -> None:
        checkpoint = cc.ContextCompactionCheckpoint.from_dict(
            self._sample_payload()
        )
        restored = pickle.loads(pickle.dumps(checkpoint))
        self.assertEqual(restored, checkpoint)

    def test_to_dict_matches_expected_json_friendly_shape(self) -> None:
        checkpoint = cc.ContextCompactionCheckpoint.from_dict(
            self._sample_payload()
        )
        data = checkpoint.to_dict()

        # 直接可 JSON 序列化，且章节锚点为 [anchor, chapter] 列表结构。
        json.dumps(data)
        self.assertEqual(
            data["previous_chapter_anchors"][0][0], 2
        )
        self.assertIsInstance(data["previous_chapter_anchors"][0], list)
        self.assertEqual(
            data["recent_context"],
            [
                {"role": "user", "content": "主持人: 新线索"},
                {"role": "assistant", "content": "我是苏晚"},
            ],
        )

    def test_from_dict_missing_fields_use_defaults(self) -> None:
        checkpoint = cc.ContextCompactionCheckpoint.from_dict({})

        self.assertEqual(checkpoint.actor, "")
        self.assertEqual(checkpoint.summary, "")
        self.assertEqual(checkpoint.summarized_raw_message_count, 0)
        self.assertEqual(checkpoint.last_injected_act, -1)
        self.assertEqual(checkpoint.recent_start_act, -1)
        self.assertEqual(checkpoint.recent_context, [])
        self.assertEqual(checkpoint.previous_full_context, [])
        self.assertEqual(checkpoint.previous_raw_message_count, 0)
        self.assertEqual(checkpoint.previous_last_injected_act, -1)
        self.assertEqual(checkpoint.previous_chapter_anchors, [])
        self.assertEqual(checkpoint.created_at, 0.0)

    def test_from_dict_ignores_invalid_items_and_coerces_numbers(self) -> None:
        checkpoint = cc.ContextCompactionCheckpoint.from_dict(
            {
                "actor": "host",
                "last_injected_act": "4",
                "recent_context": [
                    {"role": "user", "content": "ok"},
                    "not-a-dict",
                ],
                "previous_chapter_anchors": [
                    ["3", {"role": "user", "content": "第 3 章"}],
                    ["bad-shape"],
                    [1, "not-a-dict"],
                ],
            }
        )

        self.assertEqual(checkpoint.last_injected_act, 4)
        self.assertEqual(len(checkpoint.recent_context), 1)
        self.assertEqual(len(checkpoint.previous_chapter_anchors), 1)
        self.assertEqual(
            checkpoint.previous_chapter_anchors[0][0], 3
        )

    def test_from_dict_rejects_non_mapping(self) -> None:
        for bad in [None, [], "x", 42]:
            with self.subTest(bad=bad):
                with self.assertRaises(ValueError):
                    cc.ContextCompactionCheckpoint.from_dict(bad)

    def test_from_dict_deep_copies_input_lists(self) -> None:
        payload = self._sample_payload()
        checkpoint = cc.ContextCompactionCheckpoint.from_dict(payload)

        payload["recent_context"][0]["content"] = "外部改动"
        payload["previous_full_context"][0]["content"] = "外部改动"
        payload["previous_chapter_anchors"][0][1]["content"] = "外部改动"

        self.assertEqual(
            checkpoint.recent_context[0]["content"], "主持人: 新线索"
        )
        self.assertEqual(
            checkpoint.previous_full_context[0]["content"], "第一章"
        )
        self.assertEqual(
            checkpoint.previous_chapter_anchors[0][1]["content"],
            "[系统提示] 第 1 章",
        )

    def test_to_dict_deep_copies_output_lists(self) -> None:
        checkpoint = cc.ContextCompactionCheckpoint.from_dict(
            self._sample_payload()
        )
        data = checkpoint.to_dict()

        data["recent_context"][0]["content"] = "返回值被改动"
        data["previous_chapter_anchors"][0][1]["content"] = "返回值被改动"

        self.assertEqual(
            checkpoint.recent_context[0]["content"], "主持人: 新线索"
        )
        self.assertEqual(
            checkpoint.previous_chapter_anchors[0][1]["content"],
            "[系统提示] 第 1 章",
        )

    def test_build_checkpoint_deep_copies_sequences(self) -> None:
        recent = [{"role": "user", "content": "最近"}]
        previous = [{"role": "assistant", "content": "更早"}]
        anchors = [[1, {"role": "user", "content": "章节"}]]

        checkpoint = cc.build_checkpoint(
            actor="host",
            summary="摘要",
            summarized_raw_message_count=10,
            last_injected_act=2,
            recent_start_act=0,
            recent_context=recent,
            previous_full_context=previous,
            previous_raw_message_count=30,
            previous_last_injected_act=4,
            previous_chapter_anchors=anchors,
            created_at=99.0,
        )

        recent[0]["content"] = "外部改动"
        previous[0]["content"] = "外部改动"
        anchors[0][1]["content"] = "外部改动"

        self.assertEqual(checkpoint.recent_context[0]["content"], "最近")
        self.assertEqual(
            checkpoint.previous_full_context[0]["content"], "更早"
        )
        self.assertEqual(
            checkpoint.previous_chapter_anchors[0][1]["content"], "章节"
        )
        self.assertEqual(checkpoint.created_at, 99.0)

    def test_build_checkpoint_defaults_created_at_to_now(self) -> None:
        checkpoint = cc.build_checkpoint(
            actor="host",
            summary="摘要",
            summarized_raw_message_count=0,
            last_injected_act=0,
            recent_start_act=0,
            recent_context=[],
            previous_full_context=[],
            previous_raw_message_count=0,
            previous_last_injected_act=0,
            previous_chapter_anchors=[],
        )
        self.assertGreater(checkpoint.created_at, 0.0)


if __name__ == "__main__":
    unittest.main()
