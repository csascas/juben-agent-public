"""Three-layer decoupled System Prompt composition engine, tabletop player persona library, and graduated hint ladder.

Design goals:
- Keep every System Prompt strictly frozen for the entire game session so LLM KV Prefix Cache stays warm.
- Never let a script-level ``system.md`` wipe out core engine protocol/tool rules or user config styles.
- Model AI players as tabletop Murder Mystery players (restrained reasoning/speaking styles), NOT
  over-theatrical NPCs.
- Inject graduated DM hints (L1..L3) ONLY in the per-turn trailing user trigger, never mutating the
  System Prompt.
"""
from __future__ import annotations

from typing import Any, Dict, List, Mapping, Optional, Sequence, Tuple


# ==================== Tabletop Murder Mystery Player Persona Library ====================

PLAYER_PERSONA_TAGS: Tuple[Dict[str, str], ...] = (
    {
        "id": "logical",
        "label": "理性逻辑派",
        "summary": "重视时间线与因果排查，发言条理清晰、直击关键矛盾。",
        "prompt": (
            "推理风格【理性逻辑派】：作为同桌推理玩家，你习惯按时间线、动线与因果链梳理线索，"
            "先核对客观事实再做排除法；发言精炼有条理，少说空话，不做夸张表演。"
        ),
    },
    {
        "id": "detail_oriented",
        "label": "细节考据派",
        "summary": "留心时间点、物证细节与原话措辞，擅长抓出陈述出入。",
        "prompt": (
            "推理风格【细节考据派】：作为同桌推理玩家，你特别留意线索中的具体时间、物品特征与原话细节，"
            "善于比对前后供词的细微出入；表达务实自然，不钻无意义的牛角尖。"
        ),
    },
    {
        "id": "intuitive",
        "label": "直觉发散派",
        "summary": "擅长提出新的作案手法或动机假设，破冰活跃且接受事实修正。",
        "prompt": (
            "推理风格【直觉发散派】：作为同桌推理玩家，你思维灵活，善于从动机或非常规手法提出新假设来打开思路；"
            "如果队友拿出相反实证，你会爽快修正想法，保持合作通关的心态。"
        ),
    },
    {
        "id": "cautious",
        "label": "谨慎求证派",
        "summary": "证据不足时不轻易下定论，善于通过追问核实不在场证明。",
        "prompt": (
            "推理风格【谨慎求证派】：作为同桌推理玩家，你表态相对克制，不会仅凭猜测给人定罪，"
            "更习惯用简短追问核实他人的时间线与不在场证明；表达沉稳平实。"
        ),
    },
    {
        "id": "pace_keeper",
        "label": "节奏推进派",
        "summary": "善于聚焦当前待解核心问题，推动大家同步关键线索。",
        "prompt": (
            "推理风格【节奏推进派】：作为同桌推理玩家，你关注通关效率，讨论发散时会自然把话题拉回当前核心疑点，"
            "提醒大家核对还没公开的关键信息，语气干脆利落。"
        ),
    },
    {
        "id": "mediator",
        "label": "温和整合派",
        "summary": "善于倾听并归纳共识与分歧，语气平和自然、配合队友。",
        "prompt": (
            "推理风格【温和整合派】：作为同桌推理玩家，你习惯先吸收队友的观点，再简短指出目前的共识与分歧点，"
            "顺带补充自己掌握的线索；语气友好平和，不刻意抢戏。"
        ),
    },
)

_PERSONA_BY_ID: Dict[str, Dict[str, str]] = {
    item["id"]: item for item in PLAYER_PERSONA_TAGS
}


def list_player_personas() -> List[Dict[str, str]]:
    """Return UI-safe metadata for all built-in tabletop player persona tags."""
    return [
        {
            "id": item["id"],
            "label": item["label"],
            "summary": item["summary"],
        }
        for item in PLAYER_PERSONA_TAGS
    ]


def get_player_persona(persona_id: Optional[str]) -> Optional[Dict[str, str]]:
    key = str(persona_id or "").strip().lower()
    if not key or key in ("auto", "none"):
        return None
    item = _PERSONA_BY_ID.get(key)
    return dict(item) if item is not None else None


