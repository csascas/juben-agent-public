"""Tests for the in-memory multiplayer room event hub."""

import queue
import unittest
from dataclasses import FrozenInstanceError

from deepseek_app.application.room_events import (
    RoomEvent,
    RoomEventHub,
    RoomSubscription,
)


class RoomEventHubTests(unittest.TestCase):
    def test_ordered_sequence_replay_and_live_subscription(self) -> None:
        hub = RoomEventHub(history_limit=10, subscriber_queue_size=8)

        first = hub.append("ready", {"room": "one"})
        second = hub.append("player_joined", {"player": "alice"})
        third = hub.append("token", {"text": "hel"}, durable=False)

        self.assertIsInstance(first, RoomEvent)
        self.assertEqual([first.seq, second.seq, third.seq], [1, 2, 3])
        self.assertEqual(hub.first_seq, 1)
        self.assertEqual(hub.last_seq, 3)
        self.assertEqual(hub.replay_after(1), (second, third))
        self.assertIsInstance(first.created_at, float)
        with self.assertRaises(FrozenInstanceError):
            first.seq = 4  # type: ignore[misc]

        subscription = hub.subscribe(after_seq=2)
        self.assertIsInstance(subscription, RoomSubscription)
        self.assertIsInstance(subscription.queue, queue.Queue)
        self.assertEqual(subscription.queue.maxsize, 8)
        self.assertEqual(subscription.replay, (third,))
        self.assertFalse(subscription.resync_required)

        fourth = hub.append("token", {"text": "lo"}, durable=False)
        self.assertIs(subscription.queue.get_nowait(), fourth)
        self.assertTrue(subscription.queue.empty())

    def test_history_truncation_sets_resync_and_keeps_live_tail(self) -> None:
        hub = RoomEventHub(history_limit=2, subscriber_queue_size=4)
        for seq in range(1, 5):
            hub.append("state", {"seq": seq})

        subscription = hub.subscribe(after_seq=1)

        self.assertEqual(hub.first_seq, 3)
        self.assertEqual(
            [event.seq for event in subscription.replay],
            [3, 4],
        )
        self.assertTrue(subscription.resync_required)

        future = hub.append("state", {"seq": 5})
        self.assertIs(subscription.queue.get_nowait(), future)

    def test_queue_overflow_is_nonblocking_and_marks_subscription(self) -> None:
        hub = RoomEventHub(history_limit=100, subscriber_queue_size=2)
        subscription = hub.subscribe()

        for seq in range(1, 101):
            event = hub.append("token", {"seq": seq}, durable=False)
            self.assertEqual(event.seq, seq)

        self.assertEqual(subscription.queue.qsize(), 2)
        self.assertTrue(subscription.overflowed)
        self.assertTrue(subscription.resync_required)
        self.assertEqual(hub.last_seq, 100)

    def test_durable_history_survives_transient_spam(self) -> None:
        hub = RoomEventHub(history_limit=2, subscriber_queue_size=8)
        first_state = hub.append("state", {"revision": 1})
        for seq in range(20):
            hub.append("token", {"seq": seq}, durable=False)
        second_state = hub.append("state", {"revision": 2})

        retained = hub.replay_after(0)

        self.assertIn(first_state, retained)
        self.assertIn(second_state, retained)
        self.assertEqual(hub.last_seq, second_state.seq)
        self.assertEqual(hub.replay_after(second_state.seq), ())

    def test_unsubscribe_stops_delivery_and_is_idempotent(self) -> None:
        hub = RoomEventHub()
        subscription = hub.subscribe()

        hub.unsubscribe(subscription)
        hub.unsubscribe(subscription)
        hub.append("state", {"ignored": True})

        self.assertTrue(subscription.queue.empty())

    def test_restore_keeps_last_sequence_above_retained_events(self) -> None:
        saved = RoomEvent(
            seq=7,
            type="message.created",
            data={"id": "m1"},
        )
        hub = RoomEventHub(events=[saved], last_seq=9)

        self.assertEqual(hub.last_seq, 9)
        self.assertEqual(hub.durable_events(), (saved,))
        appended = hub.append("message.created", {"id": "m2"})
        self.assertEqual(appended.seq, 10)
        subscription = hub.subscribe(after_seq=9)
        self.assertFalse(subscription.resync_required)
        self.assertEqual(subscription.replay, (appended,))


if __name__ == "__main__":
    unittest.main()
