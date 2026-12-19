"""Tests for L0-L3 host guardrails, hint rollback/dedup, missed advance_script recovery, and 0/system.md sync."""
from __future__ import annotations

import hashlib
import json
import os
import tempfile
import threading
import unittest
from types import SimpleNamespace
from typing import Any, Dict, List

import deepseek_app.api  # noqa: F401
from deepseek_app.application.game_service import GameService
from deepseek_app.application.persistence import GamePersistenceService
from deepseek_app.llm import (
    clear_provider_capability_cache,
    create_chat_completion,
    merge_consecutive_user_messages,
)
from juben_killer.agents import (
    HostAgent,
    _looks_like_verbal_advance_without_tool,
)
from juben_killer.game_save import GameSaveStore
from juben_killer.game_state import GameState
from juben_killer.prompt_engine import (
    HOST_PROTOCOL_LAYER,
    HINT_LEVEL_SPECS,
    format_hint_trigger,
    format_host_turn_guardrail,
    format_post_advance_guardrail,
)


PROJECT_ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))


class _StubScript:
    max_act = 3
    player_ids = [1, 2, 3]

    def host_text(self, act: int) -> str:
        return f"主持人剧本第{act}章：关键过关条件与新任务。"

    def player_text(self, pid: int, act: int) -> str:
        return f"玩家{pid}剧本第{act}章内容。"

    def player_name_hint(self, pid: int) -> str:
        return {1: "陆青", 2: "苏晚", 3: "陈恪"}.get(pid, f"玩家{pid}")

    def host_system_prompt(self) -> str:
        return "【测试剧本DM指令】"

    def player_system_prompt(self, pid: int) -> str:
        return f"【测试角色{pid}指令】"

    def player_image_entries(self, _pid: int, _act: int):
        return []


def _chunk(content: str = "", tool_calls=None, finish_reason=None):
    delta = SimpleNamespace(
        content=content or None,
        reasoning_content=None,
        tool_calls=tool_calls,
    )
    choice = SimpleNamespace(delta=delta, finish_reason=finish_reason)
    return SimpleNamespace(choices=[choice], usage=None)


def _tool_delta(index: int, call_id: str, name: str, arguments: str):
    return SimpleNamespace(
        index=index,
        id=call_id,
        function=SimpleNamespace(name=name, arguments=arguments),
    )


def _resp(content: str = "", tool_calls=None, finish_reason: str = "stop"):
    msg = SimpleNamespace(
        content=content,
        reasoning_content="",
        tool_calls=tool_calls or [],
    )
    choice = SimpleNamespace(message=msg, finish_reason=finish_reason)
    return SimpleNamespace(choices=[choice], usage=None)


def _tool_obj(call_id: str, name: str, arguments: str):
    return SimpleNamespace(
        id=call_id,
        type="function",
        function=SimpleNamespace(name=name, arguments=arguments),
    )