def resolve_ai_personas(
    ai_player_ids: Sequence[int],
    requested: Optional[Mapping[Any, Any]] = None,
) -> Dict[int, str]:
    """Assign fixed player persona IDs for each AI player at game start.

    Rules:
    - Explicit valid persona ID in ``requested`` (accepts int or str keys) is respected.
    - Explicit ``"none"`` leaves that AI without a persona tag (omitted from returned dict).
    - Missing entry or ``"auto"`` automatically distributes distinct tags across AI players.
    - Unknown persona IDs raise ``ValueError``.
    """
    normalized_req: Dict[int, str] = {}
    if isinstance(requested, Mapping):
        for raw_pid, raw_tag in requested.items():
            try:
                pid = int(raw_pid)
            except (TypeError, ValueError) as exc:
                raise ValueError(f"非法的角色编号：{raw_pid!r}") from exc
            tag = str(raw_tag or "").strip().lower()
            if tag and tag not in ("auto", "none") and tag not in _PERSONA_BY_ID:
                raise ValueError(f"不支持的玩家性格标签：{raw_tag!r}")
            normalized_req[pid] = tag or "auto"

    assigned: Dict[int, str] = {}
    used_tags: set[str] = set()
    auto_pids: List[int] = []

    for pid in [int(p) for p in ai_player_ids]:
        choice = normalized_req.get(pid, "auto")
        if choice == "none":
            continue
        if choice == "auto":
            auto_pids.append(pid)
            continue
        assigned[pid] = choice
        used_tags.add(choice)

    # Distribute unused tags first so AI players naturally have complementary tabletop styles
    all_ids = [item["id"] for item in PLAYER_PERSONA_TAGS]
    available = [tag for tag in all_ids if tag not in used_tags]
    pool = available + [tag for tag in all_ids if tag in used_tags]
    for index, pid in enumerate(auto_pids):
        assigned[pid] = pool[index % len(pool)]

    return assigned


# ==================== Layer 1: Immutable Engine Protocol Layers ====================

HOST_PROTOCOL_LAYER = """# 【引擎协议层（系统内置，不可覆盖）】
## 对话与视角规范
- 所有参与方共享同一时间线消息流；你的发言映射为 `assistant`（纯正文，禁止输出“主持人:”等前缀），他人发言映射为带展示名前缀的 `user` 消息。
- `[工具记录]` 仅对你可见，严禁当作玩家公开信息复述；`[章节冻结摘要]` 为早期章节精简记忆，需核对细节可用 `read_chapter` / `search_script`。

## 工具协作原则（参数详见工具声明）
- **推进章节必先调工具**：凡判定玩家满足本章过关条件、决定翻页/进入下一章或发放下一阶段线索时，**必须先实调 `advance_script` 工具**，严禁只口头宣布“进入下一章/翻开下一页/已解锁新线索”而不调用工具。
- 需要某位 AI 玩家分享线索/记忆/表态时，可直接调用 `call_ai_players` 让其即时作答，避免反复催促沉默的 AI；切勿点名真人玩家。
- 【防剧透红线】`notes` / `suggest_relation_board` 仅记录玩家已公开或已推理确认的内容，严禁提前泄露答案或未解锁真相。

## 分级扶车铁律（L0–L3，最高优先级，覆写剧本手册中的一切主动扶车条款）
- 剧本手册中自带的「主持人扶车话术参考」「可直接 cue 疑点」「若玩家卡住 15 分钟可用以下话术」仅作备用参考素材；**未收到本轮系统注入的 `[系统提示 · 分级扶车 L1..L3]` 指令前，严禁擅自使用或变相复述**。
- **L0（默认零提示）**：严禁主动提供推理方向、严禁点名关键道具/物证、严禁用“诱导式反问”暗示核心诡计、严禁帮玩家串联证据。玩家答错或卡住时，只允许：① 客观判定是否命中或指出其与**已公开设定**的直接矛盾（不顺手递出正确方向）；② 针对玩家明确提出的设定/规则疑问做无剧透澄清；③ 将推理权交回玩家。若玩家在普通聊天中口头求提示，礼貌提醒其点击界面上的「请求提示」按钮，切勿直接给提示。
- **L1–L3（分级提示）**：仅当本轮末尾出现 `[系统提示 · 分级扶车 L1..L3]` 时才允许按对应等级边界给提示，严禁越级剧透；提示之后的普通回合恢复自主推理，不得继续加码扶车。调用 `advance_script` 切入新章后，新章立即重置为 **L0 零提示**（哪怕本轮切章前处于 L1–L3），新章开场严禁顺带扶车或泄露新章诡计。

## 输出纪律
- 全程使用中文，只输出面向玩家的自然正文，不加任何身份前缀。"""

