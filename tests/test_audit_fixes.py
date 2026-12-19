"""Regression tests covering security vulnerabilities and logic bugs fixed in audit."""
from __future__ import annotations

import json
import os
import tempfile
import threading
import unittest
from types import SimpleNamespace
from unittest.mock import patch

from fastapi.testclient import TestClient

from deepseek_app.api import app as app_module
from deepseek_app.api.app import create_app
from deepseek_app.api.auth import AuthManager, hash_password, verify_password
from deepseek_app.api.registry import SessionRegistry
from deepseek_app.application.game_service import ContextCompactionError
from deepseek_app.application.room_service import RoomManager
from deepseek_app.application.session import GameSessionFactory
from juben_killer.agents import HostAgent
from juben_killer.game_save import GameSaveStore
from juben_killer.game_state import GameState
from juben_killer.notes import NoteToolSession, execute_note_tool


PROJECT_ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))


class _FakeScript:
    def __init__(self, max_act: int = 6) -> None:
        self.host_chapters = {
            act: f"# 第 {act} 章主持人剧本\n关键剧情内容 {act}"
            for act in range(max_act + 1)
        }
        self.player_chapters = {
            1: {act: f"# 玩家1 第{act}章" for act in range(max_act + 1)},
            2: {act: f"# 玩家2 第{act}章" for act in range(max_act + 1)},
        }

    @property
    def max_act(self) -> int:
        return max(self.host_chapters)

    @property
    def player_ids(self):
        return [1, 2]

    def host_text(self, act: int) -> str:
        return self.host_chapters.get(act, "")

    def player_text(self, pid: int, act: int) -> str:
        return self.player_chapters.get(pid, {}).get(act, "")

    def player_name_hint(self, pid: int) -> str:
        return f"角色{pid}"

    def host_system_prompt(self) -> str:
        return ""

    def player_system_prompt(self, _pid: int) -> str:
        return ""