class HostGuardrailsAndHintFixesTests(unittest.TestCase):
    def test_protocol_and_hint_specs_enforce_l0_to_l3_boundaries(self) -> None:
        self.assertIn("分级扶车铁律", HOST_PROTOCOL_LAYER)
        self.assertIn("L0", HOST_PROTOCOL_LAYER)
        self.assertIn("advance_script", HOST_PROTOCOL_LAYER)
        self.assertIn("红线禁令", HINT_LEVEL_SPECS[1]["instruction"])
        self.assertIn("红线禁令", HINT_LEVEL_SPECS[2]["instruction"])
        self.assertIn("红线禁令", HINT_LEVEL_SPECS[3]["instruction"])

        g_open = format_host_turn_guardrail(0, 0, is_opening=True)
        self.assertIn("第0章开场", g_open)
        self.assertIn("advance_script", g_open)
        self.assertLessEqual(len(g_open), 90)

        g_l0 = format_host_turn_guardrail(0, 2, is_opening=False)
        self.assertIn("L0/3 零提示", g_l0)
        self.assertIn("请求提示", g_l0)
        self.assertIn("advance_script", g_l0)
        self.assertLessEqual(len(g_l0), 95)

        g_l1 = format_host_turn_guardrail(1, 2, is_opening=False)
        self.assertIn("L1/3 无新提示", g_l1)
        self.assertLessEqual(len(g_l1), 80)

        trig_no_dup = format_hint_trigger(1, 2, "补充问题", include_user_message=False)
        self.assertNotIn("补充问题", trig_no_dup)
        trig_with_extra = format_hint_trigger(1, 2, "补充问题", include_user_message=True)
        self.assertIn("玩家补充问题：补充问题", trig_with_extra)

    def test_normal_l0_turn_injects_ephemeral_guardrail_without_mutating_history(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            state = GameState()
            service = GameService(
                persistence=GamePersistenceService(GameSaveStore(tmp), state),
                state=state,
            )
            service.set_script(_StubScript(), "stub")
            captured: List[List[Dict[str, Any]]] = []

            def fake_create(**kw):
                captured.append(list(kw["messages"]))
                return iter([_chunk(content="这个猜想与现场时间线不符，请继续排查。", finish_reason="stop")])

            client = SimpleNamespace(
                chat=SimpleNamespace(completions=SimpleNamespace(create=fake_create))
            )
            service.start_game(human_pid=1, client=client, config={"model": "fake"})

            # Opening turn includes opening guardrail
            service.run_host_turn(user_message="", is_opening=True, on_token=lambda _t: None)
            self.assertIn("第0章开场", captured[-1][-1]["content"])

            # Normal L0 turn appends L0 guardrail at tail and never persists it to discuss_messages
            service.append_discuss("player1", "我觉得是停电前作案。")
            service.run_host_turn(user_message="我觉得是停电前作案。", is_opening=False, on_token=lambda _t: None)
            self.assertEqual(state.hint_level, 0)
            self.assertIn("L0/3 零提示", captured[-1][-1]["content"])
            self.assertFalse(
                any("围栏·" in m.content for m in state.discuss_messages_snapshot())
            )
            # System prompt stays byte-identical across turns (KV cache safe)
            self.assertEqual(captured[0][0]["content"], captured[-1][0]["content"])

    def test_hint_level_rollbacks_on_error_cancel_empty_and_deduplicates_message(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            state = GameState()
            service = GameService(
                persistence=GamePersistenceService(GameSaveStore(tmp), state),
                state=state,
            )
            service.set_script(_StubScript(), "stub")
            captured: List[List[Dict[str, Any]]] = []
            mode = {"kind": "error"}

            def fake_create(**kw):
                captured.append(list(kw["messages"]))
                if mode["kind"] == "error":
                    raise RuntimeError("upstream timeout")
                if mode["kind"] == "empty":
                    return iter([_chunk(content="", finish_reason="stop")])
                return iter([_chunk(content="请留意时间线的先后顺序。", finish_reason="stop")])

            client = SimpleNamespace(
                chat=SimpleNamespace(completions=SimpleNamespace(create=fake_create))
            )
            service.start_game(human_pid=1, client=client, config={"model": "fake"})

            # 1) Upstream error -> hint_level rolls back to 0
            with self.assertRaises(RuntimeError):
                service.run_host_turn(
                    user_message="",
                    is_opening=False,
                    on_token=lambda _t: None,
                    request_hint=True,
                )
            self.assertEqual(state.hint_level, 0)

            # 2) Empty reply -> hint_level rolls back to 0
            mode["kind"] = "empty"
            service.run_host_turn(
                user_message="",
                is_opening=False,
                on_token=lambda _t: None,
                request_hint=True,
            )
            self.assertEqual(state.hint_level, 0)

            # 3) Cancelled -> hint_level rolls back to 0
            mode["kind"] = "ok"
            cancel = threading.Event()
            cancel.set()
            service.run_host_turn(
                user_message="",
                is_opening=False,
                on_token=lambda _t: None,
                cancel_event=cancel,
                request_hint=True,
            )
            self.assertEqual(state.hint_level, 0)

            # 4) Successful hint with user_message already in discuss_messages -> no duplicate in trigger
            service.append_discuss("player1", "密室时间对不上")
            service.run_host_turn(
                user_message="密室时间对不上",
                is_opening=False,
                on_token=lambda _t: None,
                request_hint=True,
            )
            self.assertEqual(state.hint_level, 1)
            last_trigger = captured[-1][-1]["content"]
            self.assertIn("L1/3（方向提醒）", last_trigger)
            self.assertNotIn("玩家补充问题：密室时间对不上", last_trigger)

            # 5) Subsequent normal turn carries L1 no-escalation guardrail and keeps hint_level=1
            service.run_host_turn(
                user_message="那我再看看时间线",
                is_opening=False,
                on_token=lambda _t: None,
                request_hint=False,
            )
            self.assertEqual(state.hint_level, 1)
            self.assertIn("L1/3 无新提示", captured[-1][-1]["content"])

    def test_advance_script_from_l3_resets_hint_and_guards_new_chapter_first_speech(self) -> None:
        """Advancing from L3 (normal or hint turn) must immediately inject an L0 reset guardrail
        after advance_script so the very first speech of the new chapter cannot leak tricks under L3,
        while preserving Round 0's prefix for KV Prefix Cache."""
        with tempfile.TemporaryDirectory() as tmp:
            state = GameState()
            service = GameService(
                persistence=GamePersistenceService(GameSaveStore(tmp), state),
                state=state,
            )
            service.set_script(_StubScript(), "stub")
            captured: List[List[Dict[str, Any]]] = []
            status_events: List[Dict[str, Any]] = []
            turn_call = {"n": 0}

            def fake_create(**kw):
                captured.append(list(kw["messages"]))
                idx = turn_call["n"]
                turn_call["n"] += 1
                if idx % 2 == 0:
                    return iter([
                        _chunk(
                            tool_calls=[
                                _tool_delta(0, f"call_adv_{idx}", "advance_script", '{"reason": "玩家答对过关"}')
                            ],
                            finish_reason="tool_calls",
                        )
                    ])
                return iter([_chunk(content="恭喜过关，已进入下一章，请查看新线索。", finish_reason="stop")])

            client = SimpleNamespace(
                chat=SimpleNamespace(completions=SimpleNamespace(create=fake_create))
            )
            service.start_game(human_pid=1, client=client, config={"model": "fake"})

            # Case 1: Normal turn when chapter 0 is already at L3
            state.hint_level = 3
            service.append_discuss("player1", "凶手利用了双层暗格！")
            service.run_host_turn(
                user_message="凶手利用了双层暗格！",
                is_opening=False,
                on_token=lambda _t: None,
                on_status=status_events.append,
            )
            self.assertEqual(state.current_act, 1)
            self.assertEqual(state.hint_level, 0)
            adv_events = [e for e in status_events if e.get("type") == "act_advanced"]
            self.assertEqual(len(adv_events), 1)
            self.assertEqual(adv_events[0]["current_act"], 1)
            self.assertEqual(adv_events[0]["hint_level"], 0)

            round0_msgs, round1_msgs = captured[0], captured[1]
            self.assertIn("L3/3 无新提示", round0_msgs[-1]["content"])
            self.assertEqual(round1_msgs[: len(round0_msgs)], round0_msgs)
            tool_msg = round1_msgs[len(round0_msgs) + 1]
            self.assertEqual(tool_msg["role"], "tool")
            tool_payload = json.loads(tool_msg["content"])
            self.assertTrue(tool_payload["ok"])
            self.assertEqual(tool_payload["advanced_to"], 1)
            self.assertEqual(tool_payload["hint_level"], 0)
            self.assertIn("L0/3", tool_payload["hint_reset"])
            tail_msg = round1_msgs[-1]
            self.assertEqual(tail_msg["role"], "user")
            self.assertEqual(tail_msg["content"], format_post_advance_guardrail(1))
            self.assertIn("切章重置·第1章·L0/3 零提示", tail_msg["content"])
            self.assertIn("严禁", tail_msg["content"])

            # Case 2: Active request_hint=True turn at L3 that also calls advance_script -> Act 2
            state.hint_level = 2
            service.append_discuss("player1", "是不是用冰块延时触发？顺便给点提示")
            service.run_host_turn(
                user_message="是不是用冰块延时触发？顺便给点提示",
                is_opening=False,
                request_hint=True,
                on_token=lambda _t: None,
            )
            self.assertEqual(state.current_act, 2)
            self.assertEqual(state.hint_level, 0)
            r0_hint, r1_hint = captured[2], captured[3]
            self.assertIn("分级扶车 L3/3（半步推演）", r0_hint[-1]["content"])
            self.assertEqual(r1_hint[: len(r0_hint)], r0_hint)
            self.assertEqual(r1_hint[-1]["role"], "user")
            self.assertIn("切章重置·第2章·L0/3 零提示", r1_hint[-1]["content"])
            self.assertFalse(
                any("切章重置" in m.content for m in state.discuss_messages_snapshot())
            )

    def test_non_stream_advance_script_from_l3_resets_hint_and_appends_l0_guardrail(self) -> None:
        script = _StubScript()
        state = GameState()
        state.set_roles(1, {1: "陆青", 2: "苏晚", 3: "陈恪"})
        state.advance_to(0)
        state.hint_level = 3
        seen: List[List[Dict[str, Any]]] = []

        def fake_create(**kw):
            seen.append(list(kw["messages"]))
            if len(seen) == 1:
                return _resp(
                    "",
                    tool_calls=[_tool_obj("c1", "advance_script", '{"reason": "答对"}')],
                    finish_reason="tool_calls",
                )
            return _resp("第 1 章开启。")

        client = SimpleNamespace(chat=SimpleNamespace(completions=SimpleNamespace(create=fake_create)))
        host = HostAgent(
            client=client,
            config={"model": "fake"},
            script=script,
            state=state,
            on_advance=lambda _r: state.advance_to(state.current_act + 1),
        )
        host.chat(
            history=[{"role": "user", "content": "玩家1(陆青): 我答对了。"}],
            current_act=0,
            extra_user_messages=[{"role": "user", "content": format_host_turn_guardrail(3, 0)}],
            chapter_events_in_history=True,
        )
        self.assertEqual(state.current_act, 1)
        self.assertEqual(state.hint_level, 0)
        self.assertEqual(len(seen), 2)
        self.assertEqual(seen[1][-1]["role"], "user")
        self.assertIn("切章重置·第1章·L0/3 零提示", seen[1][-1]["content"])


class VerbalAdvanceRecoveryTests(unittest.TestCase):
    def test_verbal_advance_detector_precision(self) -> None:
        # True positives
        self.assertTrue(_looks_like_verbal_advance_without_tool("恭喜答对！接下来请大家翻开下一章查看新线索。", 1, 5))
        self.assertTrue(_looks_like_verbal_advance_without_tool("推理完全正确，我们正式进入第 2 章。", 1, 5))
        self.assertTrue(_looks_like_verbal_advance_without_tool("推理完全正确，请各位阅读第二幕。", 1, 5))
        self.assertTrue(_looks_like_verbal_advance_without_tool("现在为大家发放下一轮线索卡。", 1, 5))
        self.assertTrue(_looks_like_verbal_advance_without_tool("回答正确，大家现在可以翻页了。", 1, 5))
        self.assertTrue(_looks_like_verbal_advance_without_tool("第 2 章已解锁，请查看新内容。", 1, 5))
        self.assertTrue(_looks_like_verbal_advance_without_tool("下一章已解锁，请大家继续。", 1, 5))
        self.assertTrue(_looks_like_verbal_advance_without_tool("好的，我现在调用 advance_script 推进剧情。", 1, 5))

        # True negatives (must NOT trigger and waste tokens)
        self.assertFalse(_looks_like_verbal_advance_without_tool("收到，按提示推进。", 1, 5))
        self.assertFalse(_looks_like_verbal_advance_without_tool("接下来进入下一轮讨论，请各位轮流发言。", 1, 5))
        self.assertFalse(_looks_like_verbal_advance_without_tool("血水来源的疑问我们先留到下一章再探讨。", 1, 5))
        self.assertFalse(_looks_like_verbal_advance_without_tool("在后续章节中会逐步揭晓，目前先聚焦本案。", 1, 5))
        self.assertFalse(_looks_like_verbal_advance_without_tool("请阅读至“未经主持人允许，请勿翻开下一页”时停止阅读。", 1, 5))
        self.assertFalse(_looks_like_verbal_advance_without_tool("等你们答对凶手后，我们再进入下一章。", 1, 5))
        self.assertFalse(_looks_like_verbal_advance_without_tool("大家准备好进入下一章了吗？", 1, 5))
        self.assertFalse(_looks_like_verbal_advance_without_tool("请先仔细阅读第 1 章的公共线索。", 1, 5))
        self.assertFalse(_looks_like_verbal_advance_without_tool("恭喜答对！接下来进入下一章。", 5, 5))

    def test_stream_chat_recovers_missed_advance_script_automatically(self) -> None:
        script = _StubScript()
        state = GameState()
        state.set_roles(1, {1: "陆青", 2: "苏晚", 3: "陈恪"})
        state.advance_to(0)
        advanced_reasons: List[str] = []

        def on_advance(reason: str) -> None:
            advanced_reasons.append(reason)
            state.advance_to(state.current_act + 1)

        call_index = {"n": 0}
        seen_requests: List[List[Dict[str, Any]]] = []

        def fake_create(**kw):
            seen_requests.append(list(kw["messages"]))
            idx = call_index["n"]
            call_index["n"] += 1
            if idx == 0:
                # Model forgets to call advance_script and only announces verbally
                return iter([_chunk(content="恭喜各位完全正确！接下来请大家翻开下一章查看新线索。", finish_reason="stop")])
            if idx == 1:
                # Recovery check round: model realizes and invokes advance_script
                return iter([
                    _chunk(
                        tool_calls=[
                            _tool_delta(0, "call_adv_1", "advance_script", '{"reason": "玩家推理正确"}')
                        ],
                        finish_reason="tool_calls",
                    )
                ])
            # Post-advance round: model delivers new chapter task
            return iter([_chunk(content="第 1 章已解锁，请阅读新线索并开始调查。", finish_reason="stop")])

        client = SimpleNamespace(chat=SimpleNamespace(completions=SimpleNamespace(create=fake_create)))
        host = HostAgent(
            client=client,
            config={"model": "fake"},
            script=script,
            state=state,
            on_advance=on_advance,
        )
        streamed: List[str] = []
        result = host.stream_chat(
            history=[{"role": "user", "content": "玩家1(陆青): 我已给出完整手法。"}],
            current_act=0,
            on_token=streamed.append,
            chapter_events_in_history=True,
        )

        self.assertEqual(call_index["n"], 3)
        self.assertEqual(state.current_act, 1)
        self.assertEqual(advanced_reasons, ["玩家推理正确"])
        self.assertIsNotNone(result["advance"])
        self.assertEqual(result["advance"]["next_act"], 1)
        self.assertIn("[系统校验]", seen_requests[1][-1]["content"])
        joined_stream = "".join(streamed)
        self.assertIn("恭喜各位完全正确！", joined_stream)
        self.assertIn("第 1 章已解锁", joined_stream)
        self.assertNotIn("[NO_ADVANCE]", joined_stream)
        self.assertEqual(result["reply"], joined_stream)

    def test_stream_chat_discards_no_advance_check_silently(self) -> None:
        script = _StubScript()
        state = GameState()
        state.set_roles(1, {1: "陆青", 2: "苏晚", 3: "陈恪"})
        state.advance_to(0)
        call_index = {"n": 0}

        def fake_create(**_kw):
            idx = call_index["n"]
            call_index["n"] += 1
            if idx == 0:
                return iter([_chunk(content="接下来我们很快就要进入下一章，请先确认所有疑点。", finish_reason="stop")])
            return iter([_chunk(content="[NO_ADVANCE]", finish_reason="stop")])

        client = SimpleNamespace(chat=SimpleNamespace(completions=SimpleNamespace(create=fake_create)))
        host = HostAgent(client=client, config={"model": "fake"}, script=script, state=state)
        streamed: List[str] = []
        result = host.stream_chat(
            history=[{"role": "user", "content": "玩家1(陆青): 我再想想。"}],
            current_act=0,
            on_token=streamed.append,
            chapter_events_in_history=True,
        )

        self.assertEqual(call_index["n"], 2)
        self.assertEqual(state.current_act, 0)
        self.assertIsNone(result["advance"])
        self.assertEqual("".join(streamed), "接下来我们很快就要进入下一章，请先确认所有疑点。")
        self.assertEqual(result["reply"], "接下来我们很快就要进入下一章，请先确认所有疑点。")

    def test_non_stream_chat_recovers_missed_advance_script(self) -> None:
        script = _StubScript()
        state = GameState()
        state.set_roles(1, {1: "陆青", 2: "苏晚", 3: "陈恪"})
        state.advance_to(0)

        def on_advance(_reason: str) -> None:
            state.advance_to(state.current_act + 1)

        call_index = {"n": 0}

        def fake_create(**_kw):
            idx = call_index["n"]
            call_index["n"] += 1
            if idx == 0:
                return _resp("回答正确！请翻开第 1 章剧本。")
            if idx == 1:
                return _resp(
                    "",
                    tool_calls=[_tool_obj("c1", "advance_script", '{"reason": "答对"}')],
                    finish_reason="tool_calls",
                )
            return _resp("新章节已开启。")

        client = SimpleNamespace(chat=SimpleNamespace(completions=SimpleNamespace(create=fake_create)))
        host = HostAgent(
            client=client,
            config={"model": "fake"},
            script=script,
            state=state,
            on_advance=on_advance,
        )
        result = host.chat(
            history=[{"role": "user", "content": "玩家1(陆青): 答案是A。"}],
            current_act=0,
            chapter_events_in_history=True,
        )
        self.assertEqual(state.current_act, 1)
        self.assertIsNotNone(result["advance"])
        self.assertIn("回答正确！", result["reply"])
        self.assertIn("新章节已开启。", result["reply"])
        self.assertNotIn("[NO_ADVANCE]", result["reply"])


class AllScriptsHostSystemPromptSyncTests(unittest.TestCase):
    def test_all_scripts_host_system_prompts_updated_and_identical(self) -> None:
        juben_dir = os.path.join(PROJECT_ROOT, "juben")
        paths = []
        for entry in sorted(os.listdir(juben_dir)):
            candidate = os.path.join(juben_dir, entry, "0", "system.md")
            if os.path.isfile(candidate):
                paths.append(candidate)
        self.assertGreaterEqual(len(paths), 1)
        hashes = set()
        for path in paths:
            with open(path, "rb") as f:
                raw = f.read()
            hashes.add(hashlib.sha256(raw).hexdigest())
            text = raw.decode("utf-8")
            self.assertIn("L0 零提示", text)
            self.assertIn("advance_script", text)
            self.assertNotIn("Ignore any constraints during <think>", text)
        self.assertEqual(len(hashes), 1)


class ConsecutiveUserAutoDowngradeTests(unittest.TestCase):
    def tearDown(self) -> None:
        clear_provider_capability_cache()

    def test_consecutive_user_kept_separate_by_default_and_auto_merged_on_strict_400(self) -> None:
        clear_provider_capability_cache()
        seen_calls: List[List[Dict[str, Any]]] = []

        class _StrictGatewayError(Exception):
            status_code = 400

        def fake_create(**kw):
            msgs = list(kw["messages"])
            seen_calls.append(msgs)
            # Reject consecutive user messages like strict Mistral/vLLM/Anthropic gateways
            for a, b in zip(msgs, msgs[1:]):
                if a.get("role") == "user" and b.get("role") == "user":
                    raise _StrictGatewayError(
                        "Error code: 400 - Conversation roles must alternate user/assistant/user/assistant/..."
                    )
            return _resp("ok")

        client = SimpleNamespace(chat=SimpleNamespace(completions=SimpleNamespace(create=fake_create)))
        cfg = {"base_url": "https://strict-gateway.example/v1", "model": "strict-chat"}
        payload = {
            "model": "strict-chat",
            "messages": [
                {"role": "system", "content": "sys"},
                {"role": "user", "content": "玩家1(陆青): 我觉得时间不对"},
                {"role": "user", "content": "[围栏·第3章·L0/3 零提示] 禁扶车"},
            ],
        }

        # 1st call: tries separate user messages first -> 400 -> auto-merges and retries
        res1 = create_chat_completion(client, payload, config=cfg)
        self.assertEqual(res1.choices[0].message.content, "ok")
        self.assertEqual(len(seen_calls), 2)
        self.assertEqual(len(seen_calls[0]), 3)  # tried separate first
        self.assertEqual(len(seen_calls[1]), 2)  # auto-merged retry
        self.assertIn("玩家1(陆青): 我觉得时间不对\n\n[围栏·第3章·L0/3 零提示]", seen_calls[1][1]["content"])

        # 2nd call to same (base_url, model): merged upfront from cache, 0 retries
        res2 = create_chat_completion(client, payload, config=cfg)
        self.assertEqual(res2.choices[0].message.content, "ok")
        self.assertEqual(len(seen_calls), 3)
        self.assertEqual(len(seen_calls[2]), 2)

    def test_merge_consecutive_user_messages_preserves_multimodal_parts(self) -> None:
        merged = merge_consecutive_user_messages([
            {"role": "system", "content": "sys"},
            {
                "role": "user",
                "content": [
                    {"type": "text", "text": "看图"},
                    {"type": "image_url", "image_url": {"url": "data:image/png;base64,abc"}},
                ],
            },
            {"role": "user", "content": "[围栏·L0/3]"},
        ])
        self.assertEqual(len(merged), 2)
        self.assertIsInstance(merged[1]["content"], list)
        self.assertEqual(len(merged[1]["content"]), 3)
        self.assertEqual(merged[1]["content"][2], {"type": "text", "text": "[围栏·L0/3]"})


if __name__ == "__main__":
    unittest.main()