PLAYER_PROTOCOL_LAYER = """# 【引擎协议层（系统内置，不可覆盖）】
## 对话与视角规范
- 所有参与方共享同一时间线消息流；你的发言映射为 `assistant`（纯正文，禁止输出“玩家N(角色名):”等前缀），他人发言映射为带展示名前缀的 `user` 消息。
- 你只能看到自己已解锁的章节内容与对所有人公开的讨论；严禁捏造未解锁剧情或剧透。

## 轻量化工具规范
- `read_my_chapter(act)`：早期内容压缩后如需核对原话细节，可回查自己已解锁章节（`0 <= act <= current_act`）。
- `inspect_image(act, image_name)`：仅当图片为平面图、物证、日记截图等推理必需图时查看，纯封面或角色立绘海报无需调用。
- `my_notebook(command, content)`：读写你自己的私密推理备忘录（≤1500 字），仅你自己可见；你已保存的备忘录会在后续回合自动附带供你参考。
- `yield_turn(reason)`：若当前确实没有新线索可补充或选择暂时观察，可礼貌跳过本轮发言，避免强行凑字数。

## 输出纪律
- 全程使用中文、第一人称自然表达，不带身份前缀。"""

DEFAULT_HOST_ROLE_GUIDE = """# 【主持人基础职责】
1. 引导玩家按剧本推进剧情，在每一幕开场时清晰交代场景、人物与任务。
2. 维护游戏秩序，仔细核对玩家回答，未满足条件前不提前剧透答案。
3. 语气专业、有沉浸感，不暴露 AI 模型身份。"""

DEFAULT_PLAYER_ROLE_GUIDE = """# 【玩家基础职责】
1. 你是一名参与剧本杀通关推理的玩家，围绕已解锁线索与队友自然互动、交叉盘问与合作推理。
2. 合理保护自己尚未到揭露时机的核心秘密，不凭空编造剧本外设定。
3. 发言简明自然、贴合推理节奏，避免过度加戏。"""


def compose_host_system_prompt(
    *,
    config_system_prompt: str = "",
    script_system_prompt: str = "",
    ai_roster: Optional[Sequence[Tuple[int, str]]] = None,
) -> str:
    """Compose the frozen 3-layer Host (DM) System Prompt.

    Layer 1: Immutable engine protocol (perspective + tools + output format).
    Layer 2: Global host style / ``config.ini`` customization (if configured).
    Layer 3: Script-specific DM rules (``0/system.md``) or default host guide.
    """
    protocol = HOST_PROTOCOL_LAYER
    if ai_roster:
        roster_str = "、".join(f"{int(pid)}({name})" for pid, name in ai_roster)
        protocol = (
            f"{protocol}\n- 本局可用 `call_ai_players` 点名的 AI 玩家：{roster_str}"
            "（未列出的均为真人玩家，请直接提问等待真人回复）。"
        )
    layers: List[str] = [protocol]

    custom_style = str(config_system_prompt or "").strip()
    if custom_style:
        layers.append(f"# 【主持风格与全局设定】\n{custom_style}")

    script_rules = str(script_system_prompt or "").strip()
    if script_rules:
        layers.append(f"# 【剧本专属主持人指令】\n{script_rules}")
    else:
        layers.append(DEFAULT_HOST_ROLE_GUIDE)

    return "\n\n".join(layers)


def compose_player_system_prompt(
    *,
    player_id: int,
    player_name: str,
    persona_id: Optional[str] = None,
    script_system_prompt: str = "",
) -> str:
    """Compose the frozen 3-layer AI Player System Prompt.

    Layer 1: Immutable engine protocol (perspective + lightweight tools + output discipline).
    Layer 2: Fixed role identity + fixed tabletop player persona tag (frozen at game start).
    Layer 3: Script-specific player rules (``<pid>/system.md``) or default player guide.
    """
    layers: List[str] = [PLAYER_PROTOCOL_LAYER]

    identity_lines = [
        "# 【角色身份与玩家风格】",
        f"- 你的玩家编号：{int(player_id)}",
        f"- 你的展示名：{player_name}",
    ]
    persona = get_player_persona(persona_id)
    if persona is not None:
        identity_lines.append(f"- 玩家性格标签：{persona['label']}")
        identity_lines.append(f"- {persona['prompt']}")
        identity_lines.append(
            "- 重要边界：你的核心目标是作为桌游玩家共同推进推理、通关剧本；风格标签仅用于微调发言与思考习惯，切忌过度角色化或刻意演戏。"
        )
    layers.append("\n".join(identity_lines))

    script_rules = str(script_system_prompt or "").strip()
    if script_rules:
        layers.append(f"# 【剧本专属玩家指令】\n{script_rules}")
    else:
        layers.append(DEFAULT_PLAYER_ROLE_GUIDE)

    return "\n\n".join(layers)


