"""Player-facing AI assistant for automated Notes summarization and Relation Board drafting.

Design guarantees:
- Always uses the Host model tier (model, base_url, api_key, thinking, reasoning_effort).
- **Notes summarization** builds a strictly anti-spoiler player-POV context (only the calling
  player's unlocked chapters + public discussion + private whispers addressed to that player),
  supporting both full-progress summarization and chapter-scoped highlighting (with optional
  chapter discussion inclusion), on-demand ``inspect_image`` multimodal inspection (with
  automatic text-only fallback), token-budget protection, and KV-cache-friendly stable prefixes.
- **Relation Board drafting** reuses the Host agent's warm KV Prefix Cache (byte-identical
  prefix messages, tools, model, and thinking parameters) so the Host can accurately calibrate
  canonical names/aliases while enforcing ironclad anti-spoiler constraints (never revealing the
  culprit, unrevealed secrets, or future chapters), canvas-aware incremental diffing, on-demand
  ``inspect_image`` (bounded to ``<= current_act``), and read-only tool interception so game
  state and ``tool_audit`` are never mutated.
"""
from __future__ import annotations

import copy
import json
import re
from typing import Any, Dict, List, Mapping, Optional, Sequence, Tuple

from juben_killer.multimodal import (
    has_multimodal_images,
    is_vision_rejection_error,
    mark_vision_supported,
    strip_multimodal_images,
)
from juben_killer.tools import (
    PLAYER_INSPECT_IMAGE_TOOL,
    SUGGEST_RELATION_BOARD_TOOL,
    execute_inspect_image,
)

from ..api_log import record_request, record_response_done, record_tool_followup
from ..llm import adapt_chat_kwargs, create_chat_completion, resolve_tier_client
from .context_compression import estimate_message_tokens
from .history import (
    _role_to_display_name,
    format_actor_chapter_message,
    is_message_visible_to_actor,
)
from .relation_board import (
    RELATION_CATEGORIES,
    RELATION_CERTAINTIES,
    RELATION_DIRECTIONS,
    RELATION_STATUSES,
)


SUMMARY_TOOL_MAX_ROUNDS = 3
_MAX_SUMMARY_PROMPT_CHARS = 2000
_MAX_DRAFT_NODES = 20
_MAX_DRAFT_EDGES = 40
_JSON_FENCE_RE = re.compile(r"```(?:json)?\s*(\{.*?\})\s*```", re.DOTALL | re.IGNORECASE)

PLAYER_NOTES_ANALYST_SYSTEM_PROMPT = (
    "你是剧本杀玩家的专属推理笔记助手，帮助玩家把已解锁的个人剧本、线索与公开讨论整理成"
    "清晰、高密度的中文 Markdown 推理笔记。\n"
    "严格遵守以下原则：\n"
    "1. 只依据提供给你的已解锁章节正文、图片线索和可见讨论记录进行整理，严禁凭空编造剧情或脑补未出现的设定。\n"
    "2. 区分「已确认客观事实」与「某人单方陈述/待验证推测」，重要信息尽量注明章节或发言人出处。\n"
    "3. 第一行用一级标题 `# 标题` 给出简短准确的笔记标题（不超过 24 字），随后用二级标题 `##` 与列表分块呈现，重点词句用加粗标出。\n"
    "4. 若章节附带了平面图、日记截图、物证照等推理必需图片，可按需调用 `inspect_image` 工具查看细节；"
    "纯封面、装饰图或角色立绘海报无需查看。"
)

PLAYER_RELATION_FALLBACK_SYSTEM_PROMPT = (
    "你是剧本杀玩家的专属人物关系整理助手，帮助玩家从已解锁剧本与公开讨论中梳理清晰、客观的人物节点与关系连线。\n"
    "严格遵守以下原则：\n"
    "1. 只依据提供给你的已解锁线索与可见讨论记录整理，严禁凭空编造未出现的设定。\n"
    "2. 整理完成后直接调用 `suggest_relation_board` 工具提交结构化草案（或输出单个 JSON 对象）。\n"
    "3. 若章节附带平面图、物证照等必需图片，可按需调用 `inspect_image` 查看；纯封面/立绘无需查看。"
)


def _normalize_selected_acts(
    scope: str,
    acts: Optional[Sequence[int]],
    current_act: int,
) -> Tuple[str, List[int]]:
    clean_scope = str(scope or "full").strip().lower()
    if clean_scope not in ("full", "chapters"):
        raise ValueError("scope 必须是 'full' 或 'chapters'")
    if current_act < 0:
        raise ValueError("游戏尚未开局，暂无可总结的内容")
    if clean_scope == "full":
        return "full", list(range(0, int(current_act) + 1))

    if not acts:
        raise ValueError("选择指定章节模式时，至少需要勾选 1 个已解锁章节")
    cleaned: List[int] = []
    for raw in acts:
        if isinstance(raw, bool) or not isinstance(raw, int):
            raise ValueError(f"非法的章节号：{raw!r}")
        if raw < 0 or raw > int(current_act):
            raise ValueError(f"第 {raw} 章尚未解锁（当前进度：第 {current_act} 章）")
        if raw not in cleaned:
            cleaned.append(raw)
    cleaned.sort()
    return "chapters", cleaned


