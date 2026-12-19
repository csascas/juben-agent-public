"""Dynamic Turn Director for AI players in discussion mode.

Two-stage scheduling tailored to single-model deployments (no light model needed, no 6x prefill bidding):
1. Deterministic rule layer (0 LLM calls): detects explicit ``@name`` / character name / ``玩家N``
   mentions or direct questioning in the latest public speech.
2. Single-call clue-free selector (1 tiny ~400-800 token stateless call): sends ONLY the candidate
   AI roster (id, name, persona tag, cooldown status) and the last ~8 public dialogue turns — NEVER
   any script text, private clues, or whispers — to the configured model with thinking disabled.
3. Deterministic cooldown fallback when offline or if the selector returns invalid JSON.
"""
from __future__ import annotations

import json
import re
from dataclasses import dataclass
from typing import Any, Dict, List, Mapping, Optional, Sequence, Tuple

from deepseek_app.api_log import record_request, record_response_done
from deepseek_app.llm import (
    adapt_chat_kwargs,
    create_chat_completion,
    resolve_tier_client,
)
from juben_killer.prompt_engine import get_player_persona


DEFAULT_AUTO_MAX_SPEAKERS = 2
RECENT_PUBLIC_DIALOGUE_LIMIT = 8
_MAX_TURN_CHARS = 240
_JSON_OBJECT_RE = re.compile(r"\{.*\}", re.DOTALL)


@dataclass(frozen=True)
class TurnPlan:
    speakers: List[int]
    source: str  # "rule_single" | "rule_mention" | "llm_selector" | "cooldown_fallback"
    reason: str = ""


def _recent_public_speeches(
    messages: Sequence[Any],
    player_names: Mapping[int, str],
    limit: int = RECENT_PUBLIC_DIALOGUE_LIMIT,
) -> List[Dict[str, Any]]:
    """Extract only public speeches (zero script clues, zero whispers, zero tool audits)."""
    speeches: List[Dict[str, Any]] = []
    for msg in messages:
        role = str(getattr(msg, "role", "") or "")
        kind = str(getattr(msg, "kind", "") or ("system" if role == "system" else "speech"))
        visibility = str(getattr(msg, "visibility", "public") or "public")
        if kind != "speech" or role == "system" or visibility != "public":
            continue
        content = str(getattr(msg, "content", "") or "").strip()
        if not content:
            continue
        pid: Optional[int] = None
        label = role
        if role == "host":
            label = "主持人"
        elif role.startswith("player") and role[6:].isdigit():
            pid = int(role[6:])
            name = str(player_names.get(pid) or f"玩家{pid}")
            label = f"玩家{pid}({name})"
        speeches.append(
            {
                "role": role,
                "pid": pid,
                "label": label,
                "content": content,
            }
        )
    if limit > 0:
        return speeches[-limit:]
    return speeches


def _match_mentioned_ais(
    text: str,
    ai_player_ids: Sequence[int],
    player_names: Mapping[int, str],
    max_speakers: int,
) -> List[int]:
    """Find AI players explicitly addressed via ``@name``, character name, or ``玩家N``."""
    raw = str(text or "").strip()
    if not raw:
        return []

    hits: List[tuple[int, int, int]] = []  # (priority, position, pid)
    for pid in ai_player_ids:
        name = str(player_names.get(pid) or "").strip()
        # Priority 0: explicit @name or @玩家N
        at_patterns = [f"@{name}"] if name else []
        at_patterns.extend([f"@玩家{pid}", f"@player{pid}"])
        best_at: Optional[int] = None
        for pat in at_patterns:
            pos = raw.find(pat)
            if pos >= 0 and (best_at is None or pos < best_at):
                best_at = pos
        if best_at is not None:
            hits.append((0, best_at, int(pid)))
            continue

        # Priority 1: direct character name (>= 2 chars) or 玩家N
        plain_patterns: List[str] = []
        if len(name) >= 2:
            plain_patterns.append(name)
        plain_patterns.append(f"玩家{pid}")
        best_plain: Optional[int] = None
        for pat in plain_patterns:
            pos = raw.find(pat)
            if pos >= 0 and (best_plain is None or pos < best_plain):
                best_plain = pos
        if best_plain is not None:
            hits.append((1, best_plain, int(pid)))

    hits.sort(key=lambda item: (item[0], item[1], item[2]))
    ordered: List[int] = []
    for _prio, _pos, pid in hits:
        if pid not in ordered:
            ordered.append(pid)
        if len(ordered) >= max_speakers:
            break
    return ordered


