"""Tests for message act/id metadata exposure across session and room APIs."""
from __future__ import annotations

import tempfile
import unittest

import deepseek_app.api  # noqa: F401
from deepseek_app.api.routes import _message_payload
from deepseek_app.api.schemas import ChatMessageResponse, RoomMessageResponse
from deepseek_app.application.game_service import GameService
from deepseek_app.application.persistence import GamePersistenceService
from deepseek_app.application.room_service import _messages_snapshot
from juben_killer.game_save import GameSaveStore
from juben_killer.game_state import GameState


def _make_service() -> GameService:
    state = GameState()
    store = GameSaveStore(tempfile.mkdtemp(prefix="juben_test_act_"))
    persistence = GamePersistenceService(store=store, state=state)
    return GameService(persistence=persistence, state=state)


class TestMessageActMetadata(unittest.TestCase):
    def test_session_state_and_stream_payload_expose_act_and_id(self) -> None:
        service = _make_service()
        service.state.set_roles(1, {1: "玩家一", 2: "玩家二"})
        service.state.advance_to(0)
        service.append_discuss("host", "序幕开场白", message_id="m0")
        service.append_discuss("player1", "我先说两句", message_id="m1")

        service.state.advance_to(1)
        service.append_discuss("host", "恭喜进入第一章！", message_id="m2")
        service.append_discuss("player2", "第一章线索很有意思", message_id="m3")

        state = service.session_state()
        msgs = state["discuss_messages"]
        self.assertEqual([m["id"] for m in msgs], ["m0", "m1", "m2", "m3"])
        self.assertEqual([m["act"] for m in msgs], [0, 0, 1, 1])

        # Validate Pydantic schema compatibility (including legacy messages without act/id)
        parsed = [ChatMessageResponse(**m) for m in msgs]
        self.assertEqual([p.act for p in parsed], [0, 0, 1, 1])
        legacy = ChatMessageResponse(role="host", content="old", timestamp=1.0)
        self.assertEqual(legacy.act, -1)
        self.assertEqual(legacy.id, "")

        # Stream payload helper includes act and id
        snapshot = service.state.discuss_messages_snapshot()
        stream_payload = _message_payload(snapshot[-1])
        self.assertEqual(stream_payload["id"], "m3")
        self.assertEqual(stream_payload["act"], 1)

    def test_room_messages_snapshot_exposes_act(self) -> None:
        service = _make_service()
        service.state.set_roles(1, {1: "玩家一", 2: "玩家二"})
        service.state.advance_to(2)
        service.append_discuss(
            "player1", "联机讨论消息", message_id="rm1", sender_username="alice"
        )

        items = _messages_snapshot(service, viewer_actor="player1")
        self.assertEqual(len(items), 1)
        self.assertEqual(items[0]["act"], 2)
        parsed = RoomMessageResponse(**items[0])
        self.assertEqual(parsed.act, 2)
        self.assertEqual(parsed.id, "rm1")


if __name__ == "__main__":
    unittest.main()