def _format_acts_label(acts: Sequence[int]) -> str:
    items = [int(a) for a in acts]
    if not items:
        return ""
    if len(items) == 1:
        return f"第 {items[0]} 章"
    if len(items) <= 4:
        return "第 " + "、".join(str(a) for a in items) + " 章"
    return f"第 {items[0]}–{items[-1]} 章等 {len(items)} 章"


def _tool_calls_as_dicts(tool_calls: Any) -> List[Dict[str, Any]]:
    normalized: List[Dict[str, Any]] = []
    for call in tool_calls or []:
        if isinstance(call, dict):
            normalized.append(call)
            continue
        function = getattr(call, "function", None)
        normalized.append(
            {
                "id": getattr(call, "id", "") or "",
                "type": getattr(call, "type", "function") or "function",
                "function": {
                    "name": getattr(function, "name", "") or "",
                    "arguments": getattr(function, "arguments", "") or "{}",
                },
            }
        )
    return normalized


def _create_with_vision_fallback(
    client: Any,
    kw: Dict[str, Any],
    config: Mapping[str, Any],
) -> Tuple[Any, bool]:
    try:
        resp = create_chat_completion(client, kw, config=config)
        if has_multimodal_images(kw.get("messages")):
            mark_vision_supported(
                str(config.get("base_url") or ""),
                str(config.get("model") or ""),
                True,
            )
        return resp, False
    except Exception as exc:
        if has_multimodal_images(kw.get("messages")) and is_vision_rejection_error(exc):
            mark_vision_supported(
                str(config.get("base_url") or ""),
                str(config.get("model") or ""),
                False,
            )
            degraded_kw = dict(kw)
            degraded_kw["messages"] = strip_multimodal_images(kw.get("messages") or [])
            return create_chat_completion(client, degraded_kw, config=config), True
        raise


def _resolve_host_summary_kwargs(
    host_cfg: Mapping[str, Any],
    messages: List[Dict[str, Any]],
    *,
    tools: Optional[List[Dict[str, Any]]] = None,
    min_max_tokens: int = 4096,
    max_tokens_cap: int = 30000,
) -> Dict[str, Any]:
    cfg_max = int(host_cfg.get("max_tokens", 8192) or 8192)
    eff_thinking = (
        "enabled"
        if str(host_cfg.get("thinking") or "").strip().lower() == "enabled"
        else "disabled"
    )
    eff_effort = str(host_cfg.get("reasoning_effort") or "")
    target_max = max(min_max_tokens, cfg_max) if eff_thinking == "enabled" else max(2048, cfg_max)
    resolved_max = max(512, min(max_tokens_cap, target_max))

    raw_kw: Dict[str, Any] = {
        "model": host_cfg.get("model"),
        "messages": messages,
        "temperature": 0.2,
        "max_tokens": resolved_max,
        "top_p": 1.0,
        "stream": False,
    }
    if tools:
        raw_kw["tools"] = tools
    return adapt_chat_kwargs(
        raw_kw,
        config=host_cfg,
        thinking=eff_thinking,
        reasoning_effort=eff_effort,
    )


def _format_player_dialogue_line(
    message: Any,
    player_id: int,
    script: Any,
    human_player_id: Optional[int],
) -> str:
    my_role = f"player{player_id}"
    my_name = (
        script.player_name_hint(player_id)
        if script is not None and hasattr(script, "player_name_hint")
        else f"玩家{player_id}"
    )
    visibility = str(getattr(message, "visibility", "public") or "public")
    content = str(getattr(message, "content", "") or "").strip()
    act = int(getattr(message, "act", -1))
    act_tag = f"[第{act}章] " if act >= 0 else ""

    if visibility.startswith("private:"):
        speaker = _role_to_display_name(message.role, script, human_player_id)
        return f"{act_tag}[私密传音 · {speaker} → 我({my_name})]：{content}"
    if message.role == my_role:
        return f"{act_tag}我（玩家{player_id}·{my_name}）：{content}"
    speaker = _role_to_display_name(message.role, script, human_player_id)
    return f"{act_tag}{speaker}：{content}"


