"""UI-independent events published by the application service layer."""

from dataclasses import dataclass
from typing import Protocol, Union


@dataclass(frozen=True)
class HostAdvanced:
    next_act: int
    reason: str


@dataclass(frozen=True)
class NotesChanged:
    pass


@dataclass(frozen=True)
class RelationSuggestionCreated:
    suggestion_id: str
    summary: str = ""
    node_count: int = 0
    edge_count: int = 0


@dataclass(frozen=True)
class HostStreamToken:
    token: str


@dataclass(frozen=True)
class DiscussStreamToken:
    token: str


@dataclass(frozen=True)
class DiscussStreamBegin:
    player_id: int
    name: str


@dataclass(frozen=True)
class TurnCompleted:
    actor: str
    reply: str


@dataclass(frozen=True)
class GameError:
    message: str


ApplicationEvent = Union[
    HostAdvanced,
    NotesChanged,
    RelationSuggestionCreated,
    HostStreamToken,
    DiscussStreamToken,
    DiscussStreamBegin,
    TurnCompleted,
    GameError,
]


class EventSink(Protocol):
    def publish(self, event: ApplicationEvent) -> None:
        """Publish an application event to an outer adapter."""


class NullEventSink:
    def publish(self, event: ApplicationEvent) -> None:
        return None