def _speech_stats(
    ai_player_ids: Sequence[int],
    discuss_messages: Sequence[Any],
) -> Tuple[Dict[int, int], Dict[int, int]]:
    """Return ``(total_speeches, last_global_idx)`` for each AI player across full history."""
    allowed = {int(pid) for pid in ai_player_ids}
    counts: Dict[int, int] = {pid: 0 for pid in allowed}
    last_idx: Dict[int, int] = {}
    for idx, msg in enumerate(discuss_messages or []):
        kind = str(getattr(msg, "kind", "speech") or "speech")
        if kind != "speech":
            continue
        vis = str(getattr(msg, "visibility", "public") or "public")
        if vis != "public":
            continue
        role = str(getattr(msg, "role", "") or "")
        if role.startswith("player") and role[6:].isdigit():
            pid = int(role[6:])
            if pid in allowed:
                counts[pid] = counts.get(pid, 0) + 1
                last_idx[pid] = idx
    return counts, last_idx


def _cooldown_order(
    ai_player_ids: Sequence[int],
    recent_speeches: Sequence[Mapping[str, Any]],
    *,
    total_counts: Optional[Mapping[int, int]] = None,
    last_global_idx: Optional[Mapping[int, int]] = None,
    rotation_seed: int = 0,
) -> List[int]:
    """Rank AI players so least-spoken / longest-silent players go first."""
    recent_set = {
        int(item["pid"])
        for item in recent_speeches[-2:]
        if isinstance(item.get("pid"), int)
    }
    last_seen_recent: Dict[int, int] = {}
    for idx, item in enumerate(recent_speeches):
        pid = item.get("pid")
        if isinstance(pid, int):
            last_seen_recent[pid] = idx
    pids = [int(pid) for pid in ai_player_ids]
    n = max(1, len(pids))
    offset = int(rotation_seed) % n
    tie_rank = {pid: (i - offset) % n for i, pid in enumerate(sorted(pids))}
    return sorted(
        pids,
        key=lambda pid: (
            1 if pid in recent_set else 0,
            int((total_counts or {}).get(pid, 0)),
            int((last_global_idx or {}).get(pid, -1)),
            last_seen_recent.get(pid, -1),
            tie_rank.get(pid, pid),
        ),
    )


def _parse_selector_json(
    raw_text: str,
    valid_pids: Sequence[int],
    max_speakers: int,
) -> Optional[tuple[List[int], str]]:
    text = str(raw_text or "").strip()
    if not text:
        return None
    match = _JSON_OBJECT_RE.search(text)
    if not match:
        return None
    try:
        data = json.loads(match.group(0))
    except (TypeError, ValueError, json.JSONDecodeError):
        return None
    if not isinstance(data, dict):
        return None
    raw_speakers = data.get("speakers")
    if not isinstance(raw_speakers, list):
        return None
    allowed = {int(pid) for pid in valid_pids}
    chosen: List[int] = []
    for item in raw_speakers:
        if isinstance(item, bool):
            continue
        try:
            pid = int(item)
        except (TypeError, ValueError):
            continue
        if pid in allowed and pid not in chosen:
            chosen.append(pid)
        if len(chosen) >= max_speakers:
            break
    if not chosen:
        return None
    reason = str(data.get("reason") or "").strip()
    return chosen, reason