def _build_player_pov_context(
    *,
    state: Any,
    script: Any,
    player_id: int,
    scope: str,
    selected_acts: Sequence[int],
    include_discussion: bool,
    token_limit: int,
    system_prompt: str = PLAYER_NOTES_ANALYST_SYSTEM_PROMPT,
    tools: Optional[List[Dict[str, Any]]] = None,
) -> Tuple[List[Dict[str, Any]], int]:
    """Build strictly anti-spoiler player-POV context messages and return ``(messages, trimmed_count)``."""
    actor = f"player{player_id}"
    my_name = (
        script.player_name_hint(player_id)
        if script is not None and hasattr(script, "player_name_hint")
        else f"玩家{player_id}"
    )
    current_act = int(getattr(state, "current_act", 0))
    human_pid = getattr(state, "human_player_id", player_id)

    roster_parts: List[str] = []
    if script is not None and hasattr(script, "player_ids"):
        for pid in getattr(script, "player_ids", []):
            pname = script.player_name_hint(pid)
            marker = "（我）" if int(pid) == int(player_id) else ""
            roster_parts.append(f"玩家{pid}({pname}){marker}")

    intro_lines = [
        f"当前视角：我是玩家{player_id}（{my_name}），当前对局进度：第 {current_act} 章。",
    ]
    if roster_parts:
        intro_lines.append("本局玩家列表：" + "、".join(roster_parts) + "。")

    base_messages: List[Dict[str, Any]] = [
        {"role": "system", "content": system_prompt},
        {"role": "user", "content": "\n".join(intro_lines)},
    ]

    chapter_messages: List[Dict[str, Any]] = []
    for act in selected_acts:
        chap_msg = format_actor_chapter_message(actor, int(act), script)
        if chap_msg is not None:
            chapter_messages.append(chap_msg)

    dialogue_lines: List[str] = []
    if scope == "full" or include_discussion:
        act_set = set(int(a) for a in selected_acts)
        for msg in state.discuss_messages_snapshot():
            if not is_message_visible_to_actor(msg, actor):
                continue
            kind = str(
                getattr(msg, "kind", "")
                or ("system" if msg.role == "system" else "speech")
            )
            if kind != "speech" or msg.role == "system":
                continue
            if not str(getattr(msg, "content", "") or "").strip():
                continue
            if scope == "chapters":
                msg_act = int(getattr(msg, "act", -1))
                if msg_act not in act_set:
                    continue
            dialogue_lines.append(
                _format_player_dialogue_line(msg, player_id, script, human_pid)
            )

    # Token-budget protection: keep ALL selected chapter scripts intact and trim oldest chatter first.
    trimmed_messages = 0
    budget = max(12000, int(token_limit or 128000) - 16000)

    def _assemble(lines: List[str]) -> List[Dict[str, Any]]:
        assembled = list(base_messages) + list(chapter_messages)
        if lines:
            header = (
                "【以下为我可见的全部公开讨论与私密传音记录（按时间顺序）】\n\n"
                if scope == "full"
                else f"【以下为{_format_acts_label(selected_acts)}期间的可见讨论记录】\n\n"
            )
            assembled.append({"role": "user", "content": header + "\n\n".join(lines)})
        return assembled

    messages = _assemble(dialogue_lines)
    if dialogue_lines and estimate_message_tokens(messages, tools=tools) > budget:
        lo, hi = 0, len(dialogue_lines)
        while lo < hi:
            mid = (lo + hi) // 2
            candidate = _assemble(dialogue_lines[mid:])
            if estimate_message_tokens(candidate, tools=tools) <= budget:
                hi = mid
            else:
                lo = mid + 1
        trimmed_messages = lo
        messages = _assemble(dialogue_lines[trimmed_messages:])

    return messages, trimmed_messages


def _extract_title_and_body(
    raw_markdown: str,
    fallback_title: str,
) -> Tuple[str, str]:
    text = str(raw_markdown or "").strip()
    if not text:
        raise ValueError("AI 未返回有效的笔记内容，请重试一次")

    lines = text.splitlines()
    title = fallback_title
    body_start = 0
    for idx, line in enumerate(lines):
        stripped = line.strip()
        if not stripped:
            continue
        if stripped.startswith("# ") and not stripped.startswith("##"):
            candidate = stripped[2:].strip().strip("*`")
            if candidate:
                title = candidate[:80]
                body_start = idx + 1
        break

    body = "\n".join(lines[body_start:]).strip()
    if not body:
        body = text
    return title, body


