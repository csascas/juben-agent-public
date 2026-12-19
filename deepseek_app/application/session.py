"""Reusable factories for assembling independent web game sessions."""
from typing import Any, Callable, Dict, Optional

from juben_killer.agents import AIPlayerAgent, HostAgent
from juben_killer.game_save import GameSaveStore
from juben_killer.game_state import GameState
from juben_killer.juben_loader import ScriptBundle, load_script

from .events import EventSink
from .game_service import GameService
from .persistence import GamePersistenceService


ScriptLoader = Callable[[str, str], ScriptBundle]
StateFactory = Callable[[], GameState]
SaveStoreFactory = Callable[[str], GameSaveStore]
PersistenceFactory = Callable[[GameSaveStore, GameState], GamePersistenceService]
ServiceFactory = Callable[..., GameService]
HostAgentFactory = Callable[..., HostAgent]
AIPlayerAgentFactory = Callable[..., AIPlayerAgent]


class GameSessionFactory:
    """Build fully wired :class:`GameService` instances for one application.

    The normal server path uses the defaults so every session receives its own
    :class:`GameState` and :class:`GameSaveStore`. Callers can still inject a
    store for isolated storage or restore an existing serialized session.
    """

    def __init__(
        self,
        project_root: str,
        script_loader: ScriptLoader = load_script,
        state_factory: StateFactory = GameState,
        save_store_factory: SaveStoreFactory = GameSaveStore,
        persistence_factory: PersistenceFactory = GamePersistenceService,
        service_factory: ServiceFactory = GameService,
        host_agent_factory: HostAgentFactory = HostAgent,
        ai_player_agent_factory: AIPlayerAgentFactory = AIPlayerAgent,
    ) -> None:
        self.project_root = project_root
        self._script_loader = script_loader
        self._state_factory = state_factory
        self._save_store_factory = save_store_factory
        self._persistence_factory = persistence_factory
        self._service_factory = service_factory
        self._host_agent_factory = host_agent_factory
        self._ai_player_agent_factory = ai_player_agent_factory

    def create(
        self,
        *,
        event_sink: Optional[EventSink] = None,
        script_root: str = "",
        state: Optional[GameState] = None,
        save_store: Optional[GameSaveStore] = None,
        client: Any = None,
        config: Optional[Dict[str, Any]] = None,
        load_script_now: bool = True,
    ) -> GameService:
        """Create and configure one game session.

        Args:
            event_sink: Optional adapter for UI- or transport-independent
                application events.
            script_root: Script directory relative to ``project_root``.
            state: Existing state to reuse. When omitted, ``state_factory`` is
                called and the returned service owns a fresh state.
            save_store: Existing save store to reuse. When omitted, the
                configured ``save_store_factory`` creates one for this session.
            client: Optional OpenAI-compatible client. It may be configured
                later through the returned service.
            config: Runtime configuration passed to the service.
            load_script_now: Load ``project_root/script_root`` immediately when
                true. Set to false when the caller restores an existing
                serialized session.

        Returns:
            A configured :class:`GameService` instance.
        """
        session_state = state if state is not None else self._state_factory()
        session_save_store = (
            save_store
            if save_store is not None
            else self._save_store_factory(self.project_root)
        )
        persistence = self._persistence_factory(session_save_store, session_state)
        service = self._service_factory(
            persistence=persistence,
            state=session_state,
            event_sink=event_sink,
            host_agent_factory=self._host_agent_factory,
            ai_player_agent_factory=self._ai_player_agent_factory,
        )
        service.configure_runtime(client, config or {})

        if load_script_now:
            script = self._script_loader(self.project_root, script_root)
            service.set_script(script, script_root=script_root)
        else:
            service.set_script(None, script_root=script_root)

        return service

    def load_script(self, script_root: str = "") -> ScriptBundle:
        """Load a script through the same injectable loader used by ``create``."""
        return self._script_loader(self.project_root, script_root)


__all__ = ["GameSessionFactory"]