def select_auto_speakers(
    *,
    ai_player_ids: Sequence[int],
    player_names: Mapping[int, str],
    discuss_messages: Sequence[Any],
    ai_personas: Optional[Mapping[int, str]] = None,
    latest_message: str = "",
    max_speakers: int = DEFAULT_AUTO_MAX_SPEAKERS,
    client: Any = None,
    config: Optional[Mapping[str, Any]] = None,
) -> TurnPlan:
    """Select 1..max_speakers AI players to speak next in ``auto`` mode."""
    candidates = [int(pid) for pid in ai_player_ids]
    cap = max(1, min(int(max_speakers or DEFAULT_AUTO_MAX_SPEAKERS), len(candidates) or 1))
    if not candidates:
        return TurnPlan(speakers=[], source="rule_single", reason="无可选 AI 玩家")
    if len(candidates) == 1:
        return TurnPlan(speakers=[candidates[0]], source="rule_single", reason="仅有一名 AI 玩家")

    recent = _recent_public_speeches(
        discuss_messages,
        player_names,
        limit=RECENT_PUBLIC_DIALOGUE_LIMIT,
    )

    # 1) Rule layer: check latest_message first, then the most recent public speech
    probe_text = str(latest_message or "").strip()
    if not probe_text and recent:
        probe_text = str(recent[-1].get("content") or "")
    mentioned = _match_mentioned_ais(probe_text, candidates, player_names, cap)
    _group_markers = ("大家", "各位", "其他人", "其他几位", "你们", "所有人")
    asks_group = (
        "@" not in probe_text
        and any(marker in probe_text for marker in _group_markers)
    )
    if mentioned and (len(mentioned) >= cap or not asks_group):
        return TurnPlan(
            speakers=mentioned,
            source="rule_mention",
            reason="最新发言明确点名或指向对应角色",
        )

    pinned = list(mentioned)
    remaining_candidates = [pid for pid in candidates if pid not in pinned]
    remaining_cap = max(1, cap - len(pinned))

    total_counts, last_global_idx = _speech_stats(candidates, discuss_messages)
    total_ai_turns = sum(total_counts.values())

    # 2) Single-call clue-free LLM selector (no script content, thinking disabled, safe token headroom)
    selector_client, selector_cfg = resolve_tier_client(client, config, tier="utility")
    model = str(selector_cfg.get("model") or "").strip()
    if selector_client is not None and model and remaining_candidates:
        cooldown_ranked = _cooldown_order(
            remaining_candidates,
            recent,
            total_counts=total_counts,
            last_global_idx=last_global_idx,
            rotation_seed=total_ai_turns,
        )
        recent_pids = {
            int(item["pid"])
            for item in recent[-2:]
            if isinstance(item.get("pid"), int)
        }
        roster_lines: List[str] = []
        for pid in cooldown_ranked:
            name = str(player_names.get(pid) or f"玩家{pid}")
            persona = get_player_persona((ai_personas or {}).get(pid))
            tag_text = f"，风格：{persona['label']}" if persona else ""
            spoken_n = total_counts.get(pid, 0)
            if pid in recent_pids:
                cool_text = f"（本局已发言{spoken_n}次，刚发过言，建议降低优先级）"
            elif spoken_n == 0:
                cool_text = "（本局尚未发言，优先照顾）"
            else:
                cool_text = f"（本局累计发言{spoken_n}次，近期未发言）"
            roster_lines.append(f"- player_id={pid}：{name}{tag_text}{cool_text}")

        dialogue_lines = [
            f"{item['label']}：{str(item['content'])[:_MAX_TURN_CHARS]}"
            for item in recent
        ] or ["（暂无公开讨论记录）"]

        selector_messages = [
            {
                "role": "system",
                "content": (
                    "你是剧本杀讨论区的发言调度器。仅根据候选 AI 玩家列表和最近公开对话，"
                    f"选出接下来最适合接话的 1 到 {remaining_cap} 位 AI 玩家（只返回候选列表中存在的 player_id）。\n"
                    "调度原则：\n"
                    "1. 优先让被质疑、被提问或与当前话题直接相关的角色回应；\n"
                    "2. 避免刚连续发言的角色刷屏；若无人被直接点名，务必优先照顾本局尚未发言或累计发言次数最少的角色（列表已按优先度排序）；\n"
                    "3. 只输出严格 JSON，不要输出多余解释："
                    '{"speakers": [整数player_id, ...], "reason": "不超过20字的简短原因"}'
                ),
            },
            {
                "role": "user",
                "content": (
                    "【候选 AI 玩家】\n"
                    + "\n".join(roster_lines)
                    + "\n\n【最近公开对话（无线索剧透）】\n"
                    + "\n".join(dialogue_lines)
                ),
            },
        ]
        kw: Dict[str, Any] = adapt_chat_kwargs(
            {
                "model": model,
                "messages": selector_messages,
                "temperature": 0.0,
                "max_tokens": 1024,
                "top_p": 1.0,
                "stream": False,
            },
            config=selector_cfg,
            thinking="disabled",
            reasoning_effort="",
        )
        cid = record_request("director", "turn_select", kw, provider_tier="utility")
        try:
            resp = create_chat_completion(
                selector_client,
                kw,
                config=selector_cfg,
            )
            choice = resp.choices[0]
            raw_reply = getattr(choice.message, "content", "") or ""
            raw_reasoning = getattr(choice.message, "reasoning_content", None) or ""
            record_response_done(
                "director",
                "turn_select",
                cid,
                raw_reply,
                finish_reason=getattr(choice, "finish_reason", None),
                reasoning_content=raw_reasoning,
                usage=getattr(resp, "usage", None),
            )
            parsed = _parse_selector_json(raw_reply, remaining_candidates, remaining_cap)
            if parsed is not None:
                speakers, reason = parsed
                merged = pinned + [pid for pid in speakers if pid not in pinned]
                return TurnPlan(
                    speakers=merged[:cap],
                    source="llm_selector",
                    reason=reason or "由对话流智能调度选中",
                )
        except Exception as exc:  # noqa: BLE001 - 调度器异常绝不阻塞讨论
            record_response_done("director", "turn_select", cid, "", error=exc)

    # 3) Deterministic cooldown fallback
    fallback = pinned + _cooldown_order(
        remaining_candidates,
        recent,
        total_counts=total_counts,
        last_global_idx=last_global_idx,
        rotation_seed=total_ai_turns,
    )[:remaining_cap]
    return TurnPlan(
        speakers=fallback[:cap],
        source="rule_mention" if pinned and not remaining_candidates else "cooldown_fallback",
        reason="按发言冷却轮转调度",
    )