def summarize_player_notes(
    *,
    service: Any,
    player_id: int,
    scope: str = "full",
    acts: Optional[Sequence[int]] = None,
    include_discussion: bool = False,
    prompt: str = "",
) -> Dict[str, Any]:
    """Generate a player-POV Markdown note summary using the Host model tier."""
    if service.script is None:
        raise RuntimeError("请先加载剧本")
    if service.client is None:
        raise RuntimeError("模型客户端尚未配置")

    current_act = int(getattr(service.state, "current_act", -1))
    clean_scope, selected_acts = _normalize_selected_acts(scope, acts, current_act)
    clean_prompt = str(prompt or "").strip()[:_MAX_SUMMARY_PROMPT_CHARS]

    host_client, host_cfg = resolve_tier_client(service.client, service.config, tier="host")
    tools = [PLAYER_INSPECT_IMAGE_TOOL]
    token_limit = int(getattr(service, "context_compaction_token_limit", 128000) or 128000)

    prepared_base, trimmed_messages = _build_player_pov_context(
        state=service.state,
        script=service.script,
        player_id=player_id,
        scope=clean_scope,
        selected_acts=selected_acts,
        include_discussion=bool(include_discussion),
        token_limit=token_limit,
        system_prompt=PLAYER_NOTES_ANALYST_SYSTEM_PROMPT,
        tools=tools,
    )

    if clean_scope == "chapters":
        acts_label = _format_acts_label(selected_acts)
        disc_hint = "并结合所附讨论发言" if include_discussion else "仅基于所选章节的剧本与线索原文"
        task_lines = [
            f"请帮我为{acts_label}划重点、整理一份结构化推理笔记（{disc_hint}）。",
            "建议包含以下板块（可根据实际内容增减，不要强行凑空段）：",
            "1. 核心事实与关键物证（标注时间、地点、道具、人物状态等硬信息）",
            "2. 关键时间线（按时间顺序简明列出）",
            "3. 值得留意的疑点、反常细节或潜在矛盾",
            "4. 下一步需要向队友核实的问题",
        ]
        fallback_title = f"AI 重点 · {acts_label}"
    else:
        task_lines = [
            f"请帮我把截至目前（第 {current_act} 章）我掌握的全部线索与公开讨论，整理成一份高密度全局推理笔记。",
            "建议包含以下板块（可根据实际内容增减）：",
            "1. 当前案件核心时间线",
            "2. 已确认的客观事实与关键物证",
            "3. 各角色关键陈述、不在场证明及供词矛盾",
            "4. 我的私有线索/隐秘信息备忘（便于盘问时自己掌握）",
            "5. 当前未解核心疑点与下一步调查方向",
        ]
        fallback_title = f"AI 推理总结（截至第 {current_act} 章）"

    if clean_prompt:
        task_lines.append(f"\n【玩家特别要求（请优先满足）】\n{clean_prompt}")
    task_lines.append("\n请直接输出 Markdown 正文（首行用 `# 标题` 拟定简短标题）。")

    prepared_base.append({"role": "user", "content": "\n".join(task_lines)})

    actor = f"player{player_id}"
    conversation: List[Dict[str, Any]] = []
    parent_call_id = ""
    allowed_act_set = set(int(a) for a in selected_acts)
    inspected_images: List[str] = []
    final_content = ""

    for round_index in range(SUMMARY_TOOL_MAX_ROUNDS):
        msgs = list(prepared_base) + list(conversation)
        kw = _resolve_host_summary_kwargs(host_cfg, msgs, tools=tools)
        if round_index == 0:
            cid = record_request(actor, "note_summary", kw, provider_tier="host")
            parent_call_id = cid
        else:
            cid = record_tool_followup(
                actor,
                "note_summary",
                kw,
                call_id_parent=parent_call_id,
                followup_index=round_index,
                provider_tier="host",
            )
        try:
            resp, degraded = _create_with_vision_fallback(host_client, kw, host_cfg)
            if degraded:
                conversation = strip_multimodal_images(conversation)
                prepared_base = strip_multimodal_images(prepared_base)
        except Exception as exc:
            record_response_done(actor, "note_summary", cid, "", error=exc)
            raise

        choice = resp.choices[0]
        msg = choice.message
        content = getattr(msg, "content", None) or ""
        reasoning = getattr(msg, "reasoning_content", None) or ""
        tool_calls = _tool_calls_as_dicts(getattr(msg, "tool_calls", None) or [])
        usage = getattr(resp, "usage", None)
        record_response_done(
            actor,
            "note_summary",
            cid,
            content,
            finish_reason=getattr(choice, "finish_reason", None),
            tool_calls=tool_calls or None,
            reasoning_content=reasoning,
            usage=usage,
        )

        if not tool_calls:
            final_content = content
            break

        conversation.append(
            {
                "role": "assistant",
                "content": content,
                "reasoning_content": reasoning,
                "tool_calls": tool_calls,
            }
        )
        tool_msgs: List[Dict[str, Any]] = []
        followup_users: List[Dict[str, Any]] = []
        for call in tool_calls:
            call_id = str(call.get("id") or "")
            fn = call.get("function") or {}
            name = str(fn.get("name") or "")
            try:
                args = json.loads(fn.get("arguments") or "{}")
                if not isinstance(args, dict):
                    raise ValueError("参数必须是 JSON 对象")
            except (TypeError, ValueError, json.JSONDecodeError) as exc:
                tool_msgs.append(
                    {
                        "role": "tool",
                        "tool_call_id": call_id,
                        "content": json.dumps({"ok": False, "error": str(exc)}, ensure_ascii=False),
                    }
                )
                continue

            if name == "inspect_image":
                raw_act = args.get("act")
                if (
                    clean_scope == "chapters"
                    and isinstance(raw_act, int)
                    and not isinstance(raw_act, bool)
                    and raw_act not in allowed_act_set
                ):
                    result = {
                        "ok": False,
                        "error": f"当前仅总结{_format_acts_label(selected_acts)}，禁止查看其他章节图片",
                    }
                    mm_msg = None
                else:
                    result, mm_msg = execute_inspect_image(
                        args,
                        service.script,
                        config=host_cfg,
                        allowed_max_act=current_act,
                        fixed_player_id=player_id,
                    )
                    if result.get("ok") and result.get("image_name"):
                        inspected_images.append(f"第{result['act']}章:{result['image_name']}")
                tool_msgs.append(
                    {
                        "role": "tool",
                        "tool_call_id": call_id,
                        "content": json.dumps(result, ensure_ascii=False),
                    }
                )
                if mm_msg is not None:
                    followup_users.append(mm_msg)
            else:
                tool_msgs.append(
                    {
                        "role": "tool",
                        "tool_call_id": call_id,
                        "content": json.dumps(
                            {"ok": False, "error": f"总结笔记不支持调用工具：{name}"},
                            ensure_ascii=False,
                        ),
                    }
                )
        conversation.extend(tool_msgs + followup_users)
    else:
        # 达到看图轮次上限后收束输出纯 Markdown 正文
        converge_msgs = (
            list(prepared_base)
            + list(conversation)
            + [{"role": "user", "content": "看图配额已用尽，请不再调用工具，直接输出最终 Markdown 推理笔记。"}]
        )
        kw = _resolve_host_summary_kwargs(host_cfg, converge_msgs, tools=None)
        cid = record_tool_followup(
            actor,
            "note_summary",
            kw,
            call_id_parent=parent_call_id,
            followup_index=SUMMARY_TOOL_MAX_ROUNDS + 1,
            provider_tier="host",
        )
        try:
            resp, _degraded = _create_with_vision_fallback(host_client, kw, host_cfg)
        except Exception as exc:
            record_response_done(actor, "note_summary", cid, "", error=exc)
            raise
        choice = resp.choices[0]
        final_content = getattr(choice.message, "content", None) or ""
        record_response_done(
            actor,
            "note_summary",
            cid,
            final_content,
            finish_reason=getattr(choice, "finish_reason", None),
            reasoning_content=getattr(choice.message, "reasoning_content", None) or "",
            usage=getattr(resp, "usage", None),
        )

    title, body = _extract_title_and_body(final_content, fallback_title)
    return {
        "title": title,
        "content": body,
        "scope": clean_scope,
        "acts": list(selected_acts),
        "trimmed_messages": trimmed_messages,
        "inspected_images": inspected_images,
    }


