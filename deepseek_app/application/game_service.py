"""Game-session orchestration independent of HTTP and browser concerns.

The service owns the current script, agents and domain state. Transport and UI
adapters are responsible for turning published events and streamed tokens into
their own output.
"""
import copy
import inspect
import re
import threading
import uuid
from typing import Any, Callable, Dict, List, Mapping, Optional, Sequence, Tuple

from juben_killer.agents import AIPlayerAgent, HostAgent
from juben_killer.game_state import GameState
from juben_killer.juben_loader import ScriptBundle
from juben_killer.prompt_engine import (
    MAX_HINT_LEVEL,
    format_hint_trigger,
    format_host_turn_guardrail,
    resolve_ai_personas,
)

from deepseek_app.api_log import (
    classify_error,
    public_error_message,
    record_request,
    record_response_done,
)
from deepseek_app.llm import (
    adapt_chat_kwargs,
    create_chat_completion,
    record_provider_error,
    resolve_tier_client,
)

from .context_compression import (
    CHAPTER_DIGEST_PREFIX,
    COMPRESSION_MAX_TOKENS_CAP,
    CONTEXT_COMPRESSION_PROMPT_MISSING,
    DEFAULT_RECENT_ACT_SPAN,
    SUMMARY_MESSAGE_PREFIX,
    ContextCompactionCheckpoint,
    TokenCalibrationTracker,
    build_checkpoint,
    chapter_digest_message,
    compaction_notice,
    compression_prompt_for,
    digest_prompt_for,
    estimate_message_tokens,
    extract_summary_from_choice,
    incremental_compression_prompt_for,
    parse_incremental_compaction_output,
    summary_message,
)
from .events import (
    EventSink,
    HostAdvanced,
    NotesChanged,
    NullEventSink,
    RelationSuggestionCreated,
)
from .history import (
    _role_to_display_name,
    build_actor_history,
    format_actor_chapter_message,
    is_message_visible_to_actor,
)
from .notes import NotesService
from .persistence import GamePersistenceService
from .player_assistant import (
    summarize_player_notes,
    summarize_relation_board_draft,
)
from .relation_board import (
    RelationBoardService,
    merge_relation_suggestion_into_board,
)
from .turn_director import (
    DEFAULT_AUTO_MAX_SPEAKERS,
    TurnPlan,
    select_auto_speakers,
)


class ContextCompactionError(RuntimeError):
    """Expected context-compaction failure exposed to API adapters."""

    def __init__(self, code: str, message: str) -> None:
        super().__init__(message)
        self.code = str(code)
        self.message = str(message)


_CHAPTER_INJECTION_RE = re.compile(
    r"^\[系统提示\]\s*剧本已推进到第\s*(\d+)\s*章"
)
_CHAPTER_DIGEST_RE = re.compile(
    r"^\[章节冻结摘要\]\s*第\s*(\d+)\s*章"
)


