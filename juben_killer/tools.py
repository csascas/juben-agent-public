"""Host (DM) and AI Player (sub-agent) tool schemas and executors.

Host (DM) tools:
- advance_script: unlimited multi-act progression with optional verified_points
- read_chapter: unrestricted full-script reading (host or any player_id)
- search_script: unrestricted full-script keyword search
- inspect_image: multimodal clue image inspection (Scheme B with vision degradation)
- notes: single-player notes or multiplayer room public whiteboard notes
- suggest_relation_board: propose relation-board nodes/edges without overwriting player canvas
- whisper_player: send a private message visible only to DM and target player

AI Player tools (lightweight, max 2 rounds):
- read_my_chapter: strictly bounded to 0 <= act <= current_act (no spoilers)
- inspect_image: strictly bounded to own unlocked chapter images (Scheme B with degradation)
- my_notebook: private per-AI reasoning scratchpad (<= 1500 chars)
- yield_turn: gracefully pass speaking turn without forced filler text
"""
from __future__ import annotations

from typing import Any, Dict, List, Optional, Tuple

from .multimodal import (
    build_image_inspection_message,
    encode_image_data_url,
    is_vision_supported,
)
from .notes import NOTES_TOOL


# ==================== Host Tool Definitions ====================

ADVANCE_TOOL: Dict[str, Any] = {
    "type": "function",
    "function": {
        "name": "advance_script",
        "description": (
            "满足推进条件时调用以推进至下一章（可单回合连调多章），新章原文随结果返回。"
            "严禁只口头宣布翻页/进下一幕而不调用本工具。"
        ),
        "parameters": {
            "type": "object",
            "properties": {
                "reason": {"type": "string", "description": "推进通知文案"},
                "verified_points": {
                    "type": "array",
                    "items": {"type": "string"},
                    "description": "已核对过关要点",
                },
            },
            "required": [],
        },
    },
}

HOST_READ_CHAPTER_TOOL: Dict[str, Any] = {
    "type": "function",
    "function": {
        "name": "read_chapter",
        "description": "查阅任意章节全文（不限 current_act，勿剧透）；不传 player_id 查主持人手册，传入查对应角色。",
        "parameters": {
            "type": "object",
            "properties": {
                "act": {"type": "integer", "description": "章节号(0起)"},
                "player_id": {"type": "integer", "description": "角色编号(1..N)"},
            },
            "required": ["act"],
            "additionalProperties": False,
        },
    },
}

HOST_SEARCH_SCRIPT_TOOL: Dict[str, Any] = {
    "type": "function",
    "function": {
        "name": "search_script",
        "description": "按关键词检索全本（不限 current_act）。",
        "parameters": {
            "type": "object",
            "properties": {
                "query": {"type": "string", "description": "关键词"},
                "scope": {
                    "type": "string",
                    "enum": ["host", "all_players", "all"],
                    "description": "默认 host",
                },
                "max_results": {"type": "integer", "description": "默认8，上限20"},
            },
            "required": ["query"],
            "additionalProperties": False,
        },
    },
}

HOST_INSPECT_IMAGE_TOOL: Dict[str, Any] = {
    "type": "function",
    "function": {
        "name": "inspect_image",
        "description": "多模态查看平面图/物证/线索图（纯封面/立绘勿调，不支持视觉会自动降级）。",
        "parameters": {
            "type": "object",
            "properties": {
                "act": {"type": "integer", "description": "章节号"},
                "image_name": {"type": "string", "description": "图片名或路径"},
                "player_id": {"type": "integer", "description": "可选，0为主持人手册，1..N为玩家"},
            },
            "required": ["act", "image_name"],
            "additionalProperties": False,
        },
    },
}

SUGGEST_RELATION_BOARD_TOOL: Dict[str, Any] = {
    "type": "function",
    "function": {
        "name": "suggest_relation_board",
        "description": (
            "提交人物关系板增补草案（不覆盖画布，由玩家采纳）。"
            "【防剧透红线】仅记已公开或已推理确认的关系，禁剧透未解锁真相。"
        ),
        "parameters": {
            "type": "object",
            "properties": {
                "summary": {"type": "string", "description": "简短说明"},
                "nodes": {
                    "type": "array",
                    "items": {
                        "type": "object",
                        "properties": {
                            "label": {"type": "string"},
                            "player_id": {"type": "integer"},
                            "aliases": {"type": "array", "items": {"type": "string"}},
                            "note": {"type": "string"},
                        },
                        "required": ["label"],
                    },
                },
                "edges": {
                    "type": "array",
                    "items": {
                        "type": "object",
                        "properties": {
                            "source_label": {"type": "string"},
                            "target_label": {"type": "string"},
                            "label": {"type": "string"},
                            "category": {
                                "type": "string",
                                "enum": [
                                    "family",
                                    "romance",
                                    "friend",
                                    "work",
                                    "hostile",
                                    "debt",
                                    "suspect",
                                    "other",
                                ],
                            },
                            "direction": {
                                "type": "string",
                                "enum": ["forward", "both", "none", "unknown"],
                            },
                            "certainty": {
                                "type": "string",
                                "enum": ["confirmed", "guess", "rumor"],
                            },
                            "status": {
                                "type": "string",
                                "enum": ["current", "past", "unknown"],
                            },
                            "evidence": {"type": "string"},
                            "note": {"type": "string"},
                        },
                        "required": ["source_label", "target_label", "label"],
                    },
                },
            },
            "required": ["summary"],
        },
    },
}