def _format_existing_board_summary(board: Optional[Mapping[str, Any]]) -> str:
    if not isinstance(board, Mapping):
        return ""
    nodes = board.get("nodes") or []
    edges = board.get("edges") or []
    if not nodes and not edges:
        return ""

    node_by_id: Dict[str, str] = {}
    node_lines: List[str] = []
    for n in nodes[:50]:
        if not isinstance(n, Mapping):
            continue
        nid = str(n.get("id") or "")
        label = str(n.get("label") or "").strip()
        if not label:
            continue
        node_by_id[nid] = label
        extras: List[str] = []
        aliases = [str(a).strip() for a in (n.get("aliases") or []) if str(a).strip()]
        if aliases:
            extras.append("别名:" + "/".join(aliases[:4]))
        pid = n.get("player_id")
        if isinstance(pid, int) and not isinstance(pid, bool) and pid > 0:
            extras.append(f"玩家{pid}")
        note = str(n.get("note") or "").strip()
        if note:
            extras.append(f"注:{note[:30]}")
        suffix = f"（{'，'.join(extras)}）" if extras else ""
        node_lines.append(f"- {label}{suffix}")

    edge_lines: List[str] = []
    for e in edges[:80]:
        if not isinstance(e, Mapping):
            continue
        src = node_by_id.get(str(e.get("source_id") or ""), "")
        tgt = node_by_id.get(str(e.get("target_id") or ""), "")
        lbl = str(e.get("label") or "").strip()
        if not (src and tgt and lbl):
            continue
        cat = str(e.get("category") or "other")
        cert = str(e.get("certainty") or "guess")
        edge_lines.append(f"- {src} -> {tgt}：{lbl} [{cat}/{cert}]")

    parts: List[str] = [
        "【玩家当前画布已有内容（请尽量复用已有节点名，避免重复输出已完全覆盖的相同关系，重点补充遗漏人物/新发现关系/新证据）】"
    ]
    if node_lines:
        parts.append("已有节点：\n" + "\n".join(node_lines))
    if edge_lines:
        parts.append("已有关系：\n" + "\n".join(edge_lines))
    return "\n".join(parts)


def _extract_json_object(text: str) -> Optional[Dict[str, Any]]:
    raw = str(text or "").strip()
    if not raw:
        return None
    for match in _JSON_FENCE_RE.finditer(raw):
        try:
            obj = json.loads(match.group(1))
            if isinstance(obj, dict):
                return obj
        except json.JSONDecodeError:
            continue
    start = raw.find("{")
    end = raw.rfind("}")
    if start != -1 and end > start:
        try:
            obj = json.loads(raw[start : end + 1])
            if isinstance(obj, dict):
                return obj
        except json.JSONDecodeError:
            return None
    return None