class GameService:
    """Coordinates one local game session.

    The FastAPI application reuses one instance per session and adapts streamed
    tokens and application events to HTTP/SSE responses.
    """

    def __init__(
        self,
        persistence: GamePersistenceService,
        state: GameState,
        event_sink: Optional[EventSink] = None,
        notes: Optional[NotesService] = None,
        host_agent_factory: Callable[..., HostAgent] = HostAgent,
        ai_player_agent_factory: Callable[..., AIPlayerAgent] = AIPlayerAgent,
        relation_board: Optional[RelationBoardService] = None,
    ) -> None:
        self.state = state
        self.persistence = persistence
        self.notes = notes or NotesService(state)
        self.relation_board = relation_board or RelationBoardService(state)
        self.events: EventSink = event_sink or NullEventSink()
        self._host_agent_factory = host_agent_factory
        self._ai_player_agent_factory = ai_player_agent_factory

        self.script: Optional[ScriptBundle] = None
        self.script_root = "juben"
        self.host_agent: Optional[HostAgent] = None
        self.ai_player_agents: Dict[int, AIPlayerAgent] = {}
        self.client: Any = None
        self.config: Dict[str, Any] = {}
        self.context_compaction_token_limit: int = 0
        self._active_ai_event_sink: Optional[Callable[[Dict[str, Any]], None]] = None
        self._active_status_sink: Optional[Callable[[Dict[str, Any]], None]] = None
        self._active_cancel_event: Optional[threading.Event] = None
        self.token_calibration = TokenCalibrationTracker()
        self._enable_host_notes_tool: bool = True

    # ==================== Runtime setup ====================

    def set_event_sink(self, event_sink: EventSink) -> None:
        self.events = event_sink or NullEventSink()

    def set_script(
        self,
        script: Optional[ScriptBundle],
        script_root: Optional[str] = None,
    ) -> None:
        self.script = script
        if script_root:
            self.script_root = script_root

    def configure_runtime(self, client: Any, config: Dict[str, Any]) -> None:
        self.client = client
        self.config = config or {}

    def start_game(
        self,
        human_pid: int,
        client: Any,
        config: Dict[str, Any],
        ai_personas: Optional[Mapping[Any, Any]] = None,
    ) -> bool:
        """Reset the session and create agents when an API client is available."""
        if self.script is None:
            raise RuntimeError("请先加载剧本")

        self.configure_runtime(client, config)
        self._enable_host_notes_tool = True
        self.state.reset()
        self.state.set_roles(
            human_pid,
            {
                pid: self.script.player_name_hint(pid)
                for pid in self.script.player_ids
            },
        )
        resolved_personas = resolve_ai_personas(
            self.state.ai_player_ids,
            ai_personas,
        )
        self.state.set_ai_personas(resolved_personas)
        self.state.advance_to(0)

        if client is None:
            self.host_agent = None
            self.ai_player_agents = {}
            return False

        self._create_agents()
        return True

    def start_room_game(
        self,
        role_owners: Mapping[int, str],
        client: Any,
        config: Dict[str, Any],
        ai_personas: Optional[Mapping[Any, Any]] = None,
    ) -> bool:
        """Start a multiplayer room while preserving the single-player model.

        ``GameState`` has one compatibility ``human_player_id`` field. For a
        room we use the lowest occupied role as that deterministic marker and
        only create AI agents for roles that no account selected.
        """
        if self.script is None:
            raise RuntimeError("请先加载剧本")

        owners = {
            int(pid): str(username)
            for pid, username in role_owners.items()
        }
        if not owners:
            raise ValueError("至少需要一名玩家选择角色")
        if any(pid not in self.script.player_ids for pid in owners):
            raise ValueError("存在不属于当前剧本的角色")
        if len(set(owners.values())) != len(owners):
            raise ValueError("同一账号不能占用多个角色")

        self.configure_runtime(client, config)
        # 多人房间模式下，state._notes 承担“房间公共白板笔记”职责，与各成员私密笔记隔离
        self._enable_host_notes_tool = True
        self.state.reset()
        with self.state.lock:
            self.state.human_player_id = min(owners)
            self.state.player_names = {
                pid: self.script.player_name_hint(pid)
                for pid in self.script.player_ids
            }
            self.state.ai_player_ids = [
                pid
                for pid in self.script.player_ids
                if pid not in owners
            ]
            self.state.current_act = 0
            self.state.hint_level = 0
        resolved_personas = resolve_ai_personas(
            self.state.ai_player_ids,
            ai_personas,
        )
        self.state.set_ai_personas(resolved_personas)

        if client is None:
            self.host_agent = None
            self.ai_player_agents = {}
            return False

        self._create_agents()
        return True

    def _create_agents(self) -> None:
        if self.script is None or self.client is None:
            self.host_agent = None
            self.ai_player_agents = {}
            return

        host_client, host_config = resolve_tier_client(
            self.client, self.config, tier="host"
        )
        player_client, player_config = resolve_tier_client(
            self.client, self.config, tier="player"
        )

        self.ai_player_agents = {}
        for pid in self.state.ai_player_ids:
            player_kwargs: Dict[str, Any] = {
                "player_id": pid,
                "client": player_client,
                "config": player_config,
                "script": self.script,
                "state": self.state,
                "script_system_prompt": self.script.player_system_prompt(pid),
            }
            try:
                params = inspect.signature(self._ai_player_agent_factory).parameters
                if "on_usage_observed" in params:
                    player_kwargs["on_usage_observed"] = self.token_calibration.observe
                if "persona_id" in params:
                    player_kwargs["persona_id"] = self.state.get_ai_persona(pid)
            except (TypeError, ValueError):
                pass
            self.ai_player_agents[pid] = self._ai_player_agent_factory(**player_kwargs)

        host_kwargs: Dict[str, Any] = {
            "client": host_client,
            "config": host_config,
            "script": self.script,
            "state": self.state,
            "on_advance": self._on_host_advance,
            "on_notes_changed": self._on_notes_changed,
            "script_system_prompt": self.script.host_system_prompt(),
        }
        try:
            host_params = inspect.signature(self._host_agent_factory).parameters
            if "on_usage_observed" in host_params:
                host_kwargs["on_usage_observed"] = self.token_calibration.observe
            if "on_call_ai_players" in host_params:
                host_kwargs["on_call_ai_players"] = self._on_host_call_ai_players
            if "on_relation_suggestion" in host_params:
                host_kwargs["on_relation_suggestion"] = self._on_relation_suggestion
        except (TypeError, ValueError):
            pass
        self.host_agent = self._host_agent_factory(**host_kwargs)
        if hasattr(self.host_agent, "enable_notes_tool"):
            self.host_agent.enable_notes_tool = self._enable_host_notes_tool

    def is_started(self) -> bool:
        """对局是否已经选过角色（章节号 >= 0 且有真人角色）。"""
        with self.state.lock:
            return (
                self.state.current_act >= 0
                and self.state.human_player_id is not None
            )

    def refresh_agents(self) -> bool:
        """用当前 client/config 原地重建 Agents，不重置对局状态。

        设置页保存配置后要用到：已在进行的对局必须立刻可用，而不是要求用户
        「重新开局」（那会清空进度）。重建时保留主持人 / AI 玩家各自的章节
        注入锚点，避免把已经注入过的剧本正文再塞一遍。返回 Agent 是否就绪。
        """
        if self.script is None or self.client is None or not self.is_started():
            self.host_agent = None
            self.ai_player_agents = {}
            return False

        host_state = _injection_state(self.host_agent)
        player_state = {
            pid: _injection_state(agent)
            for pid, agent in self.ai_player_agents.items()
        }

        self._create_agents()

        _restore_injection_state(self.host_agent, host_state)
        for pid, agent in self.ai_player_agents.items():
            _restore_injection_state(agent, player_state.get(pid))
        return self.host_agent is not None

    # ==================== Domain callbacks ====================

    def _on_host_advance(self, reason: str) -> None:
        """Advance one chapter, record eventized chapter_unlock, and publish the domain event."""
        if self.script is None:
            return
        with self.state.lock:
            current_act = self.state.current_act
        next_act = current_act + 1
        if next_act > int(self.script.max_act):
            return
        if self.state.advance_to(next_act):
            self.state.append_chapter_unlock(next_act, reason)
            self.events.publish(HostAdvanced(next_act=next_act, reason=reason))
            emit_status = self._active_status_sink
            if emit_status is not None:
                try:
                    emit_status(
                        {
                            "type": "act_advanced",
                            "current_act": next_act,
                            "hint_level": int(getattr(self.state, "hint_level", 0) or 0),
                            "reason": reason,
                        }
                    )
                except Exception:
                    pass

    def manual_advance(self, reason: str = "") -> Dict[str, Any]:
        """人工应急放行阀：在不依赖模型工具调用的情况下手动推进一章，防止卡关。"""
        if self.script is None:
            raise RuntimeError("请先加载剧本")
        with self.state.lock:
            current_act = int(self.state.current_act)
            if current_act < 0 or self.state.human_player_id is None:
                raise RuntimeError("请先选择角色开局")
            max_act = int(self.script.max_act)
            if current_act >= max_act:
                raise ValueError(f"已经到达最后一章（第 {max_act} 章）")
            next_act = current_act + 1

        clean_reason = str(reason or "").strip() or "玩家确认应急手动推进"
        self.state.advance_to(next_act)
        self.state.append_chapter_unlock(next_act, clean_reason)
        if hasattr(self.state, "append_tool_audit"):
            self.state.append_tool_audit(
                f"manual_advance -> 人工应急推进至第 {next_act} 章（原因：{clean_reason}）"
            )
        self.append_system_notice(
            f"已手动应急推进至第 {next_act} 章，新线索已解锁。"
        )
        self.events.publish(HostAdvanced(next_act=next_act, reason=clean_reason))
        return {
            "previous_act": current_act,
            "current_act": next_act,
            "max_act": max_act,
            "hint_level": int(getattr(self.state, "hint_level", 0) or 0),
            "reason": clean_reason,
        }

    def _on_notes_changed(self) -> None:
        self.events.publish(NotesChanged())
        emit_status = self._active_status_sink
        if emit_status is not None:
            try:
                emit_status({"type": "notes_changed"})
            except Exception:
                pass

    def _on_relation_suggestion(self, result: Dict[str, Any]) -> None:
        suggestion_id = str((result or {}).get("suggestion_id") or "")
        suggestion = (
            self.state.get_relation_suggestion(suggestion_id)
            if suggestion_id and hasattr(self.state, "get_relation_suggestion")
            else None
        )
        summary = str((suggestion or {}).get("summary") or "")
        node_count = int(
            (result or {}).get("node_count")
            or len((suggestion or {}).get("nodes") or [])
        )
        edge_count = int(
            (result or {}).get("edge_count")
            or len((suggestion or {}).get("edges") or [])
        )
        self.events.publish(
            RelationSuggestionCreated(
                suggestion_id=suggestion_id,
                summary=summary,
                node_count=node_count,
                edge_count=edge_count,
            )
        )
        emit_status = self._active_status_sink
        if emit_status is not None:
            try:
                emit_status(
                    {
                        "type": "relation_suggestion",
                        "suggestion_id": suggestion_id,
                        "summary": summary,
                        "node_count": node_count,
                        "edge_count": edge_count,
                    }
                )
            except Exception:
                pass

    # ==================== Conversation use cases ====================

    def append_discuss(
        self,
        role: str,
        content: str,
        *,
        message_id: str = "",
        sender_username: str = "",
    ) -> None:
        """Append one conversation message without coupling the caller to GameState."""
        self.state.append_discuss(
            role,
            content,
            message_id=message_id,
            sender_username=sender_username,
        )

    def append_system_notice(self, content: str) -> bool:
        """写入一条 ``role="system"`` 提示，返回是否真的写入。

        历史构造会跳过 system 角色，所以这类提示只面向界面，不进入任何
        actor 的真实上下文；房间会把新消息转成 ``message.created`` 事件广播。
        """
        text = str(content or "").strip()
        if not text:
            return False
        self.state.append_discuss(
            "system",
            text,
            message_id=uuid.uuid4().hex,
        )
        return True

    def notify_notes_changed(self) -> None:
        """Publish a notes-change event for transports that do not use HostAgent."""
        self.events.publish(NotesChanged())

    def session_state(self) -> Dict[str, Any]:
        """Return a JSON-friendly view for future HTTP API adapters."""
        with self.state.lock:
            human_pid = self.state.human_player_id
            viewer_actor = f"player{human_pid}" if human_pid is not None else "host"
            messages = []
            for message in self.state.discuss_messages_snapshot():
                kind = str(getattr(message, "kind", "speech") or "speech")
                if kind in ("chapter_unlock", "tool_audit"):
                    continue
                if not is_message_visible_to_actor(message, viewer_actor):
                    continue
                item: Dict[str, Any] = {
                    "id": str(getattr(message, "message_id", "") or ""),
                    "role": message.role,
                    "content": message.content,
                    "timestamp": message.timestamp,
                    "act": int(getattr(message, "act", -1)),
                }
                visibility = str(getattr(message, "visibility", "public") or "public")
                if visibility != "public":
                    item["visibility"] = visibility
                messages.append(item)
            return {
                "script_root": self.script_root,
                "current_act": self.state.current_act,
                "human_player_id": self.state.human_player_id,
                "ai_player_ids": list(self.state.ai_player_ids),
                "ai_personas": self.state.ai_personas_snapshot(),
                "hint_level": int(getattr(self.state, "hint_level", 0) or 0),
                "player_names": dict(self.state.player_names),
                "started": self.state.current_act >= 0,
                "agent_ready": self.host_agent is not None,
                "discuss_messages": messages,
                "notes": self.notes.snapshot(),
                "relation_board_suggestions": self.state.relation_suggestions_snapshot(),
            }

    def _uses_eventized_chapters(self) -> bool:
        return bool(
            self.state.has_chapter_unlock_events()
            or self.state.chapter_digests_snapshot()
        )

    def _eventized_history(self, actor: str, start_index: int = 0) -> List[Dict[str, str]]:
        """Project timeline with in-place chapter unlock events and L2 frozen chapter digests."""
        current_act = int(self.state.current_act)
        digests = self.state.actor_chapter_digests(actor)
        digest_before_act = max(0, current_act - DEFAULT_RECENT_ACT_SPAN + 1)

        projected: List[Dict[str, str]] = []
        # 先扫描切片中已显式存在的 chapter_unlock 事件，避免开局写入 chapter_unlock(0) 时重复注入第 0 章
        snapshot = self.state.discuss_messages_snapshot()
        explicit_unlock_acts = set()
        for msg in snapshot[max(0, int(start_index)):]:
            if getattr(msg, "kind", "") == "chapter_unlock":
                explicit_unlock_acts.add(int(getattr(msg, "act", -1)))
        emitted_acts = set(explicit_unlock_acts)

        if start_index == 0 and current_act >= 0 and 0 not in explicit_unlock_acts:
            if 0 < digest_before_act and 0 in digests:
                projected.append(chapter_digest_message(0, digests[0]))
                emitted_acts.add(0)
            else:
                chap0 = format_actor_chapter_message(actor, 0, self.script)
                if chap0 is not None:
                    projected.append(chap0)
                    emitted_acts.add(0)

        projected.extend(
            build_actor_history(
                state=self.state,
                actor=actor,
                script=self.script,
                start_index=start_index,
                include_chapter_events=True,
                chapter_digests=digests,
                digest_before_act=digest_before_act,
            )
        )

        # Safety net: if state.current_act was jumped without chapter_unlock events, inject missing acts
        if start_index == 0 and current_act > 0:
            for act in range(1, current_act + 1):
                if act in emitted_acts:
                    continue
                if act < digest_before_act and act in digests:
                    projected.append(chapter_digest_message(act, digests[act]))
                else:
                    chap = format_actor_chapter_message(actor, act, self.script)
                    if chap is not None:
                        projected.append(chap)
        return projected

    def build_history(
        self,
        actor: str,
        *,
        include_chapter_events: bool = False,
    ) -> List[Dict[str, str]]:
        agent = self._agent_for(actor)
        checkpoint = (
            getattr(agent, "_context_compaction", None)
            if agent is not None
            else None
        )
        if isinstance(checkpoint, ContextCompactionCheckpoint):
            if include_chapter_events:
                suffix = self._eventized_history(
                    actor,
                    start_index=checkpoint.summarized_raw_message_count,
                )
            else:
                suffix = build_actor_history(
                    state=self.state,
                    actor=actor,
                    script=self.script,
                    start_index=checkpoint.summarized_raw_message_count,
                )
            prefix_messages: List[Dict[str, str]] = []
            if checkpoint.frozen_acts:
                digests = self.state.actor_chapter_digests(actor)
                for act in checkpoint.frozen_acts:
                    digest_text = digests.get(int(act))
                    if digest_text:
                        prefix_messages.append(
                            chapter_digest_message(int(act), digest_text)
                        )
            if checkpoint.summary.strip():
                prefix_messages.append(summary_message(checkpoint.summary))
            return [
                *prefix_messages,
                *copy.deepcopy(checkpoint.recent_context),
                *suffix,
            ]
        if include_chapter_events:
            return self._eventized_history(actor, start_index=0)
        return build_actor_history(
            state=self.state,
            actor=actor,
            script=self.script,
        )

    def generate_chapter_digest(self, actor: str, act: int) -> Dict[str, Any]:
        """Generate (or return cached) immutable L2 Frozen Chapter Digest for ``(actor, act)``."""
        agent = self._agent_for(actor)
        if agent is None:
            raise ContextCompactionError(
                "invalid_actor",
                f"actor '{actor}' 不在当前对局中",
            )
        if self.client is None:
            raise ContextCompactionError(
                "agent_not_ready",
                "模型客户端尚未配置，无法生成章节冻结摘要",
            )
        if isinstance(act, bool) or not isinstance(act, int) or act < 0 or act > int(self.state.current_act):
            raise ContextCompactionError(
                "invalid_act",
                f"章节号 {act} 无效或尚未解锁（当前第 {self.state.current_act} 章）",
            )

        existing = self.state.get_chapter_digest(actor, act)
        if existing:
            return {
                "actor": actor,
                "act": act,
                "digest": existing,
                "cached": True,
            }

        chap_messages: List[Dict[str, Any]] = [
            {
                "role": "system",
                "content": agent.system_prompt(act)
                if actor != "host"
                else agent.system_prompt(act, self.state.discuss_messages_snapshot()),
            }
        ]
        chap_msg = format_actor_chapter_message(actor, act, self.script)
        if chap_msg is not None:
            chap_messages.append(chap_msg)
        for msg in self.state.discuss_messages_snapshot():
            if int(getattr(msg, "act", -1)) != act:
                continue
            if not is_message_visible_to_actor(msg, actor):
                continue
            kind = str(getattr(msg, "kind", "speech") or "speech")
            if kind in ("system", "chapter_unlock"):
                continue
            if kind == "tool_audit":
                if actor == "host":
                    chap_messages.append(
                        {"role": "user", "content": f"[工具记录] {msg.content}"}
                    )
                continue
            if msg.role == actor:
                chap_messages.append({"role": "assistant", "content": msg.content})
            else:
                speaker = _role_to_display_name(
                    msg.role, self.script, self.state.human_player_id
                )
                chap_messages.append(
                    {"role": "user", "content": f"{speaker}: {msg.content}"}
                )
        chap_messages.append({"role": "user", "content": digest_prompt_for(actor, act)})

        util_client, util_cfg = resolve_tier_client(
            self.client, self.config, tier="utility"
        )
        kwargs = self._context_compression_request_kwargs(
            agent, chap_messages, utility_config=util_cfg
        )
        call_id = record_request(
            actor, "chapter_digest", kwargs, provider_tier="utility"
        )
        try:
            response = create_chat_completion(
                util_client, kwargs, config=util_cfg
            )
            digest = extract_summary_from_choice(response.choices[0])
        except Exception as exc:
            record_response_done(actor, "chapter_digest", call_id, "", error=exc)
            raise
        record_response_done(
            actor,
            "chapter_digest",
            call_id,
            digest,
            finish_reason=getattr(response.choices[0], "finish_reason", None),
            usage=getattr(response, "usage", None),
        )
        self.state.set_chapter_digest(actor, act, digest)
        return {
            "actor": actor,
            "act": act,
            "digest": digest,
            "cached": False,
        }

    # ==================== Relation board suggestions ====================

    def list_relation_suggestions(self) -> List[Dict[str, Any]]:
        return self.state.relation_suggestions_snapshot()

    def accept_relation_suggestion(
        self,
        suggestion_id: str,
        *,
        board_service: Optional[RelationBoardService] = None,
        node_indices: Optional[List[int]] = None,
        edge_indices: Optional[List[int]] = None,
    ) -> Dict[str, Any]:
        """Merge a pending Host suggestion into the relation board without overwriting existing canvas."""
        target_board_service = board_service or self.relation_board
        suggestions = self.state.relation_suggestions_snapshot()
        suggestion = next(
            (item for item in suggestions if item.get("id") == suggestion_id),
            None,
        )
        if suggestion is None:
            raise KeyError(f"关系板建议 '{suggestion_id}' 不存在")

        board = target_board_service.snapshot()
        merged_nodes, merged_edges = merge_relation_suggestion_into_board(
            list(board.get("nodes") or []),
            list(board.get("edges") or []),
            suggestion,
            node_indices=node_indices,
            edge_indices=edge_indices,
        )

        saved_board = target_board_service.update(
            expected_revision=int(board.get("revision") or 0),
            nodes=merged_nodes,
            edges=merged_edges,
        )
        updated = self.state.set_relation_suggestion_status(
            suggestion_id, "accepted"
        )
        return {"suggestion": updated, "board": saved_board}

    def dismiss_relation_suggestion(self, suggestion_id: str) -> Dict[str, Any]:
        return self.state.set_relation_suggestion_status(
            suggestion_id, "dismissed"
        )

    def summarize_notes(
        self,
        *,
        scope: str = "full",
        acts: Optional[Sequence[int]] = None,
        include_discussion: bool = False,
        prompt: str = "",
        mode: str = "new",
        target_note_id: Optional[str] = None,
        player_id: Optional[int] = None,
    ) -> Dict[str, Any]:
        """以当前玩家视角调用主持人同级模型总结笔记，并写入新建或追加到目标笔记。"""
        if not self.is_started():
            raise RuntimeError("请先选择角色开局")
        if self.client is None:
            raise RuntimeError("模型客户端尚未配置")
        pid = (
            int(player_id)
            if player_id is not None
            else self.state.human_player_id
        )
        if pid is None:
            raise ValueError("请先认领角色后再使用 AI 总结笔记")
        clean_mode = str(mode or "new").strip().lower()
        if clean_mode not in ("new", "append"):
            raise ValueError("mode 必须是 'new' 或 'append'")
        if clean_mode == "append" and not str(target_note_id or "").strip():
            raise ValueError("追加模式必须提供目标笔记 ID")

        generated = summarize_player_notes(
            service=self,
            player_id=int(pid),
            scope=scope,
            acts=acts,
            include_discussion=include_discussion,
            prompt=prompt,
        )

        if clean_mode == "append":
            existing = self.notes.get(str(target_note_id))
            if existing is None:
                raise KeyError(f"笔记 '{target_note_id}' 不存在")
            old_content = str(existing.get("content") or "").rstrip()
            section_heading = f"## {generated['title']}\n\n{generated['content']}"
            merged_content = (
                f"{old_content}\n\n---\n\n{section_heading}"
                if old_content
                else section_heading
            )
            saved_note = self.notes.update(
                str(target_note_id),
                str(existing.get("title") or generated["title"]),
                merged_content,
                int(existing.get("revision") or 1),
            )
        else:
            saved_note = self.notes.create(generated["title"], generated["content"])
        self.notify_notes_changed()
        return {
            "note": saved_note,
            "mode": clean_mode,
            "scope": generated["scope"],
            "acts": generated["acts"],
            "trimmed_messages": generated["trimmed_messages"],
            "inspected_images": generated["inspected_images"],
        }

    def summarize_relation_board(
        self,
        *,
        scope: str = "full",
        acts: Optional[Sequence[int]] = None,
        prompt: str = "",
        incremental: bool = True,
        player_id: Optional[int] = None,
    ) -> Dict[str, Any]:
        """复用主持人热 KV Prefix Cache 生成防剧透个人人物关系板待审核草案。"""
        if not self.is_started():
            raise RuntimeError("请先选择角色开局")
        if self.client is None:
            raise RuntimeError("模型客户端尚未配置")
        pid = (
            int(player_id)
            if player_id is not None
            else self.state.human_player_id
        )
        board_snapshot = self.state.relation_board_snapshot() if incremental else None
        draft = summarize_relation_board_draft(
            service=self,
            player_id=int(pid) if pid is not None else None,
            existing_board=board_snapshot,
            scope=scope,
            acts=acts,
            prompt=prompt,
            incremental=incremental,
        )
        suggestion = self.state.add_relation_suggestion(
            summary=draft["summary"],
            nodes=draft["nodes"],
            edges=draft["edges"],
            source="ai_summary",
        )
        return {
            "suggestion": suggestion,
            "scope": draft["scope"],
            "acts": draft["acts"],
            "used_host_cache": draft["used_host_cache"],
            "inspected_images": draft["inspected_images"],
        }

    def _agent_for(self, actor: str) -> Optional[Any]:
        if actor == "host":
            return self.host_agent
        if actor.startswith("player"):
            tail = actor[6:]
            if tail.isdigit():
                return self.ai_player_agents.get(int(tail))
        return None

    def context_compaction_token_limit_value(self) -> int:
        return max(0, int(self.context_compaction_token_limit))

    def set_context_compaction_token_limit(self, limit: int) -> int:
        if isinstance(limit, bool) or not isinstance(limit, int) or limit < 0:
            raise ValueError("auto_compress_token_limit 必须是非负整数")
        self.context_compaction_token_limit = int(limit)
        return self.context_compaction_token_limit

    def context_compaction_status(self) -> Dict[str, Any]:
        actors: List[Dict[str, Any]] = []
        for actor, agent in self._iter_agents():
            checkpoint = getattr(agent, "_context_compaction", None)
            if isinstance(checkpoint, ContextCompactionCheckpoint):
                actors.append(
                    {
                        "actor": actor,
                        "active": True,
                        "summary_chars": len(checkpoint.summary),
                        "summarized_raw_message_count": int(
                            checkpoint.summarized_raw_message_count
                        ),
                        "recent_start_act": int(checkpoint.recent_start_act),
                        "created_at": float(checkpoint.created_at),
                    }
                )
            else:
                actors.append(
                    {
                        "actor": actor,
                        "active": False,
                        "summary_chars": 0,
                        "summarized_raw_message_count": 0,
                        "recent_start_act": -1,
                        "created_at": 0.0,
                    }
                )
        return {
            "auto_compress_token_limit": self.context_compaction_token_limit_value(),
            "actors": actors,
        }

    def context_compaction_snapshot(self) -> Dict[str, Any]:
        snapshot: Dict[str, Any] = {
            "auto_compress_token_limit": self.context_compaction_token_limit_value(),
            "actors": {},
        }
        for actor, agent in self._iter_agents():
            checkpoint = getattr(agent, "_context_compaction", None)
            if isinstance(checkpoint, ContextCompactionCheckpoint):
                snapshot["actors"][actor] = checkpoint.to_dict()
        return snapshot

    def restore_context_compaction_state(
        self,
        snapshot: Optional[Mapping[str, Any]],
    ) -> None:
        data = snapshot if isinstance(snapshot, Mapping) else {}
        try:
            limit = int(data.get("auto_compress_token_limit") or 0)
        except (TypeError, ValueError):
            limit = 0
        self.context_compaction_token_limit = max(0, limit)

        raw_actors = data.get("actors")
        actor_states = raw_actors if isinstance(raw_actors, Mapping) else {}
        for actor, agent in self._iter_agents():
            raw = actor_states.get(actor)
            if not isinstance(raw, Mapping):
                agent._context_compaction = None
                continue
            try:
                agent._context_compaction = ContextCompactionCheckpoint.from_dict(
                    raw
                )
            except ValueError:
                agent._context_compaction = None

    def restore_context_compaction(self, actor: str) -> Dict[str, Any]:
        agent = self._agent_for(actor)
        if agent is None:
            raise ContextCompactionError(
                "invalid_actor",
                f"actor '{actor}' 不在当前对局中",
            )
        checkpoint = getattr(agent, "_context_compaction", None)
        if not isinstance(checkpoint, ContextCompactionCheckpoint):
            raise ContextCompactionError(
                "context_compaction_not_found",
                f"actor '{actor}' 没有可恢复的压缩上下文",
            )

        added_frozen = list(getattr(checkpoint, "added_frozen_acts", []) or [])
        if added_frozen and hasattr(self.state, "delete_chapter_digests"):
            self.state.delete_chapter_digests(actor, added_frozen)

        agent._context_compaction = None
        agent._last_injected_act = int(
            checkpoint.previous_last_injected_act
        )
        agent._chapter_anchors = copy.deepcopy(
            checkpoint.previous_chapter_anchors
        )
        raw_count = len(self.state.discuss_messages_snapshot())
        replayed = max(
            0,
            raw_count - int(checkpoint.previous_raw_message_count),
        )
        return {
            "actor": actor,
            "restored": True,
            "replayed_raw_message_count": replayed,
            "removed_frozen_acts": added_frozen,
        }

    def _agents_for_compaction_scope(
        self,
        scope: str,
    ) -> List[Tuple[str, Any]]:
        if scope == "host":
            if self.host_agent is None:
                raise ContextCompactionError(
                    "agent_not_ready",
                    "主持人 Agent 尚未初始化，无法压缩上下文",
                )
            return [("host", self.host_agent)]
        if scope == "players":
            agents = [
                (f"player{pid}", agent)
                for pid, agent in sorted(self.ai_player_agents.items())
            ]
            if not agents:
                raise ContextCompactionError(
                    "agent_not_ready",
                    "当前对局没有可压缩的 AI 玩家",
                )
            return agents
        if scope == "all":
            agents = list(self._iter_agents())
            if not agents:
                raise ContextCompactionError(
                    "agent_not_ready",
                    "当前对局没有可压缩的 Actor",
                )
            return agents
        raise ContextCompactionError(
            "invalid_scope",
            f"不支持的上下文压缩范围 '{scope}'",
        )

    def compress_context_scope(self, scope: str) -> Dict[str, Any]:
        """手动压缩一个 actor 作用域；失败时回滚本次已完成的压缩。"""
        if scope not in {"host", "players", "all"}:
            raise ContextCompactionError(
                "invalid_scope",
                f"不支持的上下文压缩范围 '{scope}'",
            )
        agents = self._agents_for_compaction_scope(scope)
        previous_states = [
            (
                actor,
                agent,
                _injection_state(agent),
                self.state.actor_chapter_digests(actor),
            )
            for actor, agent in agents
        ]
        results: List[Dict[str, Any]] = []
        try:
            for actor, _agent in agents:
                results.append(self.compress_context(actor))
        except Exception:
            for actor, agent, previous, prev_digests in previous_states:
                _restore_injection_state(agent, previous)
                if hasattr(self.state, "replace_actor_chapter_digests"):
                    self.state.replace_actor_chapter_digests(actor, prev_digests)
            raise
        self.append_system_notice(
            compaction_notice(
                [str(item.get("actor") or "") for item in results],
                script=self.script,
            )
        )
        return {
            "action": "compress",
            "scope": scope,
            "count": len(results),
            "actors": results,
            "skipped_actors": [],
        }

    def restore_context_scope(self, scope: str) -> Dict[str, Any]:
        """撤销一个 actor 作用域最近一次压缩，未压缩的 actor 会跳过。"""
        if scope not in {"host", "players", "all"}:
            raise ContextCompactionError(
                "invalid_scope",
                f"不支持的上下文压缩范围 '{scope}'",
            )
        agents = self._agents_for_compaction_scope(scope)
        results: List[Dict[str, Any]] = []
        skipped: List[str] = []
        for actor, agent in agents:
            if not isinstance(
                getattr(agent, "_context_compaction", None),
                ContextCompactionCheckpoint,
            ):
                skipped.append(actor)
                continue
            results.append(self.restore_context_compaction(actor))
        if not results:
            raise ContextCompactionError(
                "context_compaction_not_found",
                "选中的 Actor 没有可恢复的压缩上下文",
            )
        self.append_system_notice(
            compaction_notice(
                [str(item.get("actor") or "") for item in results],
                restored=True,
                script=self.script,
            )
        )
        return {
            "action": "restore",
            "scope": scope,
            "count": len(results),
            "actors": results,
            "skipped_actors": skipped,
        }

    def _iter_agents(self):
        if self.host_agent is not None:
            yield "host", self.host_agent
        for pid, agent in sorted(self.ai_player_agents.items()):
            yield f"player{pid}", agent

    def _preview_agent_messages(
        self,
        actor: str,
        agent: Any,
        history: List[Dict[str, Any]],
        extra_user_messages: Optional[List[Dict[str, Any]]] = None,
        *,
        mutate: bool = False,
        chapter_events_in_history: bool = False,
    ) -> List[Dict[str, Any]]:
        """构造消息列表；mutate=False 时尽量避免修改 Agent 内部章节锚点。"""
        extra = list(extra_user_messages or [])
        kwargs: Dict[str, Any] = {}
        if extra:
            kwargs["extra_user_messages"] = extra
        if actor == "host":
            kwargs["discuss_snapshot"] = self.state.discuss_messages_snapshot()
        try:
            sig = inspect.signature(agent.build_messages)
            if "mutate" in sig.parameters:
                kwargs["mutate"] = mutate
            if "chapter_events_in_history" in sig.parameters:
                kwargs["chapter_events_in_history"] = chapter_events_in_history
        except (TypeError, ValueError):
            pass
        return agent.build_messages(
            history,
            self.state.current_act,
            **kwargs,
        )

    def _estimate_actor_tokens(
        self,
        actor: str,
        agent: Any,
        messages: List[Dict[str, Any]],
    ) -> int:
        active_tools = (
            agent._active_tools()
            if hasattr(agent, "_active_tools") and callable(agent._active_tools)
            else None
        )
        ratio = self.token_calibration.ratio_for(actor)
        return estimate_message_tokens(
            messages,
            tools=active_tools,
            calibration_ratio=ratio,
        )

    def _maybe_auto_compress(
        self,
        actor: str,
        extra_user_messages: Optional[List[Dict[str, Any]]] = None,
        *,
        on_status: Optional[Callable[[Dict[str, Any]], None]] = None,
    ) -> bool:
        limit = self.context_compaction_token_limit_value()
        if limit <= 0:
            return False
        agent = self._agent_for(actor)
        if agent is None:
            return False

        use_events = self._uses_eventized_chapters()
        history = self.build_history(actor, include_chapter_events=use_events)
        extra = list(extra_user_messages or [])
        messages = self._preview_agent_messages(
            actor,
            agent,
            history,
            extra,
            mutate=False,
            chapter_events_in_history=use_events,
        )
        if self._estimate_actor_tokens(actor, agent, messages) <= limit:
            return False

        if on_status is not None:
            on_status(
                {
                    "type": "status",
                    "stage": "compacting",
                    "actor": actor,
                    "message": "正在自动压缩上下文，请稍候...",
                }
            )
        previous_state = _injection_state(agent)
        previous_digests = self.state.actor_chapter_digests(actor)
        compacted_meta = self.compress_context(actor)
        compacted_history = self.build_history(
            actor, include_chapter_events=use_events
        )
        compacted_messages = self._preview_agent_messages(
            actor,
            agent,
            compacted_history,
            extra,
            mutate=False,
            chapter_events_in_history=use_events,
        )
        compacted_tokens = self._estimate_actor_tokens(
            actor, agent, compacted_messages
        )
        if compacted_tokens > limit:
            checkpoint = getattr(agent, "_context_compaction", None)
            if isinstance(checkpoint, ContextCompactionCheckpoint) and checkpoint.recent_context:
                # 第 1 级降级：L1 预算驱动热窗口，若保留窗口导致仍超限，逐步裁剪 recent_context 再校验
                trimmed = list(checkpoint.recent_context)
                while trimmed and compacted_tokens > limit:
                    drop = max(1, len(trimmed) // 2)
                    trimmed = trimmed[drop:]
                    checkpoint.recent_context = trimmed
                    compacted_history = self.build_history(
                        actor, include_chapter_events=use_events
                    )
                    compacted_messages = self._preview_agent_messages(
                        actor,
                        agent,
                        compacted_history,
                        extra,
                        mutate=False,
                        chapter_events_in_history=use_events,
                    )
                    compacted_tokens = self._estimate_actor_tokens(
                        actor, agent, compacted_messages
                    )
            if (
                compacted_tokens > limit
                and isinstance(checkpoint, ContextCompactionCheckpoint)
                and checkpoint.frozen_acts
            ):
                # 第 2 级降级：极低预算 + 超长本时 L2 列表自身超限，把多条 L2 合并折叠回单条紧凑 L3 摘要
                if self._collapse_frozen_l2_to_l3(actor, agent, checkpoint):
                    compacted_history = self.build_history(
                        actor, include_chapter_events=use_events
                    )
                    compacted_messages = self._preview_agent_messages(
                        actor,
                        agent,
                        compacted_history,
                        extra,
                        mutate=False,
                        chapter_events_in_history=use_events,
                    )
                    compacted_tokens = self._estimate_actor_tokens(
                        actor, agent, compacted_messages
                    )
            if compacted_tokens > limit:
                # 压缩后仍无法满足上限时必须回滚检查点与新增 L2，避免破坏上下文并锁死后续回合
                _restore_injection_state(agent, previous_state)
                if hasattr(self.state, "replace_actor_chapter_digests"):
                    self.state.replace_actor_chapter_digests(actor, previous_digests)
                raise ContextCompactionError(
                    "context_compaction_still_exceeds_limit",
                    (
                        "压缩后上下文仍超过 "
                        f"{limit} token（预计 {compacted_tokens}）"
                    ),
                )
        self.append_system_notice(
            compaction_notice(
                [actor],
                automatic=True,
                script=self.script,
            )
        )
        if on_status is not None:
            on_status(
                {
                    "type": "status",
                    "stage": "compacted",
                    "actor": actor,
                    "saved_tokens": int(compacted_meta.get("saved_tokens") or 0),
                    "message": "自动上下文压缩已完成。",
                }
            )
        return True

    def _collapse_frozen_l2_to_l3(
        self,
        actor: str,
        agent: Any,
        checkpoint: ContextCompactionCheckpoint,
    ) -> bool:
        """极低预算兜底：把已挂载的多条 L2 单章冻结摘要折叠回单条紧凑 L3 摘要。

        保留 ``checkpoint.added_frozen_acts`` 以便 ``/undocompact`` 仍可无损回滚。
        """
        if not checkpoint.frozen_acts:
            return False
        digests = self.state.actor_chapter_digests(actor)
        blocks: List[str] = []
        for act in checkpoint.frozen_acts:
            text = digests.get(int(act))
            if text:
                blocks.append(f"【第 {act} 章】\n{text}")
        if checkpoint.summary.strip():
            blocks.append(f"【跨章主线状态】\n{checkpoint.summary.strip()}")
        if not blocks:
            checkpoint.frozen_acts = []
            return True

        collapsed = ""
        if self.client is not None:
            try:
                sys_content = (
                    agent.system_prompt(
                        self.state.current_act,
                        self.state.discuss_messages_snapshot(),
                    )
                    if actor == "host" and hasattr(agent, "system_prompt")
                    else (
                        agent.system_prompt(self.state.current_act)
                        if hasattr(agent, "system_prompt")
                        else ""
                    )
                )
                collapse_msgs: List[Dict[str, Any]] = []
                if sys_content:
                    collapse_msgs.append({"role": "system", "content": sys_content})
                collapse_msgs.append(
                    {
                        "role": "user",
                        "content": (
                            "以下是按章节冻结的历史摘要，由于当前上下文预算极紧，请将全部内容合并压缩为"
                            "一份极度精炼的单条结构化摘要（不超过 500 字，仅保留关键时间线、确认事实、"
                            "人物关系、未解问题与角色承诺；严禁调用任何工具，直接输出摘要正文）：\n\n"
                            + "\n\n".join(blocks)
                        ),
                    }
                )
                util_client, util_cfg = resolve_tier_client(
                    self.client, self.config, tier="utility"
                )
                kw = self._context_compression_request_kwargs(
                    agent,
                    collapse_msgs,
                    utility_config=util_cfg,
                    preserve_prefix_tools=False,
                )
                resp = create_chat_completion(util_client, kw, config=util_cfg)
                collapsed = extract_summary_from_choice(resp.choices[0])
            except Exception:
                collapsed = ""

        if not collapsed:
            if checkpoint.summary.strip():
                collapsed = checkpoint.summary.strip()
            else:
                compact_lines = []
                for block in blocks:
                    lines = [ln.strip() for ln in block.splitlines() if ln.strip()]
                    if lines:
                        compact_lines.append(
                            f"{lines[0]}: {' '.join(lines[1:])[:80]}"
                        )
                collapsed = "\n".join(compact_lines)[:800]

        checkpoint.summary = collapsed
        checkpoint.frozen_acts = []
        return True

    @staticmethod
    def _collect_l2_compaction_plan(
        full_context: Sequence[Mapping[str, Any]],
        existing_digests: Mapping[int, str],
        existing_cp: Optional[Any],
        recent_start_act: int,
    ) -> Tuple[List[int], List[int]]:
        """计算本次压缩的 ``(existing_frozen_acts, pending_l2_acts)``。

        - ``existing_frozen_acts``: 已挂载且早于 ``recent_start_act`` 的冻结章（直接保留不动）。
        - ``pending_l2_acts``: 当前在 ``full_context`` 中以原文存在、早于 ``recent_start_act``
          且尚未生成 L2 冻结摘要的旧章（本次压缩一次性增量冻结）。
        """
        existing_frozen: set[int] = set()
        if isinstance(existing_cp, ContextCompactionCheckpoint):
            for act in existing_cp.frozen_acts:
                if act < recent_start_act and act in existing_digests:
                    existing_frozen.add(int(act))

        raw_acts: set[int] = set()
        for msg in full_context[1:]:
            content = str(msg.get("content") or "")
            d_match = _CHAPTER_DIGEST_RE.match(content)
            if d_match:
                act_num = int(d_match.group(1))
                if act_num < recent_start_act and act_num in existing_digests:
                    existing_frozen.add(act_num)
                continue
            c_match = _CHAPTER_INJECTION_RE.match(content)
            if c_match:
                act_num = int(c_match.group(1))
                if act_num < recent_start_act:
                    raw_acts.add(act_num)

        # 若某旧章虽在原文流中出现但库里已有 L2（如之前手动归档），直接归入 existing_frozen 避免重复生成
        for act_num in list(raw_acts):
            if act_num in existing_digests:
                existing_frozen.add(act_num)
                raw_acts.discard(act_num)

        return sorted(existing_frozen), sorted(raw_acts)

    def compress_context(self, actor: str) -> Dict[str, Any]:
        agent = self._agent_for(actor)
        if agent is None:
            raise ContextCompactionError(
                "invalid_actor",
                f"actor '{actor}' 不在当前对局中",
            )
        if self.client is None:
            raise ContextCompactionError(
                "agent_not_ready",
                "模型客户端尚未配置，无法压缩上下文",
            )

        try:
            compression_prompt_for(actor)
        except ValueError as exc:
            if str(exc) == CONTEXT_COMPRESSION_PROMPT_MISSING:
                raise ContextCompactionError(
                    CONTEXT_COMPRESSION_PROMPT_MISSING,
                    "上下文压缩提示词尚未配置",
                ) from exc
            raise

        # 一次性快照讨论消息，避免 build_history 与 raw_count 之间出现竞态差异
        raw_messages = self.state.discuss_messages_snapshot()
        raw_count = len(raw_messages)
        existing_cp = getattr(agent, "_context_compaction", None)
        use_events = self._uses_eventized_chapters()
        history = self.build_history(actor, include_chapter_events=use_events)
        full_context = self._preview_agent_messages(
            actor,
            agent,
            history,
            mutate=True,
            chapter_events_in_history=use_events,
        )
        if not full_context:
            raise ContextCompactionError(
                "empty_context",
                "当前 actor 没有可压缩的上下文",
            )

        # 保留「原始未压缩基线」的章节锚点，避免二次压缩后执行 /undocompact 丢失早期章节
        current_last_act = int(getattr(agent, "_last_injected_act", -1))
        current_anchors = copy.deepcopy(
            list(getattr(agent, "_chapter_anchors", []) or [])
        )
        prev_added_frozen: List[int] = []
        if isinstance(existing_cp, ContextCompactionCheckpoint):
            prev_added_frozen = list(existing_cp.added_frozen_acts)
            uncompacted_len = len(
                build_actor_history(
                    state=self.state,
                    actor=actor,
                    script=self.script,
                )
            )
            previous_anchors = copy.deepcopy(
                list(existing_cp.previous_chapter_anchors)
            )
            seen_acts = set()
            for _idx, chap in previous_anchors:
                match = _CHAPTER_INJECTION_RE.match(
                    str((chap or {}).get("content") or "")
                )
                if match:
                    seen_acts.add(int(match.group(1)))
            for _idx, chap in current_anchors:
                match = _CHAPTER_INJECTION_RE.match(
                    str((chap or {}).get("content") or "")
                )
                act_num = int(match.group(1)) if match else None
                if act_num is not None and act_num in seen_acts:
                    continue
                if act_num is not None:
                    seen_acts.add(act_num)
                previous_anchors.append([uncompacted_len, chap])
            previous_last_act = max(
                int(existing_cp.previous_last_injected_act),
                current_last_act,
            )
        else:
            previous_last_act = current_last_act
            previous_anchors = current_anchors

        recent_start_act, recent_context = self._recent_context(
            full_context,
            self.state.current_act,
            DEFAULT_RECENT_ACT_SPAN,
        )
        cold_cutoff_act = max(
            0, int(self.state.current_act) - DEFAULT_RECENT_ACT_SPAN + 1
        )
        existing_digests = self.state.actor_chapter_digests(actor)
        existing_frozen_acts, pending_l2_acts = self._collect_l2_compaction_plan(
            full_context,
            existing_digests,
            existing_cp,
            cold_cutoff_act,
        )

        # 若存在尚未冻结的旧章，单次满缓存调用增量生成分章 L2 + 跨章状态；否则退回单条 L3
        compression_prompt = incremental_compression_prompt_for(
            actor, pending_l2_acts
        )

        before_chars = sum(
            len(str(m.get("content") or "")) for m in full_context
        )
        request_messages = copy.deepcopy(full_context)
        request_messages.append(
            {"role": "user", "content": compression_prompt}
        )
        util_client, util_cfg = resolve_tier_client(
            self.client, self.config, tier="utility"
        )
        kwargs = self._context_compression_request_kwargs(
            agent,
            request_messages,
            utility_config=util_cfg,
            preserve_prefix_tools=True,
            pending_l2_count=len(pending_l2_acts),
        )
        call_id = record_request(
            actor, "context_compress", kwargs, provider_tier="utility"
        )
        try:
            response = create_chat_completion(
                util_client, kwargs, config=util_cfg
            )
            try:
                raw_summary = extract_summary_from_choice(response.choices[0])
            except ValueError:
                if not kwargs.get("tools"):
                    raise
                # 兜底：极少数情况下模型在带 tools 时返回 tool_calls 且正文为空，自动剥离 tools 重试一次
                fallback_kw = self._context_compression_request_kwargs(
                    agent,
                    request_messages,
                    utility_config=util_cfg,
                    preserve_prefix_tools=False,
                    pending_l2_count=len(pending_l2_acts),
                )
                response = create_chat_completion(
                    util_client, fallback_kw, config=util_cfg
                )
                raw_summary = extract_summary_from_choice(response.choices[0])
        except Exception as exc:
            record_response_done(
                actor,
                "context_compress",
                call_id,
                "",
                error=exc,
            )
            raise

        l2_mode = "l3_only"
        frozen_acts: List[int] = list(existing_frozen_acts)
        added_frozen_acts: List[int] = list(prev_added_frozen)
        summary = raw_summary

        if pending_l2_acts:
            parsed_chapters, global_state, parsed_ok = (
                parse_incremental_compaction_output(
                    raw_summary, pending_l2_acts
                )
            )
            if parsed_ok:
                for act_num in pending_l2_acts:
                    self.state.set_chapter_digest(
                        actor, act_num, parsed_chapters[act_num]
                    )
                frozen_acts = sorted(
                    set(existing_frozen_acts) | set(pending_l2_acts)
                )
                added_frozen_acts = sorted(
                    set(prev_added_frozen) | set(pending_l2_acts)
                )
                summary = (
                    global_state
                    if global_state.strip()
                    else f"- 游戏进度: 当前第 {self.state.current_act} 章，已完成第 {frozen_acts[0]}~{frozen_acts[-1]} 章单章冻结摘要归档。"
                )
                l2_mode = "incremental_l2"
            else:
                # 解析不完整或格式偏离时，不写入半成品 L2，无缝回退单条 L3 摘要
                frozen_acts = []
                summary = raw_summary
                l2_mode = "fallback_l3"

        checkpoint = build_checkpoint(
            actor=actor,
            summary=summary,
            summarized_raw_message_count=raw_count,
            last_injected_act=self.state.current_act,
            recent_start_act=recent_start_act,
            recent_context=recent_context,
            previous_full_context=[],
            previous_raw_message_count=raw_count,
            previous_last_injected_act=previous_last_act,
            previous_chapter_anchors=previous_anchors,
            frozen_acts=frozen_acts,
            added_frozen_acts=added_frozen_acts,
        )
        agent._context_compaction = checkpoint
        agent._last_injected_act = int(self.state.current_act)
        agent._chapter_anchors = []

        sys_chars = len(str((full_context[0] or {}).get("content") or "")) if full_context else 0
        current_digests = self.state.actor_chapter_digests(actor)
        l2_chars = sum(
            len(str(current_digests.get(act) or "")) for act in frozen_acts
        )
        after_chars = (
            sys_chars
            + l2_chars
            + len(summary)
            + sum(len(str(m.get("content") or "")) for m in recent_context)
        )
        ratio = self.token_calibration.ratio_for(actor)
        saved_tokens = max(0, int(round((before_chars - after_chars) * 0.6 * ratio)))
        record_response_done(
            actor,
            "context_compress",
            call_id,
            raw_summary,
            finish_reason=getattr(response.choices[0], "finish_reason", None),
            reasoning_content=getattr(
                getattr(response.choices[0], "message", None),
                "reasoning_content",
                None,
            )
            or "",
            usage=getattr(response, "usage", None),
            compaction_saved_tokens=saved_tokens,
        )
        return {
            "actor": actor,
            "summary_chars": len(summary) + l2_chars,
            "summarized_raw_message_count": raw_count,
            "recent_start_act": recent_start_act,
            "saved_tokens": saved_tokens,
            "frozen_acts": list(frozen_acts),
            "l2_mode": l2_mode,
        }

    @staticmethod
    def _shares_prefix_cache(
        agent_cfg: Optional[Mapping[str, Any]],
        util_cfg: Optional[Mapping[str, Any]],
    ) -> bool:
        """判断是否与原对话 Agent 共享同一模型与端点（共享 KV Prefix Cache）。"""
        a = agent_cfg or {}
        u = util_cfg or {}
        a_model = str(a.get("model") or "").strip().lower()
        u_model = str(u.get("model") or "").strip().lower()
        if not a_model or a_model != u_model:
            return False
        a_url = str(a.get("base_url") or "").strip().rstrip("/").lower()
        u_url = str(u.get("base_url") or "").strip().rstrip("/").lower()
        return a_url == u_url

    def _context_compression_request_kwargs(
        self,
        agent: Any,
        messages: List[Dict[str, Any]],
        *,
        utility_config: Optional[Mapping[str, Any]] = None,
        preserve_prefix_tools: bool = False,
        pending_l2_count: int = 0,
    ) -> Dict[str, Any]:
        agent_cfg = getattr(agent, "config", None) or self.config or {}
        config = utility_config or agent_cfg
        shares_cache = bool(
            preserve_prefix_tools
            and self._shares_prefix_cache(agent_cfg, config)
        )
        if shares_cache:
            # 共享同模型/端点 KV Prefix Cache 时，thinking 模式与 effort 必须与原 Agent 保持完全一致；
            # 否则 DeepSeek / Thinking 切换模型的 prompt 模板与缓存桶会分裂，导致整段历史 0 命中。
            eff_thinking = (
                "enabled"
                if str(agent_cfg.get("thinking") or "").strip().lower() == "enabled"
                else "disabled"
            )
            eff_reasoning_effort = str(agent_cfg.get("reasoning_effort") or "")
        else:
            eff_thinking = "disabled"
            eff_reasoning_effort = "low"

        cfg_max = int(config.get("max_tokens", 2048) or 2048)
        raw_kw: Dict[str, Any] = {
            "model": config.get("model") or self.config.get("model"),
            "messages": messages,
            "temperature": 0.0,
            "max_tokens": cfg_max,
            "top_p": 1.0,
            "stream": False,
        }
        if (
            shares_cache
            and hasattr(agent, "_active_tools")
            and callable(agent._active_tools)
        ):
            active_tools = agent._active_tools()
            if active_tools:
                # 携带与正常对话字节一致的 tools（且不设 tool_choice="none"，避免上游剥离 tools 破坏前缀缓存）
                raw_kw["tools"] = active_tools
        adapted = adapt_chat_kwargs(
            raw_kw,
            config=config,
            thinking=eff_thinking,
            reasoning_effort=eff_reasoning_effort,
        )
        eb = adapted.get("extra_body")
        eb_thinking = eb.get("thinking") if isinstance(eb, Mapping) else None
        thinking_active = (
            isinstance(eb_thinking, Mapping)
            and str(eb_thinking.get("type") or "").strip().lower() == "enabled"
        ) or bool(adapted.get("reasoning_effort"))
        if pending_l2_count > 0:
            # 批量增量 L2（每章 350-450 字 + 跨章状态）：按章数动态放宽输出上限，最高 65536；
            # 若沿用 thinking=enabled 命中缓存，额外预留思考链额度避免正文被截断。
            thinking_headroom = 4096 if thinking_active else 0
            needed = 1200 + 900 * int(pending_l2_count) + thinking_headroom
            adapted["max_tokens"] = max(
                256,
                min(COMPRESSION_MAX_TOKENS_CAP, max(cfg_max, needed)),
            )
        else:
            non_batch_cap = 8192 if thinking_active else 2048
            adapted["max_tokens"] = max(256, min(cfg_max, non_batch_cap))
        return adapted

    @staticmethod
    def _recent_context(
        messages: List[Dict[str, Any]],
        current_act: int,
        window_chapters: int,
    ) -> Tuple[int, List[Dict[str, Any]]]:
        span = max(1, int(window_chapters))
        target_act = max(0, int(current_act) - span + 1)
        min_start = 1
        while min_start < len(messages):
            candidate = messages[min_start]
            content = str(candidate.get("content") or "")
            if str(candidate.get("role") or "") == "user" and (
                content.startswith(SUMMARY_MESSAGE_PREFIX)
                or content.startswith(CHAPTER_DIGEST_PREFIX)
            ):
                min_start += 1
                continue
            break

        non_system = messages[min_start:]
        if not non_system:
            return target_act, []

        chapter_positions: List[Tuple[int, int]] = []
        for index, message in enumerate(messages):
            if index < min_start:
                continue
            content = str(message.get("content") or "")
            match = _CHAPTER_INJECTION_RE.match(content)
            if match:
                chapter_positions.append((index, int(match.group(1))))

        if chapter_positions:
            selected = next(
                (
                    (index, act)
                    for index, act in chapter_positions
                    if act >= target_act
                ),
                None,
            )
            if selected is not None:
                start_index, start_act = selected
                # 若能实际丢弃更早章节，直接按章节边界保留最近 span 章
                if start_index > min_start:
                    return start_act, copy.deepcopy(messages[start_index:])

            # 前 span 章（或所有章节都已在窗口内）：避免把全部旧内容原样复制造成越压越大
            # 仅保留当前最新章节注入 + 至多最近 4 条（且严格少于原有对话数）的对话尾窗
            latest_chap_idx, latest_act = chapter_positions[-1]
            dialogue_indices = [
                idx
                for idx in range(min_start, len(messages))
                if not _CHAPTER_INJECTION_RE.match(
                    str(messages[idx].get("content") or "")
                )
            ]
            keep_dialogue = (
                min(4, len(dialogue_indices) // 2)
                if len(dialogue_indices) >= 2
                else 0
            )
            kept_dialogue_set = (
                set(dialogue_indices[-keep_dialogue:])
                if keep_dialogue > 0
                else set()
            )
            kept: List[Dict[str, Any]] = []
            for idx in range(min_start, len(messages)):
                if idx == latest_chap_idx or idx in kept_dialogue_set:
                    kept.append(copy.deepcopy(messages[idx]))
            return max(target_act, latest_act), kept

        # 无章节注入消息时，按半数/至多 4 条保留尾窗，确保压缩一定缩减上下文
        keep_count = min(4, len(non_system) // 2) if len(non_system) >= 2 else 0
        if keep_count <= 0:
            return target_act, []
        return target_act, copy.deepcopy(non_system[-keep_count:])

    def plan_auto_speakers(
        self,
        *,
        latest_message: str = "",
        max_speakers: int = DEFAULT_AUTO_MAX_SPEAKERS,
    ) -> TurnPlan:
        """Select 1..max_speakers AI players using rule-first + single clue-free selector."""
        return select_auto_speakers(
            ai_player_ids=list(self.state.ai_player_ids),
            player_names=dict(self.state.player_names),
            discuss_messages=self.state.discuss_messages_snapshot(),
            ai_personas=self.state.ai_personas_snapshot(),
            latest_message=latest_message,
            max_speakers=max_speakers,
            client=self.client,
            config=self.config,
        )

    def _on_host_call_ai_players(
        self,
        player_ids: List[int],
        prompt: str = "",
    ) -> Dict[str, Any]:
        """Host tool callback: summon specified AI players to speak publicly immediately."""
        ai_set = set(self.state.ai_player_ids)
        all_pids = set(self.script.player_ids) if self.script is not None else set()
        responses: List[Dict[str, Any]] = []
        skipped: List[Dict[str, Any]] = []

        emit_ai = self._active_ai_event_sink
        emit_status = self._active_status_sink
        cancel_event = self._active_cancel_event

        target_ids = list(player_ids[:5])
        consecutive_transport_errors = 0
        circuit_broken = False

        for idx, pid in enumerate(target_ids):
            if cancel_event is not None and cancel_event.is_set():
                break
            name = (
                self.state.player_names.get(pid)
                or (self.script.player_name_hint(pid) if self.script else f"玩家{pid}")
            )
            if pid not in ai_set:
                reason = (
                    f"玩家{pid}({name})是真人玩家，请直接向其提问并等待真人回复，不可代答"
                    if pid in all_pids
                    else f"玩家编号 {pid} 不存在"
                )
                skipped.append({"player_id": pid, "name": name, "reason": reason})
                continue
            agent = self.ai_player_agents.get(pid)
            if agent is None:
                skipped.append({"player_id": pid, "name": name, "reason": "该 AI 玩家尚未初始化"})
                continue

            if emit_ai is not None:
                emit_ai({"type": "begin", "player_id": pid, "name": name})

            def _on_ai_token(token: str, _pid: int = pid) -> None:
                if emit_ai is not None:
                    emit_ai({"type": "token", "player_id": _pid, "text": token})

            try:
                reply = str(
                    self.run_ai_turn(
                        pid=pid,
                        name=name,
                        on_token=_on_ai_token,
                        cancel_event=cancel_event,
                        on_status=emit_status,
                        host_prompt=prompt,
                    )
                    or ""
                ).strip()
            except Exception as exc:  # noqa: BLE001
                err_code, _ = classify_error(exc)
                record_provider_error(exc, self.config)
                if err_code in ("authentication_error", "insufficient_quota"):
                    raise
                msg = public_error_message(exc)
                notice = f"{name} 发言失败：{msg}"
                self.append_system_notice(notice)
                if emit_ai is not None:
                    latest_sys = self._latest_discuss_dict("system", notice)
                    emit_ai({"type": "message", **latest_sys})
                responses.append(
                    {"player_id": pid, "name": name, "status": "error", "error": msg}
                )
                if err_code in ("timeout", "connection_error"):
                    consecutive_transport_errors += 1
                    remaining = len(target_ids) - idx - 1
                    if consecutive_transport_errors >= 2 and remaining > 0:
                        circuit_broken = True
                        breaker_notice = (
                            f"上游模型连续超时/连接异常，已自动中止本轮剩余 {remaining} 位被点名 AI 发言以避免长时间阻塞。"
                        )
                        self.append_system_notice(breaker_notice)
                        if emit_ai is not None:
                            latest_brk = self._latest_discuss_dict("system", breaker_notice)
                            emit_ai({"type": "message", **latest_brk})
                        break
                else:
                    consecutive_transport_errors = 0
                continue

            consecutive_transport_errors = 0

            if cancel_event is not None and cancel_event.is_set():
                break

            if not reply:
                yield_reason = getattr(agent, "last_yield_reason", None)
                if yield_reason:
                    notice = f"「{name}」暂不补充发言（{yield_reason}）。"
                    self.append_system_notice(notice)
                    if emit_ai is not None:
                        latest_sys = self._latest_discuss_dict("system", notice)
                        emit_ai({"type": "message", **latest_sys})
                    responses.append(
                        {
                            "player_id": pid,
                            "name": name,
                            "status": "yielded",
                            "reason": str(yield_reason),
                        }
                    )
                else:
                    responses.append(
                        {"player_id": pid, "name": name, "status": "empty", "content": ""}
                    )
                continue

            role = f"player{pid}"
            self.append_discuss(role, reply)
            if emit_ai is not None:
                latest_msg = self._latest_discuss_dict(role, reply)
                emit_ai({"type": "message", **latest_msg})
            responses.append(
                {
                    "player_id": pid,
                    "name": name,
                    "status": "spoken",
                    "content": reply,
                }
            )

        if not responses and skipped:
            return {
                "ok": False,
                "error": "; ".join(item["reason"] for item in skipped),
                "skipped": skipped,
            }
        return {
            "ok": True,
            "responses": responses,
            "skipped": skipped,
            **({"circuit_broken": True} if circuit_broken else {}),
        }

    def _latest_discuss_dict(self, role: str, content: str) -> Dict[str, Any]:
        msgs = self.state.discuss_messages_snapshot()
        for msg in reversed(msgs):
            if msg.role == role and msg.content == content:
                return {
                    "message_id": str(getattr(msg, "message_id", "") or ""),
                    "role": msg.role,
                    "content": msg.content,
                    "timestamp": float(getattr(msg, "timestamp", 0.0) or 0.0),
                    "act": int(getattr(msg, "act", self.state.current_act)),
                    "kind": str(getattr(msg, "kind", "speech") or "speech"),
                    "visibility": str(getattr(msg, "visibility", "public") or "public"),
                    "target_player_id": getattr(msg, "target_player_id", None),
                }
        return {
            "message_id": "",
            "role": role,
            "content": content,
            "timestamp": 0.0,
            "act": int(self.state.current_act),
            "kind": "system" if role == "system" else "speech",
            "visibility": "public",
            "target_player_id": None,
        }

    def _latest_speech_matches(self, text: str) -> bool:
        cleaned = str(text or "").strip()
        if not cleaned:
            return False
        for msg in reversed(self.state.discuss_messages_snapshot()):
            kind = str(getattr(msg, "kind", "speech") or "speech")
            if kind != "speech" or msg.role == "system":
                continue
            return str(msg.content or "").strip() == cleaned
        return False

    def run_host_turn(
        self,
        user_message: str,
        is_opening: bool,
        on_token: Callable[[str], None],
        cancel_event: Optional[threading.Event] = None,
        *,
        request_hint: bool = False,
        on_status: Optional[Callable[[Dict[str, Any]], None]] = None,
        on_ai_event: Optional[Callable[[Dict[str, Any]], None]] = None,
    ) -> Dict[str, Any]:
        """Run one host generation turn without mutating conversation state."""
        if self.host_agent is None:
            raise RuntimeError("主持人 Agent 尚未初始化")
        start_act = int(self.state.current_act)
        prev_hint_level = int(getattr(self.state, "hint_level", 0) or 0)
        bumped_hint = False
        extra_user_messages: List[Dict[str, Any]] = []
        if is_opening:
            opening_text = self._opening_trigger(user_message)
            guardrail = format_host_turn_guardrail(
                prev_hint_level,
                self.state.current_act,
                is_opening=True,
            )
            extra_user_messages.append(
                {"role": "user", "content": f"{opening_text}\n\n{guardrail}"}
            )
        elif request_hint:
            level = self.state.bump_hint_level(MAX_HINT_LEVEL)
            bumped_hint = True
            already_in_history = self._latest_speech_matches(user_message)
            extra_user_messages.append(
                {
                    "role": "user",
                    "content": format_hint_trigger(
                        level,
                        self.state.current_act,
                        user_message=user_message,
                        include_user_message=not already_in_history,
                    ),
                }
            )
        else:
            extra_user_messages.append(
                {
                    "role": "user",
                    "content": format_host_turn_guardrail(
                        prev_hint_level,
                        self.state.current_act,
                        is_opening=False,
                    ),
                }
            )

        def _rollback_hint_if_needed() -> None:
            if not bumped_hint:
                return
            with self.state.lock:
                if int(self.state.current_act) == start_act:
                    self.state.hint_level = prev_hint_level

        try:
            self._maybe_auto_compress(
                "host",
                extra_user_messages=extra_user_messages,
                on_status=on_status,
            )
            use_events = self._uses_eventized_chapters()
            history = self.build_history("host", include_chapter_events=use_events)
            stream_kwargs: Dict[str, Any] = {
                "history": history,
                "current_act": self.state.current_act,
                "on_token": on_token,
                "extra_user_messages": extra_user_messages,
                "discuss_snapshot": self.state.discuss_messages_snapshot(),
            }
            try:
                params = inspect.signature(self.host_agent.stream_chat).parameters
                if cancel_event is not None and "cancel_event" in params:
                    stream_kwargs["cancel_event"] = cancel_event
                if "chapter_events_in_history" in params:
                    stream_kwargs["chapter_events_in_history"] = use_events
            except (TypeError, ValueError):
                pass
            self._active_ai_event_sink = on_ai_event
            self._active_status_sink = on_status
            self._active_cancel_event = cancel_event
            try:
                result = self.host_agent.stream_chat(**stream_kwargs)
            finally:
                self._active_ai_event_sink = None
                self._active_status_sink = None
                self._active_cancel_event = None
        except Exception:
            _rollback_hint_if_needed()
            raise

        cancelled = cancel_event is not None and cancel_event.is_set()
        reply_text = str((result or {}).get("reply") or "").strip()
        if cancelled or not reply_text:
            _rollback_hint_if_needed()
        return result

    def _opening_trigger(self, user_message: str = "") -> str:
        """开场回合的触发语（必须是**非空**的 user 消息）。

        前端可能传来空字符串；若原样发送，不少 OpenAI 兼容网关会直接以
        ``user message must have content`` 400 拒绝。
        """
        text = (user_message or "").strip()
        if text:
            return text
        act = max(int(self.state.current_act), 0)
        return (
            f"(系统)剧本杀正式开始,根据第{act}章剧本要求扮演好主持人角色。"
        )

    def run_ai_turn(
        self,
        pid: int,
        name: str,
        on_token: Callable[[str], None],
        cancel_event: Optional[threading.Event] = None,
        *,
        on_status: Optional[Callable[[Dict[str, Any]], None]] = None,
        host_prompt: str = "",
    ) -> str:
        """Run one AI-player generation turn and return its reply."""
        agent = self.ai_player_agents.get(pid)
        if agent is None:
            raise ValueError(f"AI 玩家 {pid} 尚未初始化")
        extra_user_messages: List[Dict[str, Any]] = []
        notebook = (
            self.state.get_ai_notebook(pid).strip()
            if hasattr(self.state, "get_ai_notebook")
            else ""
        )
        if notebook:
            extra_user_messages.append(
                {
                    "role": "user",
                    "content": (
                        "[你的私密推理备忘录（仅你自己可见，可随时用 my_notebook 更新）]\n"
                        f"{notebook}"
                    ),
                }
            )
        cleaned_prompt = str(host_prompt or "").strip()
        if cleaned_prompt:
            turn_trigger = (
                f"主持人点名请你（玩家{pid}「{name}」）立即公开发言回应：{cleaned_prompt}\n"
                "请结合你已解锁的剧本、记忆和当前对话，以第一人称自然完整地回应。"
            )
        else:
            turn_trigger = (
                f"现在轮到你(玩家{pid}「{name}」)发言。请根据当前剧情与"
                "所有玩家(包括主持人和真人玩家)的发言,自然地说一段话。"
            )
        extra_user_messages.append({"role": "user", "content": turn_trigger})
        self._maybe_auto_compress(
            f"player{pid}",
            extra_user_messages=extra_user_messages,
            on_status=on_status,
        )
        use_events = self._uses_eventized_chapters()
        history = self.build_history(
            f"player{pid}", include_chapter_events=use_events
        )
        stream_kwargs: Dict[str, Any] = {
            "history": history,
            "current_act": self.state.current_act,
            "on_token": on_token,
            "extra_user_messages": extra_user_messages,
        }
        try:
            params = inspect.signature(agent.stream_chat).parameters
            if cancel_event is not None and "cancel_event" in params:
                stream_kwargs["cancel_event"] = cancel_event
            if "chapter_events_in_history" in params:
                stream_kwargs["chapter_events_in_history"] = use_events
        except (TypeError, ValueError):
            pass
        return agent.stream_chat(**stream_kwargs)

    # ==================== Persistence use cases ====================

    def list_saves(self):
        return self.persistence.list_saves()

    def load_snapshot(self, save_id: str) -> Dict[str, Any]:
        return self.persistence.load_snapshot(save_id)

    def delete_save(self, save_id: str) -> Dict[str, Any]:
        return self.persistence.delete(save_id)

    def save_snapshot(
        self,
        script_root: Optional[str] = None,
        name: Optional[str] = None,
    ):
        return self.persistence.save_snapshot(
            script_root=script_root or self.script_root,
            host_agent=self.host_agent,
            ai_player_agents=self.ai_player_agents,
            context_compaction=self.context_compaction_snapshot(),
            name=name,
        )

    def build_snapshot(self, name: Optional[str] = None) -> Dict[str, Any]:
        """当前状态的快照字典（不写入存档文件）。

        会话注册表用它把整局镜像到会话清单，实现「关掉服务也不丢对局」。
        """
        return self.persistence.build_snapshot(
            script_root=self.script_root,
            host_agent=self.host_agent,
            ai_player_agents=self.ai_player_agents,
            context_compaction=self.context_compaction_snapshot(),
            name=name,
        )

    def restore_game(
        self,
        snapshot: Dict[str, Any],
        script: ScriptBundle,
        client: Any,
        config: Dict[str, Any],
    ) -> None:
        """Restore state and rebuild agents, including chapter anchors."""
        restored = self.persistence.restore_state(snapshot)
        self.set_script(script, script_root=restored.script_root)
        self.configure_runtime(client, config)

        if client is None:
            self.host_agent = None
            self.ai_player_agents = {}
            self.restore_context_compaction_state(restored.context_compaction)
            return

        self._create_agents()
        if self.host_agent is not None:
            self.host_agent._last_injected_act = restored.host_last_injected_act
            self.host_agent._chapter_anchors = list(restored.host_chapter_anchors)

        player_acts = restored.player_last_injected_act
        player_anchors = restored.player_chapter_anchors
        for pid, agent in self.ai_player_agents.items():
            agent._last_injected_act = int(player_acts.get(pid, -1))
            agent._chapter_anchors = list(player_anchors.get(pid, []))
        self.restore_context_compaction_state(restored.context_compaction)


def _injection_state(
    agent: Any,
) -> Optional[
    Tuple[int, List[Tuple[int, Dict[str, Any]]], Optional[Any]]
]:
    """读取 Agent 上「章节已注入到哪」的两个私有标记。"""
    if agent is None:
        return None
    return (
        int(getattr(agent, "_last_injected_act", -1)),
        copy.deepcopy(list(getattr(agent, "_chapter_anchors", []) or [])),
        copy.deepcopy(getattr(agent, "_context_compaction", None)),
    )


def _restore_injection_state(
    agent: Any,
    snapshot: Optional[
        Tuple[int, List[Tuple[int, Dict[str, Any]]], Optional[Any]]
    ],
) -> None:
    """重建 Agent 后把章节注入锚点还回去（不改状态机）。"""
    if agent is None or snapshot is None:
        return
    last_act, anchors, context_compaction = snapshot
    agent._last_injected_act = last_act
    agent._chapter_anchors = copy.deepcopy(list(anchors))
    agent._context_compaction = context_compaction