WHISPER_PLAYER_TOOL: Dict[str, Any] = {
    "type": "function",
    "function": {
        "name": "whisper_player",
        "description": "向单名玩家发送私密传音（仅主持人与目标可见）。",
        "parameters": {
            "type": "object",
            "properties": {
                "player_id": {"type": "integer", "description": "目标玩家编号(1..N)"},
                "content": {"type": "string", "description": "私密正文"},
            },
            "required": ["player_id", "content"],
            "additionalProperties": False,
        },
    },
}

CALL_AI_PLAYERS_TOOL: Dict[str, Any] = {
    "type": "function",
    "function": {
        "name": "call_ai_players",
        "description": (
            "点名指定AI玩家立即公开发言回应提问/分享线索或记忆（仅限AI玩家，不可点名真人）；"
            "发言会直接写入公开讨论并返回给你。"
        ),
        "parameters": {
            "type": "object",
            "properties": {
                "player_ids": {
                    "type": "array",
                    "items": {"type": "integer"},
                    "description": "按序点名的AI编号列表(1..N，单次≤5人)",
                },
                "prompt": {
                    "type": "string",
                    "description": "可选，向被点名AI传达的具体提问或任务",
                },
            },
            "required": ["player_ids"],
            "additionalProperties": False,
        },
    },
}


# ==================== AI Player Tool Definitions ====================

PLAYER_READ_MY_CHAPTER_TOOL: Dict[str, Any] = {
    "type": "function",
    "function": {
        "name": "read_my_chapter",
        "description": (
            "回查你自己已解锁的某一章剧本原文（仅允许查阅 0 到当前章节，无法查看未解锁章节）。"
            "当早期对话已压缩、你需要精确核对时间线或原话细节时调用。"
        ),
        "parameters": {
            "type": "object",
            "properties": {
                "act": {
                    "type": "integer",
                    "description": "要回查的已解锁章节号（0 <= act <= 当前章节）。",
                },
            },
            "required": ["act"],
            "additionalProperties": False,
        },
    },
}

PLAYER_INSPECT_IMAGE_TOOL: Dict[str, Any] = {
    "type": "function",
    "function": {
        "name": "inspect_image",
        "description": (
            "以多模态方式查看你自己已解锁章节中的线索图片（仅允许查看自己的已解锁图片）。"
            "仅当图片可能包含平面图、物证、日记截图等推理必需信息时再调用，纯封面或角色立绘海报无需调用；"
            "若当前模型不支持视觉识别，会自动降级并返回提示。"
        ),
        "parameters": {
            "type": "object",
            "properties": {
                "act": {
                    "type": "integer",
                    "description": "图片所属已解锁章节号。",
                },
                "image_name": {
                    "type": "string",
                    "description": "图片名称（如 1.jpg）。",
                },
            },
            "required": ["act", "image_name"],
            "additionalProperties": False,
        },
    },
}

PLAYER_NOTEBOOK_TOOL: Dict[str, Any] = {
    "type": "function",
    "function": {
        "name": "my_notebook",
        "description": (
            "读写你自己的角色私密推理备忘录（仅你自己可见，最多 1500 字），"
            "用来记录你对各人的怀疑、已暴露的秘密和下一步试探计划，避免遗忘。"
        ),
        "parameters": {
            "type": "object",
            "properties": {
                "command": {
                    "type": "string",
                    "enum": ["view", "update"],
                    "description": "view 查看当前备忘录；update 整体更新备忘录正文。",
                },
                "content": {
                    "type": "string",
                    "description": "command=update 时必填，完整备忘录正文（<= 1500 字）。",
                },
            },
            "required": ["command"],
            "additionalProperties": False,
        },
    },
}