def _sanitize_relation_draft(
    raw: Mapping[str, Any],
    fallback_summary: str,
) -> Dict[str, Any]:
    summary = str(raw.get("summary") or "").strip()[:120] or fallback_summary
    raw_nodes = raw.get("nodes") if isinstance(raw.get("nodes"), list) else []
    raw_edges = raw.get("edges") if isinstance(raw.get("edges"), list) else []

    nodes: List[Dict[str, Any]] = []
    for item in raw_nodes:
        if not isinstance(item, Mapping):
            continue
        label = str(item.get("label") or "").strip()[:80]
        if not label:
            continue
        node: Dict[str, Any] = {"label": label}
        aliases = item.get("aliases")
        if isinstance(aliases, list):
            cleaned_aliases = [
                str(a).strip()[:32] for a in aliases if str(a).strip()
            ][:8]
            if cleaned_aliases:
                node["aliases"] = cleaned_aliases
        pid = item.get("player_id")
        if isinstance(pid, int) and not isinstance(pid, bool) and pid > 0:
            node["player_id"] = pid
        note = str(item.get("note") or "").strip()[:2000]
        if note:
            node["note"] = note
        nodes.append(node)
        if len(nodes) >= _MAX_DRAFT_NODES:
            break

    edges: List[Dict[str, Any]] = []
    for item in raw_edges:
        if not isinstance(item, Mapping):
            continue
        src = str(item.get("source_label") or "").strip()[:80]
        tgt = str(item.get("target_label") or "").strip()[:80]
        label = str(item.get("label") or "").strip()[:80]
        if not (src and tgt and label) or src == tgt:
            continue
        category = str(item.get("category") or "other").strip().lower()
        if category not in RELATION_CATEGORIES:
            category = "other"
        direction = str(item.get("direction") or "forward").strip().lower()
        if direction not in RELATION_DIRECTIONS:
            direction = "forward"
        certainty = str(item.get("certainty") or "guess").strip().lower()
        if certainty not in RELATION_CERTAINTIES:
            certainty = "guess"
        status = str(item.get("status") or "current").strip().lower()
        if status not in RELATION_STATUSES:
            status = "current"
        edge: Dict[str, Any] = {
            "source_label": src,
            "target_label": tgt,
            "label": label,
            "category": category,
            "direction": direction,
            "certainty": certainty,
            "status": status,
        }
        evidence = str(item.get("evidence") or "").strip()[:1000]
        if evidence:
            edge["evidence"] = evidence
        note = str(item.get("note") or "").strip()[:2000]
        if note:
            edge["note"] = note
        edges.append(edge)
        if len(edges) >= _MAX_DRAFT_EDGES:
            break

    if not nodes and not edges:
        raise ValueError("AI 未提取到新的有效人物或关系（可能当前画布已涵盖相关内容，可尝试调整提示词）")

    return {
        "summary": summary,
        "nodes": nodes,
        "edges": edges,
    }


