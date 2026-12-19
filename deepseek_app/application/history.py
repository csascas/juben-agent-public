"""Build actor-relative chat history, eventized chapter projections, and Scheme A turn coalescing."""

from typing import Any, Dict, List, Mapping, Optional


_NON_COALESCE_PREFIXES = (
    "[系统提示]",
    "[历史压缩摘要]",
    "[章节冻结摘要]",
    "[工具记录]",
    "[图片线索查看]",
    "现在轮到你(",
    "(系统)",
)


def _role_to_display_name(
    role: str,
    script: Any,
    human_player_id: Optional[int],
) -> str:
    """Translate a state role into the display name used in other actors' history."""
    if role == "host":
        return "主持人"
    if role == "system":
        return "[系统]"
    if role == "user":
        if script is not None and human_player_id is not None:
            return script.player_name_hint(human_player_id)
        return "真人玩家"
    if role.startswith("player"):
        tail = role[6:]
        if tail.isdigit():
            pid = int(tail)
            name = script.player_name_hint(pid) if script is not None else f"玩家{pid}"
            return f"玩家{pid}({name})"
        return role
    return role


def _actor_to_role(actor: str) -> Optional[str]:
    if actor == "host":
        return "host"
    if actor.startswith("player"):
        tail = actor[6:]
        if tail.isdigit():
            return f"player{int(tail)}"
    return None


def _actor_player_id(actor: str) -> Optional[int]:
    if actor.startswith("player"):
        tail = actor[6:]
        if tail.isdigit():
            return int(tail)
    return None


def is_message_visible_to_actor(message: Any, actor: str) -> bool:
    """Return whether a timeline event is visible to ``actor``."""
    visibility = str(getattr(message, "visibility", "public") or "public")
    if visibility == "public":
        return True
    if visibility == "host_only":
        return actor == "host"
    if visibility.startswith("private:"):
        target = visibility[len("private:"):]
        return actor == "host" or actor == target
    return False


def format_actor_chapter_message(
    actor: str,
    act: int,
    script: Any,
) -> Optional[Dict[str, str]]:
    """Build the chapter injection message for ``actor`` at ``act`` (including image inventory)."""
    if script is None:
        return None
    image_names: List[str] = []
    if actor == "host":
        content = script.host_text(act)
        # 主持人可查看所有角色在该章的附带图片清单
        if hasattr(script, "player_ids") and hasattr(script, "player_image_entries"):
            for pid in script.player_ids:
                entries = script.player_image_entries(pid, act)
                for img_name, _path in entries:
                    image_names.append(f"玩家{pid}:{img_name}")
    else:
        pid = _actor_player_id(actor)
        if pid is None:
            return None
        content = script.player_text(pid, act)
        if hasattr(script, "player_image_entries"):
            image_names = [
                img_name
                for img_name, _path in script.player_image_entries(pid, act)
            ]

    if not content or not content.strip():
        return None

    body = (
        f"[系统提示] 剧本已推进到第 {act} 章。新解锁章节内容如下,请据此继续扮演:\n\n"
        f"{content.strip()}"
    )
    if image_names:
        listed = "、".join(image_names[:12])
        extra = f" 等共 {len(image_names)} 张" if len(image_names) > 12 else ""
        body += (
            f"\n\n[本章附带图片线索：{listed}{extra}。"
            f"如需查看画面细节，可调用 inspect_image(act={act}, image_name=...) 工具]"
        )
    return {"role": "user", "content": body}