PLAYER_YIELD_TURN_TOOL: Dict[str, Any] = {
    "type": "function",
    "function": {
        "name": "yield_turn",
        "description": (
            "当你当前确实没有新线索可补充、只是认同他人观点或选择保持沉默观察时调用，"
            "礼貌跳过本轮发言，避免强行凑字数。"
        ),
        "parameters": {
            "type": "object",
            "properties": {
                "reason": {
                    "type": "string",
                    "description": "可选。简短说明跳过原因（例如：赞同刚才的推理，暂不补充）。",
                },
            },
            "required": [],
            "additionalProperties": False,
        },
    },
}

PLAYER_TOOLS: List[Dict[str, Any]] = [
    PLAYER_READ_MY_CHAPTER_TOOL,
    PLAYER_INSPECT_IMAGE_TOOL,
    PLAYER_NOTEBOOK_TOOL,
    PLAYER_YIELD_TURN_TOOL,
]


def host_tools_list(
    *,
    enable_notes_tool: bool = True,
    enable_call_ai_tool: bool = False,
) -> List[Dict[str, Any]]:
    tools: List[Dict[str, Any]] = [
        ADVANCE_TOOL,
        HOST_READ_CHAPTER_TOOL,
        HOST_SEARCH_SCRIPT_TOOL,
        HOST_INSPECT_IMAGE_TOOL,
        SUGGEST_RELATION_BOARD_TOOL,
        WHISPER_PLAYER_TOOL,
    ]
    if enable_call_ai_tool:
        tools.append(CALL_AI_PLAYERS_TOOL)
    if enable_notes_tool:
        tools.append(NOTES_TOOL)
    return tools


# ==================== Shared Tool Execution Helpers ====================


def _extract_snippet(text: str, query: str, radius: int = 120) -> str:
    lower_text = text.lower()
    lower_query = query.lower()
    pos = lower_text.find(lower_query)
    if pos < 0:
        return ""
    start = max(0, pos - radius)
    end = min(len(text), pos + len(query) + radius)
    prefix = "..." if start > 0 else ""
    suffix = "..." if end < len(text) else ""
    return f"{prefix}{text[start:end].strip()}{suffix}"


def execute_host_read_chapter(args: Dict[str, Any], script: Any) -> Dict[str, Any]:
    raw_act = args.get("act")
    if isinstance(raw_act, bool) or not isinstance(raw_act, int):
        return {"ok": False, "error": "act 必须是整数"}
    max_act = int(getattr(script, "max_act", -1))
    if raw_act < 0 or raw_act > max_act:
        return {"ok": False, "error": f"章节号越界：有效范围为 0..{max_act}"}

    raw_pid = args.get("player_id")
    if raw_pid is None:
        content = script.host_text(raw_act)
        images: List[str] = []
        if hasattr(script, "host_image_entries"):
            for img_name, _path in script.host_image_entries(raw_act):
                images.append(f"主持人:{img_name}")
        if hasattr(script, "player_ids") and hasattr(script, "player_image_entries"):
            for pid in script.player_ids:
                for img_name, _path in script.player_image_entries(pid, raw_act):
                    images.append(f"玩家{pid}:{img_name}")
        return {
            "ok": True,
            "act": raw_act,
            "scope": "host",
            "content": content or "(本章主持人文本为空)",
            "images": images,
        }

    if isinstance(raw_pid, bool) or not isinstance(raw_pid, int):
        return {"ok": False, "error": "player_id 必须是整数"}
    if raw_pid not in getattr(script, "player_ids", []):
        return {"ok": False, "error": f"角色 {raw_pid} 不存在"}
    content = script.player_text(raw_pid, raw_act)
    images = (
        [name for name, _path in script.player_image_entries(raw_pid, raw_act)]
        if hasattr(script, "player_image_entries")
        else []
    )
    return {
        "ok": True,
        "act": raw_act,
        "scope": f"player{raw_pid}",
        "player_name": script.player_name_hint(raw_pid),
        "content": content or "(该角色本章文本为空)",
        "images": images,
    }