def summarize_relation_board_draft(
    *,
    service: Any,
    player_id: Optional[int],
    existing_board: Optional[Mapping[str, Any]] = None,
    scope: str = "full",
    acts: Optional[Sequence[int]] = None,
    prompt: str = "",
    incremental: bool = True,
) -> Dict[str, Any]:
    """Generate a structured, anti-spoiler Relation Board draft reusing Host's warm KV Prefix Cache."""
    if service.script is None:
        raise RuntimeError("请先加载剧本")
    if service.client is None:
        raise RuntimeError("模型客户端尚未配置")

    current_act = int(getattr(service.state, "current_act", -1))
    clean_scope, selected_acts = _normalize_selected_acts(scope, acts, current_act)
    clean_prompt = str(prompt or "").strip()[:_MAX_SUMMARY_PROMPT_CHARS]

    host_agent = getattr(service, "host_agent", None)
    host_client, host_cfg = resolve_tier_client(service.client, service.config, tier="host")
    use_host_cache = host_agent is not None

    if use_host_cache:
        use_events = (
            service._uses_eventized_chapters()
            if hasattr(service, "_uses_eventized_chapters")
            else False
        )
        history = service.build_history("host", include_chapter_events=use_events)
        prepared_base = copy.deepcopy(
            service._preview_agent_messages(
                "host",
                host_agent,
                history,
                mutate=False,
                chapter_events_in_history=use_events,
            )
        )
        # 保持 tools 与主持人常规回合逐字节一致，最大化命中 Host 热 KV Prefix Cache
        tools = (
            host_agent._active_tools()
            if hasattr(host_agent, "_active_tools") and callable(host_agent._active_tools)
            else [SUGGEST_RELATION_BOARD_TOOL]
        )
        eff_cfg = dict(getattr(host_agent, "config", None) or host_cfg)
        actor = "host"
    else:
        tools = [PLAYER_INSPECT_IMAGE_TOOL, SUGGEST_RELATION_BOARD_TOOL]
        token_limit = int(getattr(service, "context_compaction_token_limit", 128000) or 128000)
        fallback_pid = int(player_id) if player_id is not None else int(getattr(service.state, "human_player_id", 1) or 1)
        prepared_base, _trimmed = _build_player_pov_context(
            state=service.state,
            script=service.script,
            player_id=fallback_pid,
            scope=clean_scope,
            selected_acts=selected_acts,
            include_discussion=True,
            token_limit=token_limit,
            system_prompt=PLAYER_RELATION_FALLBACK_SYSTEM_PROMPT,
            tools=tools,
        )
        eff_cfg = dict(host_cfg)
        actor = f"player{fallback_pid}"

    if player_id is not None and hasattr(service.script, "player_name_hint"):
        requester_label = f"玩家{player_id}（{service.script.player_name_hint(player_id)}）"
    else:
        requester_label = "当前玩家"

    if clean_scope == "chapters":
        acts_label = _format_acts_label(selected_acts)
        scope_instruction = (
            f"本次仅聚焦整理 **{acts_label}** 中新出场或新揭示的人物与关系（不必重复早期章节已明朗的旧关系）。"
        )
        fallback_summary = f"AI 整理人物关系（{acts_label}）"
    else:
        scope_instruction = (
            f"请全面梳理截至目前（第 {current_act} 章）已公开揭示的关键人物、别名身份与彼此关系。"
        )
        fallback_summary = f"AI 整理人物关系（截至第 {current_act} 章）"

    task_blocks: List[str] = [
        f"[系统任务 · 为 {requester_label} 生成个人人物关系板草案（只读，不推进剧情）]",
        scope_instruction,
        "【防剧透铁律（最高优先级，违反即严重事故）】",
        "1. **绝对禁止泄露真凶/凶手/作案者/幕后黑手**：严禁在节点备注、关系标签或证据中直接或间接指认当前案件或全本真凶（除非该案件已由公开剧情/过关结算正式揭晓）。",
        "2. **严禁泄露未公开剧情与隐藏关系**：主持人手册仅用于校准规范人名、别名与核对已公开事实；凡尚未在公开讨论中披露且不属于该请求玩家已解锁个人线索的隐藏身份、隐藏血缘/共犯/仇恨/动机关系，一律禁止画入草案！",
        f"3. **严禁越章剧透**：绝对不得使用超过第 {current_act} 章的任何内容。",
        "4. **规范标注依据与确定度**：每条关系的 `evidence` 须注明公开出处（如“第X章公共线索”“玩家Y公开陈述”），严禁写“主持人手册”；事实确凿标 `confirmed`，单方说法/推理标 `guess` 或 `rumor`。",
        "5. **只读执行约束**：严禁调用 `advance_script`、`notes`、`whisper_player`、`call_ai_players`、`read_chapter`、`search_script`；"
        f"仅允许在必要时调用 `inspect_image`（且 `act <= {current_act}`）核对已解锁图片细节，整理完毕后**直接调用 `suggest_relation_board` 工具提交草案**（单次最多 20 个节点、40 条边）。",
    ]

    if incremental:
        board_summary = _format_existing_board_summary(existing_board)
        if board_summary:
            task_blocks.append("\n" + board_summary)

    if clean_prompt:
        task_blocks.append(f"\n【玩家特别要求（在严格遵守防剧透铁律的前提下优先满足）】\n{clean_prompt}")

    prepared_base.append({"role": "user", "content": "\n".join(task_blocks)})

    conversation: List[Dict[str, Any]] = []
    parent_call_id = ""
    captured_draft: Optional[Dict[str, Any]] = None
    inspected_images: List[str] = []

    for round_index in range(SUMMARY_TOOL_MAX_ROUNDS):
        msgs = list(prepared_base) + list(conversation)
        kw = _resolve_host_summary_kwargs(eff_cfg, msgs, tools=tools)
        if round_index == 0:
            cid = record_request(actor, "relation_summary", kw, provider_tier="host")
            parent_call_id = cid
        else:
            cid = record_tool_followup(
                actor,
                "relation_summary",
                kw,
                call_id_parent=parent_call_id,
                followup_index=round_index,
                provider_tier="host",
            )
        try:
            resp, degraded = _create_with_vision_fallback(host_client, kw, eff_cfg)
            if degraded:
                conversation = strip_multimodal_images(conversation)
                prepared_base = strip_multimodal_images(prepared_base)
        except Exception as exc:
            record_response_done(actor, "relation_summary", cid, "", error=exc)
            raise

        choice = resp.choices[0]
        msg = choice.message
        content = getattr(msg, "content", None) or ""
        reasoning = getattr(msg, "reasoning_content", None) or ""
        tool_calls = _tool_calls_as_dicts(getattr(msg, "tool_calls", None) or [])
        usage = getattr(resp, "usage", None)
        record_response_done(
            actor,
            "relation_summary",
            cid,
            content,
            finish_reason=getattr(choice, "finish_reason", None),
            tool_calls=tool_calls or None,
            reasoning_content=reasoning,
            usage=usage,
        )

        if not tool_calls:
            parsed = _extract_json_object(content)
            if parsed is not None:
                captured_draft = parsed
                break
            if round_index + 1 < SUMMARY_TOOL_MAX_ROUNDS:
                conversation.append({"role": "assistant", "content": content})
                conversation.append(
                    {
                        "role": "user",
                        "content": (
                            "请不要输出纯自然语言说明，立即调用 `suggest_relation_board` 工具提交结构化人物关系草案"
                            "（或直接输出包含 `summary`、`nodes`、`edges` 的单个 JSON 对象）。"
                        ),
                    }
                )
                continue
            break

        # 优先拦截 suggest_relation_board，直接捕获结构化草案而不污染全局 state 或再多跑一轮 LLM
        for call in tool_calls:
            fn = call.get("function") or {}
            if str(fn.get("name") or "") == "suggest_relation_board":
                try:
                    args = json.loads(fn.get("arguments") or "{}")
                    if isinstance(args, dict):
                        captured_draft = args
                        break
                except (TypeError, ValueError, json.JSONDecodeError):
                    pass
        if captured_draft is not None:
            break

        conversation.append(
            {
                "role": "assistant",
                "content": content,
                "reasoning_content": reasoning,
                "tool_calls": tool_calls,
            }
        )
        tool_msgs: List[Dict[str, Any]] = []
        followup_users: List[Dict[str, Any]] = []
        for call in tool_calls:
            call_id = str(call.get("id") or "")
            fn = call.get("function") or {}
            name = str(fn.get("name") or "")
            try:
                args = json.loads(fn.get("arguments") or "{}")
                if not isinstance(args, dict):
                    raise ValueError("参数必须是 JSON 对象")
            except (TypeError, ValueError, json.JSONDecodeError) as exc:
                tool_msgs.append(
                    {
                        "role": "tool",
                        "tool_call_id": call_id,
                        "content": json.dumps({"ok": False, "error": str(exc)}, ensure_ascii=False),
                    }
                )
                continue

            if name == "inspect_image":
                result, mm_msg = execute_inspect_image(
                    args,
                    service.script,
                    config=eff_cfg,
                    allowed_max_act=current_act,
                    fixed_player_id=None if use_host_cache else player_id,
                )
                if result.get("ok") and result.get("image_name"):
                    inspected_images.append(f"第{result['act']}章:{result['image_name']}")
                tool_msgs.append(
                    {
                        "role": "tool",
                        "tool_call_id": call_id,
                        "content": json.dumps(result, ensure_ascii=False),
                    }
                )
                if mm_msg is not None:
                    followup_users.append(mm_msg)
            else:
                tool_msgs.append(
                    {
                        "role": "tool",
                        "tool_call_id": call_id,
                        "content": json.dumps(
                            {
                                "ok": False,
                                "error": (
                                    f"当前为只读人物关系整理任务，禁止调用 `{name}`；"
                                    "请立即调用 `suggest_relation_board` 提交关系草案。"
                                ),
                            },
                            ensure_ascii=False,
                        ),
                    }
                )
        conversation.extend(tool_msgs + followup_users)

    if captured_draft is None:
        # 最后兜底：明确要求仅输出 JSON 对象
        converge_msgs = (
            list(prepared_base)
            + list(conversation)
            + [
                {
                    "role": "user",
                    "content": (
                        "请不再调用其他工具，立即调用 `suggest_relation_board` 或直接输出一个 JSON 对象："
                        '{"summary":"...", "nodes":[{"label":"...","aliases":[],"note":"..."}], '
                        '"edges":[{"source_label":"...","target_label":"...","label":"...",'
                        '"category":"other","direction":"forward","certainty":"guess","status":"current","evidence":"..."}]}'
                    ),
                }
            ]
        )
        kw = _resolve_host_summary_kwargs(eff_cfg, converge_msgs, tools=tools)
        cid = record_tool_followup(
            actor,
            "relation_summary",
            kw,
            call_id_parent=parent_call_id,
            followup_index=SUMMARY_TOOL_MAX_ROUNDS + 1,
            provider_tier="host",
        )
        try:
            resp, _degraded = _create_with_vision_fallback(host_client, kw, eff_cfg)
        except Exception as exc:
            record_response_done(actor, "relation_summary", cid, "", error=exc)
            raise
        choice = resp.choices[0]
        msg = choice.message
        content = getattr(msg, "content", None) or ""
        tool_calls = _tool_calls_as_dicts(getattr(msg, "tool_calls", None) or [])
        record_response_done(
            actor,
            "relation_summary",
            cid,
            content,
            finish_reason=getattr(choice, "finish_reason", None),
            tool_calls=tool_calls or None,
            reasoning_content=getattr(msg, "reasoning_content", None) or "",
            usage=getattr(resp, "usage", None),
        )
        for call in tool_calls:
            fn = call.get("function") or {}
            if str(fn.get("name") or "") == "suggest_relation_board":
                try:
                    args = json.loads(fn.get("arguments") or "{}")
                    if isinstance(args, dict):
                        captured_draft = args
                        break
                except (TypeError, ValueError, json.JSONDecodeError):
                    pass
        if captured_draft is None:
            captured_draft = _extract_json_object(content)

    if captured_draft is None:
        raise ValueError("AI 未能生成结构化的人物关系草案，请重试或精简提示词")

    sanitized = _sanitize_relation_draft(captured_draft, fallback_summary)
    return {
        **sanitized,
        "scope": clean_scope,
        "acts": list(selected_acts),
        "used_host_cache": use_host_cache,
        "inspected_images": inspected_images,
    }


__all__ = [
    "PLAYER_NOTES_ANALYST_SYSTEM_PROMPT",
    "PLAYER_RELATION_FALLBACK_SYSTEM_PROMPT",
    "summarize_player_notes",
    "summarize_relation_board_draft",
]