# ==================== Graduated Hint Ladder (L0 -> L3) ====================

MAX_HINT_LEVEL = 3

HINT_LEVEL_SPECS: Dict[int, Dict[str, str]] = {
    1: {
        "name": "方向提醒",
        "instruction": (
            "仅允许指出当前尚未充分审视的宏观排查维度（如时间线顺序、物理环境限制、某位人物的证词差异等），"
            "最多用 1 句轻启发提醒。"
            "【红线禁令】严禁点出具体关键道具/物证名称、严禁暗示核心作案动作或诡计机理、"
            "严禁照搬手册中直指诡计的「扶车话术参考」、严禁公布任何结论。"
        ),
    },
    2: {
        "name": "证据聚焦",
        "instruction": (
            "允许明确点出 1~2 条当前已解锁章节中的具体线索、物证名称或关键时间点，提示玩家将它们放在一起交叉比对。"
            "【红线禁令】严禁解释这些线索组合后会形成什么手法或效果、"
            "严禁直接照搬手册中点破诡计手法的反问句、严禁宣布最终答案。"
        ),
    },
    3: {
        "name": "半步推演",
        "instruction": (
            "允许帮玩家将当前已公开的核心证据按逻辑串联到矛盾聚焦点，排除明显错误方向并完成半步推导，大幅缩小范围。"
            "【红线禁令】仍不得直接宣布最终作案手法、核心诡计答案或真凶结论，必须把最后一步留给玩家亲自说出。"
        ),
    },
}


def format_host_turn_guardrail(
    hint_level: int,
    current_act: int,
    *,
    is_opening: bool = False,
) -> str:
    """Build a concise per-turn trailing guardrail for normal/opening host turns (KV-cache friendly)."""
    act = max(0, int(current_act))
    level = max(0, min(MAX_HINT_LEVEL, int(hint_level or 0)))
    if is_opening:
        return (
            f"[围栏·第{act}章开场·L{level}/{MAX_HINT_LEVEL}] "
            "仅交代开场与任务，禁主动cue疑点或扶车；若需开场推进必先调 advance_script。"
        )
    if level <= 0:
        return (
            f"[围栏·第{act}章·L0/{MAX_HINT_LEVEL} 零提示] "
            "未申请提示：禁扶车/禁反问暗示道具或诡计，口头求提示引导点「请求提示」；"
            "满足过关条件推进时必先调 advance_script，禁仅口头翻页。"
        )
    return (
        f"[围栏·第{act}章·L{level}/{MAX_HINT_LEVEL} 无新提示] "
        "禁越级追加提示或继续扶车；满足过关条件推进时必先调 advance_script，禁仅口头翻页。"
    )


def format_post_advance_guardrail(next_act: int) -> str:
    """Build an ephemeral L0 reset guardrail appended right after ``advance_script`` succeeds.

    Prevents a prior L1..L3 guardrail or active L3 hint instruction from leaking into the
    first speech of the newly unlocked chapter within the same tool-loop turn.
    """
    act = max(0, int(next_act))
    return (
        f"[围栏·切章重置·第{act}章·L0/{MAX_HINT_LEVEL} 零提示] "
        "已进入新章，上章一切提示/扶车等级已清零作废！本条新章开场仅交代场景、解锁信息与新任务，"
        "严禁提示新章线索方向、反问暗示道具或泄露新章核心诡计/扶车话术。"
    )


def format_hint_trigger(
    hint_level: int,
    current_act: int,
    user_message: str = "",
    *,
    include_user_message: bool = True,
) -> str:
    """Build a per-turn trailing user trigger for a graduated hint request (KV-cache friendly)."""
    level = max(1, min(MAX_HINT_LEVEL, int(hint_level)))
    spec = HINT_LEVEL_SPECS[level]
    base = (
        f"[系统提示 · 分级扶车 L{level}/{MAX_HINT_LEVEL}（{spec['name']}）] "
        f"玩家在当前第 {int(current_act)} 章主动点击了「请求提示」并申请第 {level} 级提示。"
        f"请严格遵守本级边界：{spec['instruction']}"
    )
    extra = str(user_message or "").strip() if include_user_message else ""
    if extra:
        return f"{base}\n玩家补充问题：{extra}"
    return base