def execute_host_search_script(args: Dict[str, Any], script: Any) -> Dict[str, Any]:
    query = str(args.get("query") or "").strip()
    if not query:
        return {"ok": False, "error": "query 不能为空"}
    scope = str(args.get("scope") or "host").strip()
    if scope not in ("host", "all_players", "all"):
        return {"ok": False, "error": "scope 必须是 host、all_players 或 all"}
    raw_max = args.get("max_results", 8)
    try:
        max_results = max(1, min(20, int(raw_max)))
    except (TypeError, ValueError):
        max_results = 8

    matches: List[Dict[str, Any]] = []
    max_act = int(getattr(script, "max_act", -1))

    if scope in ("host", "all"):
        for act in range(0, max_act + 1):
            text = script.host_text(act)
            if not text:
                continue
            snippet = _extract_snippet(text, query)
            if snippet:
                matches.append({"scope": "host", "act": act, "snippet": snippet})
                if len(matches) >= max_results:
                    break

    if scope in ("all_players", "all") and len(matches) < max_results:
        for pid in getattr(script, "player_ids", []):
            for act in range(0, max_act + 1):
                text = script.player_text(pid, act)
                if not text:
                    continue
                snippet = _extract_snippet(text, query)
                if snippet:
                    matches.append(
                        {
                            "scope": f"player{pid}",
                            "player_name": script.player_name_hint(pid),
                            "act": act,
                            "snippet": snippet,
                        }
                    )
                    if len(matches) >= max_results:
                        break
            if len(matches) >= max_results:
                break

    return {
        "ok": True,
        "query": query,
        "scope": scope,
        "count": len(matches),
        "matches": matches,
    }


def _resolve_whitelisted_image(
    script: Any,
    act: int,
    image_name: str,
    player_id: Optional[int] = None,
) -> Optional[Tuple[int, str, str]]:
    """Return (owner_pid, canonical_name, abs_path) from ScriptBundle's image whitelist.

    ``owner_pid == 0`` denotes a host-handbook image under ``<script_root>/0/``.
    """
    target = str(image_name or "").strip()
    if not target:
        return None
    # 支持主持人传入 "主持人:5/host-12.png" 或 "玩家1:1.jpg" 格式
    if player_id is None and ":" in target:
        prefix, rest = target.split(":", 1)
        if prefix in ("主持人", "host", "0"):
            player_id = 0
            target = rest.strip()
        elif prefix.startswith("玩家") and prefix[2:].isdigit():
            player_id = int(prefix[2:])
            target = rest.strip()

    def _match_entries(entries: List[Tuple[str, str]], owner_pid: int) -> Optional[Tuple[int, str, str]]:
        for name, path in entries:
            if name == target or name.rsplit("/", 1)[-1] == target:
                return owner_pid, name, path
        return None

    # 主持人目录 0/ 优先匹配（当 player_id 为 None 或 0）
    if player_id in (None, 0) and hasattr(script, "host_image_entries"):
        hit = _match_entries(script.host_image_entries(act), 0)
        if hit is not None:
            return hit
        if player_id == 0:
            return None

    if not hasattr(script, "player_image_entries"):
        return None
    pids = [int(player_id)] if player_id is not None else list(getattr(script, "player_ids", []))
    for pid in pids:
        hit = _match_entries(script.player_image_entries(pid, act), pid)
        if hit is not None:
            return hit
    return None


def execute_inspect_image(
    args: Dict[str, Any],
    script: Any,
    *,
    config: Dict[str, Any],
    allowed_max_act: Optional[int] = None,
    fixed_player_id: Optional[int] = None,
) -> Tuple[Dict[str, Any], Optional[Dict[str, Any]]]:
    """Execute inspect_image and optionally return a multimodal user message to attach."""
    raw_act = args.get("act")
    if isinstance(raw_act, bool) or not isinstance(raw_act, int):
        return {"ok": False, "error": "act 必须是整数"}, None
    if raw_act < 0:
        return {"ok": False, "error": "act 不能为负数"}, None
    if allowed_max_act is not None and raw_act > int(allowed_max_act):
        return {"ok": False, "error": f"第 {raw_act} 章尚未解锁，无法查看图片"}, None

    image_name = str(args.get("image_name") or "").strip()
    if not image_name:
        return {"ok": False, "error": "image_name 不能为空"}, None

    if fixed_player_id is not None:
        pid_filter: Optional[int] = int(fixed_player_id)
    else:
        raw_pid = args.get("player_id")
        if raw_pid is not None and (isinstance(raw_pid, bool) or not isinstance(raw_pid, int)):
            return {"ok": False, "error": "player_id 必须是整数"}, None
        pid_filter = raw_pid

    resolved = _resolve_whitelisted_image(script, raw_act, image_name, pid_filter)
    if resolved is None:
        return {
            "ok": False,
            "error": f"第 {raw_act} 章未找到图片「{image_name}」",
        }, None

    owner_pid, canonical_name, path = resolved
    base_url = str(config.get("base_url") or "")
    model = str(config.get("model") or "")
    if not is_vision_supported(base_url, model):
        return {
            "ok": False,
            "vision_supported": False,
            "act": raw_act,
            "image_name": canonical_name,
            "error": "当前模型不支持视觉识别，已自动降级为纯文本模式（无法查看图片画面）",
        }, None

    try:
        data_url = encode_image_data_url(path)
    except Exception as exc:
        return {"ok": False, "error": f"图片读取失败：{exc}"}, None

    if fixed_player_id is None:
        owner_label = (
            "主持人手册"
            if owner_pid == 0
            else f"玩家{owner_pid}({script.player_name_hint(owner_pid)})"
        )
    else:
        owner_label = ""
    mm_msg = build_image_inspection_message(
        raw_act,
        canonical_name,
        data_url,
        owner_label=owner_label,
    )
    return {
        "ok": True,
        "act": raw_act,
        "player_id": owner_pid,
        "image_name": canonical_name,
        "vision_attached": True,
        "note": "图片已附在接下来的消息中，请直接观察作答。",
    }, mm_msg


