"""Thread-safe event history and fan-out for multiplayer rooms."""

from __future__ import annotations

import queue
import threading
import time
from collections import deque
from dataclasses import dataclass, field
from typing import Any, Iterable, Optional


@dataclass(frozen=True)
class RoomEvent:
    """One immutable room event."""

    seq: int
    type: str
    data: Any = None
    durable: bool = True
    created_at: float = field(default_factory=time.time)


@dataclass(eq=False)
class RoomSubscription:
    """A subscriber's replay snapshot and live event queue."""

    queue: queue.Queue[RoomEvent]
    replay: tuple[RoomEvent, ...] = ()
    resync_required: bool = False
    overflowed: bool = False
    revoked: bool = False
    last_seq: int = 0
    first_seq: int = 0


class RoomEventHub:
    """Keep bounded room history and fan events out without blocking."""

    def __init__(
        self,
        history_limit: int = 1000,
        subscriber_queue_size: int = 256,
        events: Iterable[RoomEvent] = (),
        last_seq: Optional[int] = None,
    ) -> None:
        if history_limit < 0:
            raise ValueError("history_limit must be non-negative")
        if subscriber_queue_size <= 0:
            raise ValueError("subscriber_queue_size must be positive")

        self._lock = threading.RLock()
        self._history: deque[RoomEvent] = deque(maxlen=history_limit)
        self._durable_history: deque[RoomEvent] = deque(maxlen=history_limit)
        self._subscribers: set[RoomSubscription] = set()
        self._last_seq = max(0, int(last_seq or 0))
        self._subscriber_queue_size = subscriber_queue_size

        for event in events:
            if not isinstance(event, RoomEvent) or event.seq <= 0:
                continue
            self._history.append(event)
            if event.durable:
                self._durable_history.append(event)
            self._last_seq = max(self._last_seq, event.seq)

    @property
    def last_seq(self) -> int:
        """Return the sequence number of the most recently appended event."""
        with self._lock:
            return self._last_seq

    @property
    def first_seq(self) -> int:
        """Return the oldest retained event sequence, or zero when empty."""
        with self._lock:
            sequences = [
                event.seq
                for event in self._history
                if event.seq
            ]
            sequences.extend(
                event.seq
                for event in self._durable_history
                if event.seq
            )
            return min(sequences, default=0)

    def append(
        self,
        event_type: str,
        data: Any = None,
        durable: bool = True,
    ) -> RoomEvent:
        """Append an event and enqueue it for every current subscriber."""
        with self._lock:
            self._last_seq += 1
            event = RoomEvent(
                seq=self._last_seq,
                type=event_type,
                data=data,
                durable=bool(durable),
                created_at=time.time(),
            )
            self._history.append(event)
            if event.durable:
                self._durable_history.append(event)

            for subscription in tuple(self._subscribers):
                try:
                    subscription.queue.put_nowait(event)
                except queue.Full:
                    subscription.overflowed = True
                    subscription.resync_required = True

            return event

    def subscribe(self, after_seq: int = 0) -> RoomSubscription:
        """Create a subscriber with replay and future events in sequence."""
        if after_seq < 0:
            raise ValueError("after_seq must be non-negative")

        with self._lock:
            subscription = RoomSubscription(
                queue=queue.Queue(maxsize=self._subscriber_queue_size),
                replay=self._events_after_locked(after_seq),
                resync_required=self._requires_resync_locked(after_seq),
                last_seq=self._last_seq,
                first_seq=self.first_seq,
            )
            self._subscribers.add(subscription)
            return subscription

    def unsubscribe(self, subscription: RoomSubscription) -> None:
        """Stop future delivery to ``subscription``; safe to call twice."""
        with self._lock:
            self._subscribers.discard(subscription)

    def replay_after(self, after_seq: int) -> tuple[RoomEvent, ...]:
        """Return retained events with sequence numbers greater than the cursor."""
        if after_seq < 0:
            raise ValueError("after_seq must be non-negative")
        with self._lock:
            return self._events_after_locked(after_seq)

    def durable_events(self) -> tuple[RoomEvent, ...]:
        """Return the retained durable events in sequence order."""
        with self._lock:
            return tuple(
                sorted(
                    self._durable_history,
                    key=lambda event: event.seq,
                )
            )

    def _events_after_locked(self, after_seq: int) -> tuple[RoomEvent, ...]:
        events_by_seq = {
            event.seq: event
            for event in self._history
            if event.seq > after_seq
        }
        events_by_seq.update(
            {
                event.seq: event
                for event in self._durable_history
                if event.seq > after_seq
            }
        )
        return tuple(
            events_by_seq[seq]
            for seq in sorted(events_by_seq)
        )

    def _requires_resync_locked(self, after_seq: int) -> bool:
        if after_seq > self._last_seq:
            return True
        if after_seq == self._last_seq:
            return False

        expected_seq = after_seq + 1
        for event in self._events_after_locked(after_seq):
            if event.seq != expected_seq:
                return True
            expected_seq += 1
        return expected_seq <= self._last_seq


__all__ = ["RoomEvent", "RoomEventHub", "RoomSubscription"]