def build_actor_history(
    state: Any,
    actor: str,
    script: Any,
    human_player_id: Optional[int] = None,
    start_index: int = 0,
    *,
    include_chapter_events: bool = False,
    chapter_digests: Optional[Mapping[int, str]] = None,
    digest_before_act: int = -1,
) -> List[Dict[str, str]]:
    """Return messages as seen by ``actor`` from the canonical event timeline.

    - The actor's own public speeches become ``assistant`` messages.
    - Other actors' speeches become prefixed ``user`` messages.
    - ``kind == "system"`` messages are omitted from LLM context.
    - ``kind == "tool_audit"`` messages are projected only for ``actor == "host"``.
    - ``kind == "chapter_unlock"`` events are expanded in-place when
      ``include_chapter_events=True``; acts strictly earlier than ``digest_before_act``
      automatically collapse into their immutable L2 frozen chapter digest if available.
    """
    my_role = _actor_to_role(actor)
    if my_role is None:
        return []

    lock = getattr(state, "lock", None)
    if lock is None:
        snapshot = state.discuss_messages_snapshot()
    else:
        with lock:
            snapshot = state.discuss_messages_snapshot()

    effective_human_pid = (
        human_player_id
        if human_player_id is not None
        else getattr(state, "human_player_id", None)
    )
    digests = dict(chapter_digests or {})
    emitted_digest_acts = set()
    messages: List[Dict[str, str]] = []

    for message in snapshot[max(0, int(start_index)):]:
        if not is_message_visible_to_actor(message, actor):
            continue

        kind = str(
            getattr(message, "kind", "")
            or ("system" if message.role == "system" else "speech")
        )
        msg_act = int(getattr(message, "act", -1))

        if kind == "system":
            continue

        if kind == "tool_audit":
            if actor == "host":
                messages.append(
                    {"role": "user", "content": f"[工具记录] {message.content}"}
                )
            continue

        if kind == "chapter_unlock":
            if not include_chapter_events:
                continue
            if msg_act < digest_before_act and msg_act in digests:
                if msg_act not in emitted_digest_acts:
                    emitted_digest_acts.add(msg_act)
                    messages.append(
                        {
                            "role": "user",
                            "content": (
                                f"[章节冻结摘要] 第 {msg_act} 章\n"
                                f"{digests[msg_act].strip()}"
                            ),
                        }
                    )
                continue
            chap_msg = format_actor_chapter_message(actor, msg_act, script)
            if chap_msg is not None:
                messages.append(chap_msg)
            continue

        # Legacy safety: plain role=="system" with default kind=="speech"
        if message.role == "system":
            continue

        # When an earlier chapter has been collapsed to its L2 frozen digest, skip its raw speeches
        if (
            include_chapter_events
            and msg_act >= 0
            and msg_act < digest_before_act
            and msg_act in digests
        ):
            if msg_act not in emitted_digest_acts:
                emitted_digest_acts.add(msg_act)
                messages.append(
                    {
                        "role": "user",
                        "content": (
                            f"[章节冻结摘要] 第 {msg_act} 章\n"
                            f"{digests[msg_act].strip()}"
                        ),
                    }
                )
            continue

        visibility = str(getattr(message, "visibility", "public") or "public")
        if visibility.startswith("private:"):
            target = visibility[len("private:"):]
            if actor == "host" and message.role == "host":
                messages.append(
                    {
                        "role": "assistant",
                        "content": f"[私密传音 -> {target}] {message.content}",
                    }
                )
            elif actor == target:
                messages.append(
                    {
                        "role": "user",
                        "content": f"[主持人私密传音给你]: {message.content}",
                    }
                )
            continue

        if message.role == my_role:
            messages.append({"role": "assistant", "content": message.content})
            continue
        tag = _role_to_display_name(message.role, script, effective_human_pid)
        messages.append({"role": "user", "content": f"{tag}: {message.content}"})
    return messages


def _is_coalescable_user_message(msg: Mapping[str, Any]) -> bool:
    if msg.get("role") != "user":
        return False
    content = msg.get("content")
    if not isinstance(content, str):
        return False
    stripped = content.lstrip()
    return not stripped.startswith(_NON_COALESCE_PREFIXES)


def coalesce_user_messages(messages: List[Dict[str, Any]]) -> List[Dict[str, Any]]:
    """Scheme A turn coalescing: merge consecutive ordinary user speeches into one block.

    Preserves strict boundaries at ``system``, ``assistant``, ``tool``, chapter injections,
    summaries, frozen digests, tool audits, trigger prompts, and multimodal content lists so
    frozen prefix segments remain byte-stable for KV Prefix Caching.
    """
    if len(messages) <= 1:
        return list(messages)

    result: List[Dict[str, Any]] = []
    buffer: List[str] = []

    def flush() -> None:
        if not buffer:
            return
        result.append({"role": "user", "content": "\n".join(buffer)})
        buffer.clear()

    for msg in messages:
        if _is_coalescable_user_message(msg):
            buffer.append(str(msg["content"]))
        else:
            flush()
            result.append(msg)
    flush()
    return result