def execute_suggest_relation_board(args: Dict[str, Any], state: Any) -> Dict[str, Any]:
    summary = str(args.get("summary") or "").strip()
    if not summary:
        return {"ok": False, "error": "summary 不能为空"}
    nodes = args.get("nodes") or []
    edges = args.get("edges") or []
    if not isinstance(nodes, list) or not isinstance(edges, list):
        return {"ok": False, "error": "nodes 和 edges 必须是数组"}
    if len(nodes) > 20 or len(edges) > 40:
        return {"ok": False, "error": "单次建议节点不超过 20 个、关系边不超过 40 条"}
    try:
        suggestion = state.add_relation_suggestion(
            summary=summary,
            nodes=[dict(n) for n in nodes if isinstance(n, dict)],
            edges=[dict(e) for e in edges if isinstance(e, dict)],
        )
    except ValueError as exc:
        return {"ok": False, "error": str(exc)}
    return {
        "ok": True,
        "suggestion_id": suggestion["id"],
        "status": suggestion["status"],
        "node_count": len(suggestion["nodes"]),
        "edge_count": len(suggestion["edges"]),
    }


def execute_whisper_player(
    args: Dict[str, Any],
    script: Any,
    state: Any,
) -> Dict[str, Any]:
    raw_pid = args.get("player_id")
    if isinstance(raw_pid, bool) or not isinstance(raw_pid, int):
        return {"ok": False, "error": "player_id 必须是整数"}
    if raw_pid not in getattr(script, "player_ids", []):
        return {"ok": False, "error": f"玩家 {raw_pid} 不在当前剧本中"}
    content = str(args.get("content") or "").strip()
    if not content:
        return {"ok": False, "error": "私聊内容不能为空"}
    msg = state.append_whisper(raw_pid, content)
    return {
        "ok": True,
        "player_id": raw_pid,
        "player_name": script.player_name_hint(raw_pid),
        "message_id": msg.message_id,
        "delivered": True,
    }


def execute_player_read_my_chapter(
    args: Dict[str, Any],
    script: Any,
    player_id: int,
    current_act: int,
) -> Dict[str, Any]:
    raw_act = args.get("act")
    if isinstance(raw_act, bool) or not isinstance(raw_act, int):
        return {"ok": False, "error": "act 必须是整数"}
    if raw_act < 0 or raw_act > int(current_act):
        return {
            "ok": False,
            "error": f"第 {raw_act} 章尚未解锁或不存在（当前最高可查第 {current_act} 章）",
        }
    content = script.player_text(player_id, raw_act)
    images = (
        [name for name, _path in script.player_image_entries(player_id, raw_act)]
        if hasattr(script, "player_image_entries")
        else []
    )
    return {
        "ok": True,
        "act": raw_act,
        "content": content or "(你在本章没有专属文本)",
        "images": images,
    }


def execute_player_notebook(
    args: Dict[str, Any],
    state: Any,
    player_id: int,
) -> Dict[str, Any]:
    command = str(args.get("command") or "").strip()
    if command == "view":
        content = state.get_ai_notebook(player_id)
        return {
            "ok": True,
            "content": content,
            "length": len(content),
            "max_chars": state.AI_NOTEBOOK_MAX_CHARS,
        }
    if command == "update":
        content = args.get("content")
        if not isinstance(content, str):
            return {"ok": False, "error": "content 必须是字符串"}
        try:
            saved = state.set_ai_notebook(player_id, content)
        except ValueError as exc:
            return {"ok": False, "error": str(exc)}
        return {
            "ok": True,
            "length": len(saved),
            "max_chars": state.AI_NOTEBOOK_MAX_CHARS,
        }
    return {"ok": False, "error": f"不支持的 command：{command}"}
