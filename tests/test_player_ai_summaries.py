"""Tests for player-POV AI Notes summary and Host-cached anti-spoiler Relation Board drafting."""
from __future__ import annotations

import json
import os
import tempfile
import unittest
from types import SimpleNamespace
from typing import Any, Dict, List

from fastapi.testclient import TestClient

from deepseek_app.api.app import create_app
from deepseek_app.api.auth import AuthManager
from deepseek_app.api.registry import SessionRegistry
from deepseek_app.application.session import GameSessionFactory
from deepseek_app.application.game_service import GameService
from deepseek_app.application.persistence import GamePersistenceService
from deepseek_app.application.room_service import RoomManager
from juben_killer.game_save import GameSaveStore
from juben_killer.game_state import GameState
from juben_killer.juben_loader import ScriptBundle, load_script


def _resp(content: str = "", tool_calls=None, finish_reason: str = "stop", reasoning: str = ""):
    msg = SimpleNamespace(
        content=content,
        reasoning_content=reasoning,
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


def _write_mini_script_with_images(root: str) -> str:
    juben_dir = os.path.join(root, "juben")
    for sub in ("0", "1", "2"):
        os.makedirs(os.path.join(juben_dir, sub), exist_ok=True)
    with open(os.path.join(juben_dir, "0", "system.md"), "w", encoding="utf-8") as f:
        f.write("你是主持人。")
    with open(os.path.join(juben_dir, "0", "0.md"), "w", encoding="utf-8") as f:
        f.write("【主持人绝密手册第0章】真凶其实是一直伪装的明智邦彦，请保密。")
    with open(os.path.join(juben_dir, "0", "1.md"), "w", encoding="utf-8") as f:
        f.write("【主持人绝密手册第1章】隐藏血缘：陆青和死者是同父异母兄弟，暂未公开。")
    with open(os.path.join(juben_dir, "0", "2.md"), "w", encoding="utf-8") as f:
        f.write("【主持人绝密手册第2章】未来章节真相。")

    with open(os.path.join(juben_dir, "1", "system.md"), "w", encoding="utf-8") as f:
        f.write("你是陆青。")
    with open(os.path.join(juben_dir, "1", "0.md"), "w", encoding="utf-8") as f:
        f.write("# 陆青\n第0章个人背景：你在码头工作，认识船长。")
    with open(os.path.join(juben_dir, "1", "1.md"), "w", encoding="utf-8") as f:
        f.write("第1章个人线索：20:15 你在走廊捡到一枚带编号的铜钥匙。")
    with open(os.path.join(juben_dir, "1", "2.md"), "w", encoding="utf-8") as f:
        f.write("第2章未来未解锁线索：绝密机关图纸。")

    with open(os.path.join(juben_dir, "2", "system.md"), "w", encoding="utf-8") as f:
        f.write("你是苏晚。")
    with open(os.path.join(juben_dir, "2", "0.md"), "w", encoding="utf-8") as f:
        f.write("# 苏晚\n第0章苏晚绝密：你偷偷藏着毒药瓶。")
    with open(os.path.join(juben_dir, "2", "1.md"), "w", encoding="utf-8") as f:
        f.write("第1章苏晚私密线索：21:00 你烧毁了账本。")
    with open(os.path.join(juben_dir, "2", "2.md"), "w", encoding="utf-8") as f:
        f.write("第2章苏晚未来内容。")

    # Tiny valid 1x1 PNG for inspect_image test under player1 act 0 and act 1
    png_bytes = (
        b"\x89PNG\r\n\x1a\n\x00\x00\x00\rIHDR\x00\x00\x00\x01\x00\x00\x00\x01"
        b"\x08\x02\x00\x00\x00\x90wS\xde\x00\x00\x00\x0cIDATx\x9cc\xf8\xcf\xc0"
        b"\x00\x00\x03\x01\x01\x00\x18\xdd\x8d\xb0\x00\x00\x00\x00IEND\xaeB`\x82"
    )
    os.makedirs(os.path.join(juben_dir, "1", "0"), exist_ok=True)
    os.makedirs(os.path.join(juben_dir, "1", "1"), exist_ok=True)
    with open(os.path.join(juben_dir, "1", "0", "act0_map.png"), "wb") as f:
        f.write(png_bytes)
    with open(os.path.join(juben_dir, "1", "1", "act1_key.png"), "wb") as f:
        f.write(png_bytes)

    return juben_dir


class PlayerAiSummariesUnitTests(unittest.TestCase):
    def test_note_summary_is_strictly_player_pov_host_tier_and_supports_new_and_append(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            juben_dir = _write_mini_script_with_images(tmp)
            script = load_script(tmp, "juben")
            state = GameState()
            service = GameService(
                persistence=GamePersistenceService(GameSaveStore(os.path.join(tmp, "saves")), state),
                state=state,
            )
            service.set_script(script, juben_dir)

            captured_kwargs: List[Dict[str, Any]] = []
            replies = [
                _resp("# 案情全局梳理\n\n## 核心时间线\n- **20:15** 走廊拾获铜钥匙", reasoning="思考链"),
                _resp("# 补充疑点\n\n- 核对苏晚 20:00 行踪"),
            ]

            def fake_create(**kw):
                captured_kwargs.append(dict(kw))
                return replies.pop(0)

            client = SimpleNamespace(chat=SimpleNamespace(completions=SimpleNamespace(create=fake_create)))
            cfg = {
                "model": "deepseek-flash",
                "base_url": "https://api.deepseek.com",
                "thinking": "enabled",
                "reasoning_effort": "high",
                "player_thinking": "disabled",
                "max_tokens": 30000,
            }
            service.start_game(human_pid=1, client=client, config=cfg)
            service.append_discuss("player1", "我在码头认识船长。")
            service.append_discuss("player2", "我听说书房门锁坏了。")
            state.append_tool_audit("advance_script -> 主持人内部审计记录")
            state.append_whisper(1, "主持人私密告诉陆青：船长留下了一封信。")
            state.append_whisper(2, "主持人私密告诉苏晚：不要暴露毒药。")
            state.advance_to(1)
            state.append_chapter_unlock(1, "推进到第1章")
            service.append_discuss("host", "现在进入第1章调查。")

            # 1) Full summary -> creates new note with Host tier thinking & strict player1 POV
            res1 = service.summarize_notes(scope="full", prompt="重点关注钥匙和时间点")
            self.assertEqual(res1["mode"], "new")
            self.assertEqual(res1["note"]["title"], "案情全局梳理")
            self.assertIn("走廊拾获铜钥匙", res1["note"]["content"])
            self.assertNotIn("# 案情全局梳理", res1["note"]["content"])

            kw1 = captured_kwargs[0]
            self.assertEqual(kw1["model"], "deepseek-flash")
            self.assertEqual(kw1["extra_body"], {"thinking": {"type": "enabled", "effort": "high"}})
            joined = "\n".join(str(m.get("content") or "") for m in kw1["messages"])
            # Includes player1 unlocked chapters, public discussion, whisper to player1, custom prompt
            self.assertIn("你在码头工作", joined)
            self.assertIn("捡到一枚带编号的铜钥匙", joined)
            self.assertIn("船长留下了一封信", joined)
            self.assertIn("重点关注钥匙和时间点", joined)
            # Physically excludes host manual, player2 private script/whisper, tool_audit, future act 2
            self.assertNotIn("主持人绝密手册", joined)
            self.assertNotIn("明智邦彦", joined)
            self.assertNotIn("偷偷藏着毒药瓶", joined)
            self.assertNotIn("不要暴露毒药", joined)
            self.assertNotIn("主持人内部审计记录", joined)
            self.assertNotIn("绝密机关图纸", joined)

            # 2) Append to existing note
            res2 = service.summarize_notes(
                scope="full",
                mode="append",
                target_note_id=res1["note"]["id"],
            )
            self.assertEqual(res2["mode"], "append")
            self.assertEqual(res2["note"]["id"], res1["note"]["id"])
            self.assertIn("走廊拾获铜钥匙", res2["note"]["content"])
            self.assertIn("---", res2["note"]["content"])
            self.assertIn("## 补充疑点", res2["note"]["content"])
            self.assertIn("核对苏晚 20:00 行踪", res2["note"]["content"])

    def test_note_summary_chapter_only_mode_optional_discussion_and_inspect_image(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            juben_dir = _write_mini_script_with_images(tmp)
            script = load_script(tmp, "juben")
            state = GameState()
            service = GameService(
                persistence=GamePersistenceService(GameSaveStore(os.path.join(tmp, "saves")), state),
                state=state,
            )
            service.set_script(script, juben_dir)

            calls: List[Dict[str, Any]] = []

            def fake_create(**kw):
                calls.append(dict(kw))
                # First call asks to inspect act0 (should be blocked!) AND act1 (allowed!)
                if len(calls) == 1:
                    return _resp(
                        "",
                        tool_calls=[
                            _tool_obj("img0", "inspect_image", '{"act": 0, "image_name": "act0_map.png"}'),
                            _tool_obj("img1", "inspect_image", '{"act": 1, "image_name": "act1_key.png"}'),
                        ],
                        finish_reason="tool_calls",
                    )
                return _resp("# 第1章划重点\n\n- 铜钥匙上有编号 07")

            client = SimpleNamespace(chat=SimpleNamespace(completions=SimpleNamespace(create=fake_create)))
            cfg = {"model": "gpt-4o", "base_url": "https://api.openai.com/v1"}
            service.start_game(human_pid=1, client=client, config=cfg)
            service.append_discuss("player2", "第0章讨论发言：码头很冷。")
            state.advance_to(1)
            state.append_chapter_unlock(1, "进入第1章")
            service.append_discuss("player2", "第1章讨论发言：走廊灯灭了。")

            # Chapter 1 ONLY, include_discussion=False
            res = service.summarize_notes(scope="chapters", acts=[1], include_discussion=False)
            self.assertEqual(res["scope"], "chapters")
            self.assertEqual(res["acts"], [1])
            self.assertEqual(res["inspected_images"], ["第1章:act1_key.png"])
            joined0 = "\n".join(str(m.get("content") or "") for m in calls[0]["messages"])
            self.assertIn("捡到一枚带编号的铜钥匙", joined0)
            self.assertNotIn("你在码头工作", joined0)  # act 0 script excluded
            self.assertNotIn("走廊灯灭了", joined0)  # discussion excluded

            # Verify act0 inspect_image was blocked while act1 succeeded and attached image
            tool_msgs = [m for m in calls[1]["messages"] if m.get("role") == "tool"]
            t0 = json.loads(tool_msgs[0]["content"])
            t1 = json.loads(tool_msgs[1]["content"])
            self.assertFalse(t0["ok"])
            self.assertIn("禁止查看其他章节图片", t0["error"])
            self.assertTrue(t1["ok"])
            self.assertTrue(t1["vision_attached"])

            # Now test include_discussion=True for act [1]: includes act1 discussion, still excludes act0!
            calls.clear()

            def fake_create_simple(**kw):
                calls.append(dict(kw))
                return _resp("# 第1章含讨论重点\n\n- 走廊灯灭了且拾获钥匙")

            service.client = SimpleNamespace(
                chat=SimpleNamespace(completions=SimpleNamespace(create=fake_create_simple))
            )
            service.summarize_notes(scope="chapters", acts=[1], include_discussion=True)
            joined_disc = "\n".join(str(m.get("content") or "") for m in calls[0]["messages"])
            self.assertIn("走廊灯灭了", joined_disc)
            self.assertNotIn("码头很冷", joined_disc)
            self.assertNotIn("你在码头工作", joined_disc)

    def test_relation_summary_reuses_host_kv_prefix_cache_guards_spoilers_and_is_readonly(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            juben_dir = _write_mini_script_with_images(tmp)
            script = load_script(tmp, "juben")
            state = GameState()
            service = GameService(
                persistence=GamePersistenceService(GameSaveStore(os.path.join(tmp, "saves")), state),
                state=state,
            )
            service.set_script(script, juben_dir)

            seen_calls: List[Dict[str, Any]] = []

            def fake_create(**kw):
                seen_calls.append(dict(kw))
                # Round 0: model tries forbidden advance_script -> must be blocked without advancing act!
                if len(seen_calls) == 1:
                    return _resp(
                        "",
                        tool_calls=[
                            _tool_obj("bad1", "advance_script", '{"reason": "偷跑"}'),
                        ],
                        finish_reason="tool_calls",
                    )
                # Round 1: model calls suggest_relation_board -> captured cleanly!
                return _resp(
                    "",
                    tool_calls=[
                        _tool_obj(
                            "rel1",
                            "suggest_relation_board",
                            json.dumps(
                                {
                                    "summary": "补全船长与走廊钥匙线索关系",
                                    "nodes": [
                                        {"label": "船长", "note": "在码头与陆青相识"},
                                    ],
                                    "edges": [
                                        {
                                            "source_label": "陆青",
                                            "target_label": "船长",
                                            "label": "码头旧识",
                                            "category": "work",
                                            "direction": "both",
                                            "certainty": "confirmed",
                                            "status": "current",
                                            "evidence": "第0章公开背景",
                                        }
                                    ],
                                },
                                ensure_ascii=False,
                            ),
                        )
                    ],
                    finish_reason="tool_calls",
                )

            client = SimpleNamespace(chat=SimpleNamespace(completions=SimpleNamespace(create=fake_create)))
            cfg = {
                "model": "deepseek-flash",
                "base_url": "https://api.deepseek.com",
                "thinking": "enabled",
                "reasoning_effort": "high",
                "max_tokens": 30000,
            }
            service.start_game(human_pid=1, client=client, config=cfg)
            # Pre-populate player's existing relation board after game start
            state.update_relation_board(
                nodes=[
                    {
                        "id": "n1",
                        "label": "陆青",
                        "aliases": ["船工"],
                        "player_id": 1,
                        "note": "我",
                        "position": {"x": 0.0, "y": 0.0},
                    }
                ],
                edges=[],
                expected_revision=0,
            )
            service.append_discuss("player1", "我认识船长。")
            audit_before = [
                m for m in state.discuss_messages_snapshot() if getattr(m, "kind", "") == "tool_audit"
            ]

            # Build reference host prefix before calling summarize_relation_board
            use_events = service._uses_eventized_chapters()
            host_hist = service.build_history("host", include_chapter_events=use_events)
            ref_host_prefix = service._preview_agent_messages(
                "host",
                service.host_agent,
                host_hist,
                mutate=False,
                chapter_events_in_history=use_events,
            )
            ref_host_kw = service.host_agent._request_kwargs(ref_host_prefix, tools=True, stream=True)

            res = service.summarize_relation_board(
                scope="full",
                prompt="只整理与码头相关的关系",
                incremental=True,
            )

            self.assertTrue(res["used_host_cache"])
            self.assertEqual(state.current_act, 0)  # advance_script was blocked!
            audit_after = [
                m for m in state.discuss_messages_snapshot() if getattr(m, "kind", "") == "tool_audit"
            ]
            self.assertEqual(len(audit_after), len(audit_before))  # no tool_audit pollution

            # Verify 100% KV Prefix Cache parity with host_agent!
            r0 = seen_calls[0]
            self.assertEqual(r0["messages"][: len(ref_host_prefix)], ref_host_prefix)
            self.assertEqual(r0["tools"], ref_host_kw["tools"])
            self.assertEqual(r0["extra_body"], ref_host_kw["extra_body"])
            self.assertEqual(r0["model"], ref_host_kw["model"])

            # Verify trailing prompt has ironclad anti-spoiler + existing canvas + custom prompt
            tail = r0["messages"][-1]["content"]
            self.assertIn("绝对禁止泄露真凶", tail)
            self.assertIn("严禁泄露未公开剧情", tail)
            self.assertIn("陆青（别名:船工", tail)
            self.assertIn("只整理与码头相关的关系", tail)

            # Verify suggestion stored with source='ai_summary' and pending status
            sugg = res["suggestion"]
            self.assertEqual(sugg["status"], "pending")
            self.assertEqual(sugg["source"], "ai_summary")
            self.assertEqual(sugg["summary"], "补全船长与走廊钥匙线索关系")
            self.assertEqual(len(sugg["nodes"]), 1)
            self.assertEqual(len(sugg["edges"]), 1)


class PlayerAiSummariesApiAndRoomIsolationTests(unittest.TestCase):
    def test_single_player_and_multiplayer_room_privacy_isolation_and_persistence(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            _write_mini_script_with_images(tmp)
            auth_path = os.path.join(tmp, "auth.json")
            with open(auth_path, "w", encoding="utf-8") as handle:
                json.dump(
                    {
                        "sessions": {"idle_minutes": 120, "absolute_hours": 12},
                        "login": {"max_failures": 5, "window_minutes": 15},
                        "users": {
                            "alice": {"password": "AlicePass123!", "role": "admin"},
                            "bob": {"password": "BobPass123!", "role": "user"},
                            "carol": {"password": "CarolPass123!", "role": "user"},
                        },
                    },
                    handle,
                    ensure_ascii=False,
                )
            auth = AuthManager.from_file(auth_path)

            def fake_create(**kw):
                tail = str(kw["messages"][-1].get("content") or "")
                if "人物关系板草案" in tail:
                    # Return plain fenced JSON to also test JSON fallback path
                    return _resp(
                        '```json\n{"summary": "AI 私人关系草案", "nodes": [{"label": "船长"}], "edges": [{"source_label": "陆青", "target_label": "船长", "label": "旧识", "category": "friend", "direction": "both", "certainty": "confirmed", "status": "current", "evidence": "公开线索"}]}\n```'
                    )
                return _resp("# AI 整理重点\n\n- 关键线索一")

            client_llm = SimpleNamespace(
                chat=SimpleNamespace(completions=SimpleNamespace(create=fake_create))
            )
            cfg = {"model": "deepseek-flash", "base_url": "https://api.deepseek.com", "thinking": "enabled"}
            factory = GameSessionFactory(tmp)
            registry = SessionRegistry(factory, os.path.join(tmp, "sessions"), client=client_llm, config=cfg)
            room_mgr = RoomManager(
                tmp,
                factory,
                storage_root=os.path.join(tmp, "rooms"),
                client=client_llm,
                config=cfg,
            )
            app = create_app(
                tmp,
                auth=auth,
                registry=registry,
                room_manager=room_mgr,
                client=client_llm,
                config=cfg,
            )
            alice_client = TestClient(app)
            bob_client = TestClient(app)
            carol_client = TestClient(app)
            self.assertEqual(alice_client.post("/api/v1/auth/login", json={"username": "alice", "password": "AlicePass123!"}).status_code, 200)
            self.assertEqual(bob_client.post("/api/v1/auth/login", json={"username": "bob", "password": "BobPass123!"}).status_code, 200)
            self.assertEqual(carol_client.post("/api/v1/auth/login", json={"username": "carol", "password": "CarolPass123!"}).status_code, 200)

            # 1) Single-player session endpoints
            s_resp = alice_client.post("/api/v1/sessions", json={"script_root": "juben"})
            self.assertEqual(s_resp.status_code, 201)
            sid = s_resp.json()["session_id"]
            self.assertEqual(alice_client.post(f"/api/v1/sessions/{sid}/start", json={"human_pid": 1}).status_code, 200)

            ns = alice_client.post(f"/api/v1/sessions/{sid}/notes/ai-summary", json={"scope": "chapters", "acts": [0]})
            self.assertEqual(ns.status_code, 200)
            self.assertEqual(ns.json()["note"]["title"], "AI 整理重点")

            rs = alice_client.post(f"/api/v1/sessions/{sid}/relation-board/ai-summary", json={"scope": "full"})
            self.assertEqual(rs.status_code, 200)
            self.assertEqual(rs.json()["suggestion"]["source"], "ai_summary")
            self.assertEqual(rs.json()["suggestion"]["summary"], "AI 私人关系草案")

            # 2) Multiplayer room endpoints & strict per-member privacy isolation
            r_resp = alice_client.post("/api/v1/rooms", json={"script_root": "juben"})
            self.assertEqual(r_resp.status_code, 201)
            rid = r_resp.json()["room_id"]
            inv = alice_client.post(f"/api/v1/rooms/{rid}/invitations").json()["code"]
            self.assertEqual(bob_client.post("/api/v1/rooms/join", json={"code": inv}).status_code, 200)
            inv2 = alice_client.post(f"/api/v1/rooms/{rid}/invitations").json()["code"]
            self.assertEqual(carol_client.post("/api/v1/rooms/join", json={"code": inv2}).status_code, 200)
            self.assertEqual(alice_client.patch(f"/api/v1/rooms/{rid}/members/me", json={"role": 1, "ready": True}).status_code, 200)
            self.assertEqual(bob_client.patch(f"/api/v1/rooms/{rid}/members/me", json={"role": 2, "ready": True}).status_code, 200)
            # carol stays spectator (no role)
            self.assertEqual(alice_client.post(f"/api/v1/rooms/{rid}/start").status_code, 200)

            # Spectator cannot summarize player-POV notes
            carol_note = carol_client.post(f"/api/v1/rooms/{rid}/notes/ai-summary", json={"scope": "full"})
            self.assertEqual(carol_note.status_code, 400)
            self.assertEqual(carol_note.json()["error"]["code"], "role_required")

            # Alice summarizes personal notes & personal relation board
            alice_note = alice_client.post(f"/api/v1/rooms/{rid}/notes/ai-summary", json={"scope": "full"})
            self.assertEqual(alice_note.status_code, 200)
            self.assertEqual(len(alice_client.get(f"/api/v1/rooms/{rid}/notes").json()), 1)
            self.assertEqual(len(bob_client.get(f"/api/v1/rooms/{rid}/notes").json()), 0)

            alice_rel = alice_client.post(f"/api/v1/rooms/{rid}/relation-board/ai-summary", json={"scope": "full"})
            self.assertEqual(alice_rel.status_code, 200)
            sugg_id = alice_rel.json()["suggestion"]["id"]

            # Alice sees her personal AI relation suggestion; Bob does NOT!
            alice_suggs = alice_client.get(f"/api/v1/rooms/{rid}/relation-board/suggestions").json()
            bob_suggs = bob_client.get(f"/api/v1/rooms/{rid}/relation-board/suggestions").json()
            self.assertEqual(len(alice_suggs), 1)
            self.assertEqual(alice_suggs[0]["source"], "ai_summary")
            self.assertEqual(len(bob_suggs), 0)

            # Alice accepts her personal draft -> only Alice's board updates
            acc = alice_client.post(f"/api/v1/rooms/{rid}/relation-board/suggestions/{sugg_id}/accept")
            self.assertEqual(acc.status_code, 200)
            self.assertGreaterEqual(len(acc.json()["board"]["nodes"]), 1)
            self.assertEqual(len(bob_client.get(f"/api/v1/rooms/{rid}/relation-board").json()["nodes"]), 0)

            # Reload RoomManager from disk -> personal AI relation suggestion & status persist!
            reloaded_mgr = RoomManager(
                tmp,
                factory,
                storage_root=os.path.join(tmp, "rooms"),
                client=client_llm,
                config=cfg,
            )
            reloaded_alice_suggs = reloaded_mgr.list_relation_suggestions(rid, "alice")
            reloaded_bob_suggs = reloaded_mgr.list_relation_suggestions(rid, "bob")
            self.assertEqual(len(reloaded_alice_suggs), 1)
            self.assertEqual(reloaded_alice_suggs[0]["status"], "accepted")
            self.assertEqual(len(reloaded_bob_suggs), 0)


if __name__ == "__main__":
    unittest.main()