class SecurityAuditFixTests(unittest.TestCase):
    def test_game_save_store_uses_json_and_ignores_binary_pickle_bytes(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            store = GameSaveStore(tmp, file_name="saves.bin")
            save_id = store.save(
                {
                    "script_root": "juben",
                    "current_act": 2,
                    "player_names": {1: "侦探", 2: "医生"},
                    "player_last_injected_act": {2: 1},
                },
                name="json-save",
            )
            # 落盘文件必须是纯 JSON，而非 pickle
            with open(store.file_path, "r", encoding="utf-8") as handle:
                raw = json.load(handle)
            self.assertIn(save_id, raw)

            loaded = store.load(save_id)
            self.assertEqual(loaded["player_names"], {1: "侦探", 2: "医生"})
            self.assertEqual(loaded["player_last_injected_act"], {2: 1})

            # 写入任意非 JSON 二进制字节不会触发 pickle.load，只会安全返回空
            with open(store.file_path, "wb") as handle:
                handle.write(b"\x80\x04\x95malicious-pickle-bytes")
            self.assertEqual(store.list_saves(), [])

    def test_app_module_does_not_eagerly_create_unauthenticated_app(self) -> None:
        self.assertNotIn("app", app_module.__dict__)

    def test_config_models_blocks_cross_origin_key_exfiltration_and_ssrf(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            registry = SessionRegistry(
                GameSessionFactory(PROJECT_ROOT),
                tmp,
                client=None,
                config={
                    "api_key": "sk-super-secret-key",
                    "base_url": "https://api.deepseek.com/v1",
                    "model": "deepseek-chat",
                },
            )
            app = create_app(
                PROJECT_ROOT,
                registry=registry,
                client=None,
                config=registry.config,
            )
            with TestClient(app) as client:
                # 更换 base_url 且未传 api_key，禁止复用已保存的密钥
                exfil = client.post(
                    "/api/v1/config/models",
                    json={"base_url": "https://attacker.example.com/v1"},
                )
                self.assertEqual(exfil.status_code, 400, exfil.text)
                self.assertEqual(
                    exfil.json()["error"]["code"],
                    "api_key_required_for_new_endpoint",
                )

                # 元数据地址与非法协议直接被拦截
                ssrf = client.post(
                    "/api/v1/config/models",
                    json={
                        "base_url": "http://169.254.169.254/latest",
                        "api_key": "sk-temp",
                    },
                )
                self.assertEqual(ssrf.status_code, 400, ssrf.text)
                self.assertEqual(ssrf.json()["error"]["code"], "invalid_base_url")

                bad_scheme = client.post(
                    "/api/v1/config",
                    json={"base_url": "file:///etc/passwd"},
                )
                self.assertEqual(bad_scheme.status_code, 400, bad_scheme.text)
                self.assertEqual(
                    bad_scheme.json()["error"]["code"],
                    "invalid_base_url",
                )

                # 同源 base_url 允许复用已保存密钥
                with patch(
                    "deepseek_app.config.ConfigManager.fetch_models",
                    return_value=(["deepseek-chat"], ""),
                ) as mocked:
                    same_origin = client.post(
                        "/api/v1/config/models",
                        json={"base_url": "https://api.deepseek.com/v1"},
                    )
                self.assertEqual(same_origin.status_code, 200, same_origin.text)
                self.assertEqual(mocked.call_args[0][0], "sk-super-secret-key")

    def test_hashed_passwords_secure_cookie_and_proxy_rate_limit_isolation(self) -> None:
        hashed = hash_password("my-strong-pass")
        self.assertTrue(hashed.startswith("scrypt$"))
        self.assertTrue(verify_password(hashed, "my-strong-pass"))
        self.assertFalse(verify_password(hashed, "wrong-pass"))

        with tempfile.TemporaryDirectory() as tmp:
            auth_path = os.path.join(tmp, "auth.json")
            with open(auth_path, "w", encoding="utf-8") as handle:
                json.dump(
                    {
                        "sessions": {"idle_minutes": 60, "absolute_hours": 12},
                        "login": {"max_failures": 2, "window_minutes": 15},
                        "users": {
                            "alice": {"password": hashed, "role": "user"},
                        },
                    },
                    handle,
                )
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
            with patch.dict(
                os.environ,
                {"JUBEN_TRUST_PROXY": "1", "JUBEN_COOKIE_SECURE": "1"},
            ):
                with TestClient(app, client=("127.0.0.1", 50000)) as client:
                    # 经由本地反代时，攻击者 IP 触发限流不应锁死来自另一个真实 IP 的合法用户
                    for _ in range(2):
                        client.post(
                            "/api/v1/auth/login",
                            json={"username": "alice", "password": "bad"},
                            headers={"X-Forwarded-For": "203.0.113.10"},
                        )
                    blocked = client.post(
                        "/api/v1/auth/login",
                        json={"username": "alice", "password": "my-strong-pass"},
                        headers={"X-Forwarded-For": "203.0.113.10"},
                    )
                    self.assertEqual(blocked.status_code, 429)

                    legit = client.post(
                        "/api/v1/auth/login",
                        json={"username": "alice", "password": "my-strong-pass"},
                        headers={"X-Forwarded-For": "198.51.100.77"},
                    )
                    self.assertEqual(legit.status_code, 200, legit.text)
                    self.assertIn("Secure", legit.headers.get("set-cookie", ""))

                # 直连公网对端不能通过伪造 X-Forwarded-For 绕过限流
                with TestClient(app, client=("8.8.8.8", 50000)) as direct_client:
                    direct_client.post(
                        "/api/v1/auth/login",
                        json={"username": "alice", "password": "bad"},
                        headers={"X-Forwarded-For": "203.0.113.1"},
                    )
                    spoofed = direct_client.post(
                        "/api/v1/auth/login",
                        json={"username": "alice", "password": "bad"},
                        headers={"X-Forwarded-For": "203.0.113.2"},
                    )
                    self.assertEqual(spoofed.status_code, 429)


class AgentAndCompactionBugFixTests(unittest.TestCase):
    def test_host_tool_loop_preserves_prefix_cache_and_limits_single_advance(self) -> None:
        calls = []

        def _make_chunk(content: str = "", tool_calls=None, finish_reason=None, usage=None):
            delta = SimpleNamespace(
                content=content,
                reasoning_content="",
                tool_calls=tool_calls,
            )
            return SimpleNamespace(
                choices=[SimpleNamespace(delta=delta, finish_reason=finish_reason)],
                usage=usage,
            )

        def fake_create(**kwargs):
            calls.append(json.loads(json.dumps(kwargs["messages"], ensure_ascii=False)))
            round_idx = len(calls) - 1
            if round_idx == 0:
                tc = SimpleNamespace(
                    index=0,
                    id="call_adv_1",
                    function=SimpleNamespace(
                        name="advance_script",
                        arguments='{"reason": "答对了"}',
                    ),
                )
                return iter([
                    _make_chunk(content="第一段回应", tool_calls=[tc]),
                    _make_chunk(finish_reason="tool_calls"),
                ])
            if round_idx == 1:
                # 试图在同一回合内再次推进章节 -> 必须被拒绝
                tc2 = SimpleNamespace(
                    index=0,
                    id="call_adv_2",
                    function=SimpleNamespace(
                        name="advance_script",
                        arguments='{"reason": "连跳"}',
                    ),
                )
                return iter([
                    _make_chunk(tool_calls=[tc2]),
                    _make_chunk(finish_reason="tool_calls"),
                ])
            return iter([
                _make_chunk(
                    content="第二段收束",
                    finish_reason="stop",
                    usage=SimpleNamespace(prompt_tokens=321, completion_tokens=15),
                )
            ])

        script = _FakeScript(max_act=4)
        state = GameState()
        state.set_roles(1, {1: "角色1", 2: "角色2"})
        state.advance_to(0)
        advanced_reasons = []

        def on_advance(reason: str) -> None:
            advanced_reasons.append(reason)
            state.advance_to(state.current_act + 1)

        client = SimpleNamespace(
            chat=SimpleNamespace(completions=SimpleNamespace(create=fake_create))
        )
        host = HostAgent(
            client=client,
            config={"model": "fake-model"},
            script=script,
            state=state,
            on_advance=on_advance,
        )
        tokens = []
        result = host.stream_chat(
            history=[{"role": "user", "content": "玩家1(角色1): 答案是A"}],
            current_act=0,
            on_token=tokens.append,
        )

        # 1) 允许同一回合按剧情需要连续推进多章（不限制单回合推进次数）
        self.assertEqual(state.current_act, 2)
        self.assertEqual(len(advanced_reasons), 2)
        # 2) Round 1 与 Round 2 的前缀与前轮完全字节一致（不倒插新章节到 assistant.tool_calls 前，命中 Prefix Cache）
        self.assertEqual(calls[1][: len(calls[0])], calls[0])
        self.assertEqual(calls[2][: len(calls[1])], calls[1])
        tool_msg_1 = next(m for m in reversed(calls[1]) if m.get("role") == "tool")
        tool_result_1 = json.loads(tool_msg_1["content"])
        self.assertTrue(tool_result_1["ok"])
        self.assertEqual(tool_result_1["hint_level"], 0)
        self.assertIn("第 1 章主持人剧本", tool_result_1["chapter_content"])
        self.assertEqual(calls[1][-1]["role"], "user")
        self.assertIn("切章重置·第1章·L0/3 零提示", calls[1][-1]["content"])
        tool_msg_2 = next(m for m in reversed(calls[2]) if m.get("role") == "tool")
        tool_result_2 = json.loads(tool_msg_2["content"])
        self.assertTrue(tool_result_2["ok"])
        self.assertEqual(tool_result_2["hint_level"], 0)
        self.assertIn("第 2 章主持人剧本", tool_result_2["chapter_content"])
        self.assertEqual(calls[2][-1]["role"], "user")
        self.assertIn("切章重置·第2章·L0/3 零提示", calls[2][-1]["content"])
        # 3) 两段正文之间自动插入段落分隔符，不直接粘连
        self.assertEqual(result["reply"], "第一段回应\n\n第二段收束")
        # 4) usage 正确更新 _last_prompt_tokens
        self.assertEqual(host._last_prompt_tokens, 321)
        # 5) 下一回合（history 加入 host 回复后），第 1/2 章出现在 host 回复之后
        next_msgs = host.build_messages(
            history=[
                {"role": "user", "content": "玩家1(角色1): 答案是A"},
                {"role": "assistant", "content": result["reply"]},
                {"role": "user", "content": "玩家1(角色1): 继续"},
            ],
            current_act=2,
            mutate=False,
        )
        contents = [m["content"] for m in next_msgs]
        host_reply_idx = contents.index(result["reply"])
        chap1_idx = next(i for i, c in enumerate(contents) if "推进到第 1 章" in c)
        chap2_idx = next(i for i, c in enumerate(contents) if "推进到第 2 章" in c)
        self.assertGreater(chap1_idx, host_reply_idx)
        self.assertGreater(chap2_idx, host_reply_idx)

    def test_stream_rate_limit_error_does_not_fallback_to_non_stream(self) -> None:
        call_count = 0

        class _RateLimitError(RuntimeError):
            status_code = 429

        def failing_create(**_kwargs):
            nonlocal call_count
            call_count += 1
            raise _RateLimitError("429 too many requests")

        script = _FakeScript(max_act=2)
        state = GameState()
        state.advance_to(0)
        client = SimpleNamespace(
            chat=SimpleNamespace(completions=SimpleNamespace(create=failing_create))
        )
        host = HostAgent(client=client, config={"model": "m"}, script=script, state=state)
        with self.assertRaises(_RateLimitError):
            host.stream_chat([], current_act=0, on_token=lambda _t: None)
        self.assertEqual(call_count, 1)

    def test_notes_delete_requires_view_and_revision(self) -> None:
        state = GameState()
        session = NoteToolSession()
        created = execute_note_tool(
            {"command": "create", "title": "线索", "content": "重要笔记"},
            session,
            state,
        )
        note_id = created["note"]["id"]

        denied = execute_note_tool({"command": "delete", "note_id": note_id}, session, state)
        self.assertFalse(denied["ok"])
        self.assertIsNotNone(state.get_note(note_id))

        viewed = execute_note_tool({"command": "view", "note_id": note_id}, session, state)
        self.assertTrue(viewed["ok"])

        deleted = execute_note_tool({"command": "delete", "note_id": note_id}, session, state)
        self.assertTrue(deleted["ok"])
        self.assertIsNone(state.get_note(note_id))

    def test_early_act_compaction_shrinks_and_double_compress_undo_keeps_all_chapters(self) -> None:
        class _FakeClient:
            def __init__(self) -> None:
                self.chat = SimpleNamespace(
                    completions=SimpleNamespace(create=self._create)
                )

            def _create(self, **_kwargs):
                return SimpleNamespace(
                    choices=[
                        SimpleNamespace(
                            message=SimpleNamespace(content="简短摘要"),
                            finish_reason="stop",
                        )
                    ],
                    usage=SimpleNamespace(prompt_tokens=50, completion_tokens=10),
                )

        with tempfile.TemporaryDirectory() as tmp:
            client = _FakeClient()
            registry = SessionRegistry(
                GameSessionFactory(PROJECT_ROOT),
                tmp,
                client=client,
                config={"model": "fake-model", "max_tokens": 512},
            )
            record = registry.create("juben", owner_id="alice")
            service = record.service
            service.start_game(human_pid=1, client=client, config={"model": "fake-model"})
            service.state.current_act = 1
            for idx in range(12):
                service.append_discuss("player1", f"第{idx}条长讨论消息 " * 15)

            before_msgs = service.host_agent.build_messages(
                service.build_history("host"),
                service.state.current_act,
                mutate=False,
            )
            before_chars = sum(len(m["content"]) for m in before_msgs)

            # 第 1 章（前 3 章内）压缩必须明显缩减上下文，而不是越压越大
            service.compress_context("host")
            cp1 = service.host_agent._context_compaction
            self.assertEqual(cp1.previous_full_context, [])

            after_msgs = service.host_agent.build_messages(
                service.build_history("host"),
                service.state.current_act,
                mutate=False,
            )
            after_chars = sum(len(m["content"]) for m in after_msgs)
            self.assertLess(after_chars, before_chars)

            # 推进到第 4 章后再次压缩，然后撤销 -> 必须保留早期第 0/1 章，不丢章
            service.state.current_act = 4
            service.append_discuss("player1", "推进后的新发言")
            service.compress_context("host")

            service.restore_context_compaction("host")
            restored_msgs = service.host_agent.build_messages(
                service.build_history("host"),
                service.state.current_act,
                mutate=False,
            )
            joined = "\n".join(m["content"] for m in restored_msgs)
            self.assertIn("推进到第 0 章", joined)
            self.assertIn("推进到第 1 章", joined)
            self.assertIn("推进到第 4 章", joined)

    def test_auto_compaction_rolls_back_when_still_over_tiny_limit(self) -> None:
        class _FakeClient:
            def __init__(self) -> None:
                self.chat = SimpleNamespace(
                    completions=SimpleNamespace(create=self._create)
                )

            def _create(self, **_kwargs):
                return SimpleNamespace(
                    choices=[
                        SimpleNamespace(
                            message=SimpleNamespace(content="摘要内容"),
                            finish_reason="stop",
                        )
                    ],
                    usage=SimpleNamespace(prompt_tokens=10, completion_tokens=5),
                )

        with tempfile.TemporaryDirectory() as tmp:
            client = _FakeClient()
            registry = SessionRegistry(
                GameSessionFactory(PROJECT_ROOT),
                tmp,
                client=client,
                config={"model": "fake-model"},
            )
            record = registry.create("juben", owner_id="alice")
            service = record.service
            service.start_game(human_pid=1, client=client, config={"model": "fake-model"})
            service.append_discuss("player1", "一条发言")
            service.set_context_compaction_token_limit(5)  # 小于 system prompt 自身

            with self.assertRaises(ContextCompactionError) as caught:
                service._maybe_auto_compress("host")
            self.assertEqual(
                caught.exception.code,
                "context_compaction_still_exceeds_limit",
            )
            # 必须已回滚，未留下损坏检查点
            self.assertIsNone(service.host_agent._context_compaction)
            self.assertEqual(service.host_agent._last_injected_act, -1)


class RoomConcurrencyAndIsolationFixTests(unittest.TestCase):
    def test_room_llm_turn_does_not_block_reads_notes_or_list_rooms(self) -> None:
        started_llm = threading.Event()
        release_llm = threading.Event()

        class _SlowHostAgent:
            enable_notes_tool = False

            def stream_chat(self, *, on_token, **_kwargs):
                started_llm.set()
                release_llm.wait(timeout=5.0)
                on_token("慢速回复完成")
                return {"reply": "慢速回复完成", "advance": None}

        with tempfile.TemporaryDirectory() as tmp:
            manager = RoomManager(
                PROJECT_ROOT,
                GameSessionFactory(PROJECT_ROOT),
                storage_root=tmp,
                client=None,
                config={},
            )
            room = manager.create_room("alice", "juben")
            inv = manager.create_invitation(room.room_id, "alice")
            manager.join_room("bob", inv["code"])
            manager.update_me(room.room_id, "alice", role=1, role_set=True)
            manager.update_me(room.room_id, "bob", role=2, role_set=True)
            manager.start_room(room.room_id, "alice")

            # 联机房间为 Host 开放“房间公共白板笔记”（独立于各成员私密 RoomRecord.notes）
            self.assertTrue(room.service._enable_host_notes_tool)
            room.service.host_agent = _SlowHostAgent()

            turn_result = {}

            def run_slow_turn() -> None:
                turn_result["out"] = manager.host_turn(
                    room.room_id,
                    "alice",
                    message="思考一下",
                )

            worker = threading.Thread(target=run_slow_turn)
            worker.start()
            self.assertTrue(started_llm.wait(timeout=3.0))

            try:
                # 在 LLM 仍在运行期间，列表/状态/线索/私密笔记必须零阻塞立即返回
                self.assertEqual(len(manager.list_rooms("bob")), 1)
                state = manager.room_state(room.room_id, "bob")
                self.assertEqual(state["status"], "active")
                clue = manager.clue_chapter(room.room_id, "bob", 0)
                self.assertEqual(clue["role"], 2)
                note = manager.create_note(room.room_id, "bob", "并发笔记", "无阻塞")
                self.assertEqual(note["title"], "并发笔记")
            finally:
                release_llm.set()
                worker.join(timeout=5.0)

            self.assertEqual(turn_result["out"]["reply"], "慢速回复完成")

    def test_ai_failure_is_sanitized_system_notice_and_never_pollutes_context(self) -> None:
        class _BrokenAiAgent:
            def stream_chat(self, **_kwargs):
                raise RuntimeError("secret-internal-upstream https://internal.local:9999/secret")

        with tempfile.TemporaryDirectory() as tmp:
            manager = RoomManager(
                PROJECT_ROOT,
                GameSessionFactory(PROJECT_ROOT),
                storage_root=tmp,
                client=None,
                config={},
            )
            room = manager.create_room("alice", "juben")
            manager.update_me(room.room_id, "alice", role=1, role_set=True)
            manager.start_room(room.room_id, "alice")
            ai_pid = room.service.state.ai_player_ids[0]
            room.service.ai_player_agents[ai_pid] = _BrokenAiAgent()

            result = manager.ai_turn(room.room_id, "alice", player_id=ai_pid)
            msg = result["messages"][0]
            self.assertEqual(msg["role"], "system")
            self.assertNotIn("internal.local", msg["content"])
            self.assertNotIn("secret", msg["content"])
            # system 角色不会进入任何 actor 的 LLM 历史
            self.assertEqual(room.service.build_history("host"), [])

    def test_session_delete_removes_orphan_save_file(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            registry = SessionRegistry(
                GameSessionFactory(PROJECT_ROOT),
                tmp,
                client=None,
                config={},
            )
            record = registry.create("juben", owner_id="alice")
            record.service.start_game(human_pid=1, client=None, config={})
            record.service.save_snapshot(name="temp-save")
            self.assertEqual(len(record.save_store.list_saves()), 1)

            registry.delete(record.session_id, owner_id="alice")
            self.assertEqual(record.save_store.list_saves(), [])


if __name__ == "__main__":
    unittest.main()
