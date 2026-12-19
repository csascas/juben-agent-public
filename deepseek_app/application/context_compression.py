"""上下文压缩（context compaction）的独立基础模块。

本模块只提供「纯数据 + 纯函数」，刻意不依赖 FastAPI、OpenAI 客户端或具体会话
状态，方便后续在 HostAgent / AIPlayerAgent / GameService 里接入「按 actor 独立
压缩」的逻辑，也方便单独做单元测试。

设计要点（与后续接入约定一致）：
- 每个 actor（主持人 / 每个 AI 玩家）各自维护一份压缩结果，互不共享。
- 压缩时**不修改**原始上下文，只在消息末尾追加压缩提示词，再整体交给 LLM。
- LLM 返回的摘要被拼回成：``system`` 原文 + ``[历史压缩摘要]`` + 最近若干章节
  的原始上下文（线索与对话原封不动）。
- 压缩前的完整上下文通过 :class:`ContextCompactionCheckpoint` 存一份，仅保留
  「最近一次未压缩」的快照，供恢复/回滚使用。
"""

from __future__ import annotations

import copy
import json
import re
import time
from dataclasses import dataclass, field
from typing import Any, Dict, List, Mapping, Sequence, Tuple


__all__ = [
    "CONTEXT_HOST_COMPRESSION_PROMPT",
    "CONTEXT_PLAYER_COMPRESSION_PROMPT",
    "CHAPTER_DIGEST_HOST_PROMPT",
    "CHAPTER_DIGEST_PLAYER_PROMPT",
    "CONTEXT_COMPRESSION_PROMPT_MISSING",
    "SUMMARY_MESSAGE_PREFIX",
    "CHAPTER_DIGEST_PREFIX",
    "DEFAULT_RECENT_ACT_SPAN",
    "COMPRESSION_MAX_TOKENS_CAP",
    "CHAPTER_DIGEST_MIN_CHARS",
    "CHAPTER_DIGEST_MAX_CHARS",
    "ContextCompactionCheckpoint",
    "TokenCalibrationTracker",
    "estimate_message_tokens",
    "summary_message",
    "chapter_digest_message",
    "extract_summary_from_choice",
    "compression_prompt_for",
    "incremental_compression_prompt_for",
    "parse_incremental_compaction_output",
    "digest_prompt_for",
    "is_host_actor",
    "actor_display_name",
    "describe_actors",
    "compaction_notice",
    "build_checkpoint",
]


# ==================== 压缩提示词 ====================

# 说明：
# 这两个常量是**独立**的压缩指令。调用方把它们作为最后一条 ``user`` 消息追加到
# 现有上下文尾部（原始上下文不改动），再整体发给 LLM。提示词只描述「如何总结」，
# 不含任何历史内容，因此既不破坏前缀缓存，也不需要调用方拼接历史。
#
# 两个提示词都要求结构化输出，固定六个小节；如某小节无信息则写「无」，保证下游
# 解析稳定。主持人版可用全局剧情；AI 玩家版只能基于当前 actor 可见的上下文。

CONTEXT_HOST_COMPRESSION_PROMPT = """你是剧本杀主持人(主持人/DM)的对话历史压缩器。请把已经过对话压缩成一份结构化摘要,供后续回合继续主持使用。

要求:
1. 只依据提供的上下文归纳,不要编造未出现过的剧情、线索或角色动机。
2. 主持人视角可以覆盖全局剧情,包括已解锁章节、章节推进的关键原因与玩家的推理进展。
3. 严格按下面七个小节输出,小节标题必须保留;若某小节确实没有信息,写「无」,不要省略标题。
   - 游戏进度:当前章节、整体推进程度、章节推进的关键原因与过关要点。
   - 确认时间线/不在场证明:已确认的关键时间节点、案发顺序与各角色不在场证明。
   - 确认事实/公开线索:已经确认且对全体玩家公开的线索、物证与事实。
   - 人物关系/互动:角色之间的关系变化、动机推断、结盟、争执、互相怀疑等互动。
   - 未解决问题:仍未解答的谜题、待验证的推理、矛盾点与需要玩家继续调查的方向。
   - 角色承诺/连续性约束:各角色明确说过的承诺、立场、主张,用于后续保持一致。
   - 不确定信息:玩家提出但尚未证实、可能错误或彼此矛盾的说法。
4. 使用简体中文,条目化,尽量简短,不复述原文,不输出额外解释或代码块。

本轮仅做历史压缩，严禁调用任何工具，请直接输出摘要正文。"""


CONTEXT_PLAYER_COMPRESSION_PROMPT = """你是剧本杀中某个 AI 玩家「自己」的对话历史压缩器。请把已经过对话压缩成一份结构化摘要,供该角色后续继续扮演时使用。

要求:
1. 只依据当前 actor 可见的上下文归纳(以「我」的发言为 assistant,他人发言为带前缀的 user)。
2. 严禁补写你看不到的秘密、剧本内幕或其他角色的隐藏信息;拿不准的信息一律归入「不确定信息」。
3. 全文站在「我」这个角色的视角陈述,并区分「我所说的」与「我听说的」。
4. 严格按下面七个小节输出,小节标题必须保留;若某小节确实没有信息,写「无」,不要省略标题。
   - 游戏进度:我目前已知的章节进度与剧情走向。
   - 确认时间线/不在场证明:我亲历或已核实的关键时间点与不在场证明。
   - 确认事实/公开线索:我亲眼所见或被公开告知的线索与事实。
   - 人物关系/互动:我与他人、以及他人之间的互动与关系变化。
   - 未解决问题:我尚未弄清、需要继续追问或调查的问题与矛盾点。
   - 角色承诺/连续性约束:我说过的承诺、立场、主张,以及我已知他人对我的承诺,用于后续保持一致。
   - 隐藏秘密/不确定信息:我尚未暴露的核心秘密边界与当前暴露程度,以及我听到但尚未证实的说法。
5. 使用简体中文,条目化,尽量简短,不复述原文,不输出额外解释或代码块。

本轮仅做历史压缩，严禁调用任何工具，请直接输出摘要正文。"""


CHAPTER_DIGEST_HOST_PROMPT = """你是剧本杀主持人(DM)的单章冻结归档器。请仅针对「第 {act} 章」的剧情与讨论内容生成一份详实、不可变的单章冻结摘要，供后续章节长期引用（如后续需查阅原文细节，可通过 read_chapter 工具回查）。

严格按以下要点条目化输出（无则写「无」），尽量保留关键时间点、人名、物证、数字与伏笔原话细节：
- 本章推进与过关要点
- 关键时间线、物证与确认线索
- 人物关系变化与玩家推理进展
- 遗留未解问题与潜在伏笔

使用简体中文，控制在 350-450 字，严禁调用任何工具，直接输出摘要正文。"""


CHAPTER_DIGEST_PLAYER_PROMPT = """你是剧本杀中某个 AI 玩家「自己」的单章冻结归档器。请仅依据当前角色在「第 {act} 章」可见的剧本与讨论，生成一份详实、不可变的单章记忆摘要（如后续需查阅原文细节，可通过 read_my_chapter 工具回查）。

要求：严禁编造或泄漏看不到的他人秘密，区分「我看到的」与「我听说的」，尽量保留关键时间点、人名、物证与原话细节。
严格按以下要点条目化输出（无则写「无」）：
- 本章关键经历、时间线与不在场证明
- 本章已知线索、物证与他人口供
- 我的对外表态、承诺与秘密暴露情况
- 仍待追查的疑点与伏笔

使用简体中文，控制在 350-450 字，严禁调用任何工具，直接输出摘要正文。"""


# 压缩提示词缺失（例如尚未在配置里填好、被显式清空）时使用的错误码。
# 调用方（API 层）应把它作为明确错误返回给前端，而不是静默跳过压缩。
CONTEXT_COMPRESSION_PROMPT_MISSING = "context_compression_prompt_missing"

# 摘要消息固定前缀，保证下游可以稳定识别「这一条不是角色发言」。
SUMMARY_MESSAGE_PREFIX = "[历史压缩摘要]"
CHAPTER_DIGEST_PREFIX = "[章节冻结摘要]"

# 压缩后为每个 actor 保留的「最近章节数」默认值：最近 3 章的线索与对话原样保留。
# 实际窗口大小由前端通过 API 自定义传入，这里只作为缺省参考值。
DEFAULT_RECENT_ACT_SPAN = 3

# 批量增量 L2 分章压缩的输出 token 硬上限（允许覆盖数十章详实摘要而不截断）
COMPRESSION_MAX_TOKENS_CAP = 65536
CHAPTER_DIGEST_MIN_CHARS = 350
CHAPTER_DIGEST_MAX_CHARS = 450


# ==================== 提示词选择 ====================


def is_host_actor(actor: str) -> bool:
    """判断 actor 是否为主持人。"""
    return isinstance(actor, str) and actor.strip() == "host"


def compression_prompt_for(actor: str) -> str:
    """按 actor 返回对应的结构化压缩提示词。

    主持人返回 :data:`CONTEXT_HOST_COMPRESSION_PROMPT`，其余（AI 玩家）返回
    :data:`CONTEXT_PLAYER_COMPRESSION_PROMPT`。提示词为空时抛出带有
    :data:`CONTEXT_COMPRESSION_PROMPT_MISSING` 错误码的 :class:`ValueError`。
    """
    prompt = (
        CONTEXT_HOST_COMPRESSION_PROMPT
        if is_host_actor(actor)
        else CONTEXT_PLAYER_COMPRESSION_PROMPT
    )
    if not isinstance(prompt, str) or not prompt.strip():
        raise ValueError(CONTEXT_COMPRESSION_PROMPT_MISSING)
    return prompt


def digest_prompt_for(actor: str, act: int) -> str:
    """按 actor 返回单章冻结摘要（L2）提示词。"""
    template = (
        CHAPTER_DIGEST_HOST_PROMPT
        if is_host_actor(actor)
        else CHAPTER_DIGEST_PLAYER_PROMPT
    )
    return template.format(act=int(act))


def incremental_compression_prompt_for(
    actor: str,
    pending_acts: Sequence[int],
) -> str:
    """构造「单次满缓存调用」的增量分章 L2 冻结 + 跨章主线状态压缩提示词。

    - 若 ``pending_acts`` 为空（例如前 3 章内触发压缩，无旧章可冻结），直接退回
      :func:`compression_prompt_for` 走单条 L3 全局摘要。
    - 始终先调用 :func:`compression_prompt_for` 校验配置完整性。
    """
    base_prompt = compression_prompt_for(actor)
    acts = sorted({int(a) for a in (pending_acts or []) if isinstance(a, int) and not isinstance(a, bool) and a >= 0})
    if not acts:
        return base_prompt

    acts_label = "、".join(f"第 {a} 章" for a in acts)
    example_blocks = "\n".join(
        f"=== CHAPTER {a} ===\n（第 {a} 章详实冻结摘要，{CHAPTER_DIGEST_MIN_CHARS}-{CHAPTER_DIGEST_MAX_CHARS} 字）"
        for a in acts[:2]
    )
    if len(acts) > 2:
        example_blocks += f"\n...（按同样标记依次覆盖全部待冻结章节，直至第 {acts[-1]} 章）"

    if is_host_actor(actor):
        role_desc = "剧本杀主持人(DM)"
        perspective_rules = (
            "1. 主持人视角覆盖全局剧情，只依据上下文归纳，严禁编造未出现过的剧情、线索或动机。\n"
            "2. 每章摘要必须详实（350-450 字），保留：推进与过关要点、精确时间线与不在场证明、关键物证/数字/原话细节、人物关系变化、玩家推理进展及潜在伏笔（后续需查原文可调 read_chapter）。"
        )
        global_fields = (
            "- 游戏进度: 当前所处章节、整体推进程度与后续待推进主线。\n"
            "- 人物关系/互动: 跨章持续演变的结盟、争执、动机推断与核心矛盾。\n"
            "- 未解决问题: 仍未解答的谜题、待验证推理与需要玩家继续调查的方向。\n"
            "- 角色承诺/连续性约束: 各角色明确说过的承诺、立场与主张。\n"
            "- 不确定信息: 玩家提出但尚未证实或彼此矛盾的说法。"
        )
    else:
        role_desc = "剧本杀 AI 玩家「自己」"
        perspective_rules = (
            "1. 严格站在「我」的视角归纳（assistant 为我所说，user 为他人所说），严禁补写看不到的他人秘密；区分「我亲历/所见」与「我听说」。\n"
            "2. 每章摘要必须详实（350-450 字），保留：我亲历的精确时间线与不在场证明、已知线索/物证/关键原话细节、他人口供、我的对外表态与秘密暴露边界、以及仍待追查的疑点（后续需查原文可调 read_my_chapter）。"
        )
        global_fields = (
            "- 游戏进度: 我目前已知的章节进度与剧情走向。\n"
            "- 人物关系/互动: 我与他人及他人之间跨章演变的互动与怀疑关系。\n"
            "- 未解决问题: 我尚未弄清、需要继续追问或调查的问题与矛盾点。\n"
            "- 角色承诺/连续性约束: 我说过的承诺/立场，以及他人对我的承诺。\n"
            "- 隐藏秘密/不确定信息: 我尚未暴露的核心秘密边界、当前暴露程度，以及听到但未证实的说法。"
        )

    return (
        f"你是{role_desc}的增量分章记忆归档与压缩器。\n"
        f"请一次完成两件事：\n"
        f"（一）为以下尚未冻结的旧章节逐章生成不可变的单章冻结摘要（L2），共 {len(acts)} 章：{acts_label}；\n"
        f"（二）生成一份精炼的跨章主线状态摘要，供后续回合延续推理。\n\n"
        f"写作要求：\n"
        f"{perspective_rules}\n"
        f"3. 严禁漏掉任何一章（必须覆盖全部 {len(acts)} 个指定章节编号）；若某章仅含简短过场，请如实写明该章过场要点与状态。\n"
        f"4. 使用简体中文，条目化表达，不要输出多余寒暄，不要用 Markdown 代码块包裹。\n\n"
        f"输出格式（严格使用以下独立分隔行标记，便于系统解析）：\n"
        f"{example_blocks}\n"
        f"=== GLOBAL_STATE ===\n"
        f"{global_fields}\n\n"
        f"本轮仅做历史归档与压缩，严禁调用任何工具，请严格按上述分隔标记直接输出正文。"
    )


# ==================== 增量分章压缩高鲁棒解析器 ====================

_FENCED_BLOCK_RE = re.compile(
    r"^\s*```[a-zA-Z0-9_-]*\s*\n(.*?)\n```\s*$",
    re.DOTALL,
)

# 独立标题行识别（支持 === CHAPTER N === / === 第N章 === / ### 第N章 / 【第N章】 / **第N章** / [第N章冻结摘要] 等变体）
_CHAPTER_HEADER_PATTERNS = (
    re.compile(
        r"^\s*={2,}\s*(?:CHAPTER|ACT|章|第)\s*(\d+)\s*(?:章(?:冻结摘要|摘要)?)?\s*={2,}\s*$",
        re.IGNORECASE,
    ),
    re.compile(
        r"^\s*={2,}\s*第\s*(\d+)\s*章(?:[^=\n]{0,24})?\s*={2,}\s*$",
    ),
    re.compile(
        r"^\s*#{1,4}\s*(?:(?:CHAPTER|ACT)\s*(\d+)|第\s*(\d+)\s*章)(?:[\s:：·\-—|（(].*)?$",
        re.IGNORECASE,
    ),
    re.compile(
        r"^\s*(?:\*\*|__)?\s*(?:【|\[)?\s*(?:章节冻结摘要\s*[:：]?\s*)?(?:(?:CHAPTER|ACT)\s*(\d+)|第\s*(\d+)\s*章)\s*(?:冻结摘要|摘要)?\s*(?:】|\])?\s*(?:\*\*|__)?\s*[:：]?\s*$",
        re.IGNORECASE,
    ),
)

_GLOBAL_HEADER_PATTERNS = (
    re.compile(
        r"^\s*={2,}\s*(?:GLOBAL[_\s-]*STATE|跨章主线状态|全局状态|全局摘要|主线状态)\s*={2,}\s*$",
        re.IGNORECASE,
    ),
    re.compile(
        r"^\s*#{1,4}\s*(?:GLOBAL[_\s-]*STATE|跨章主线状态|全局状态|全局摘要|主线状态)(?:[\s:：·\-—（(].*)?$",
        re.IGNORECASE,
    ),
    re.compile(
        r"^\s*(?:\*\*|__)?\s*(?:【|\[)?\s*(?:GLOBAL[_\s-]*STATE|跨章主线状态|全局状态|全局摘要|主线状态)\s*(?:】|\])?\s*(?:\*\*|__)?\s*[:：]?\s*$",
        re.IGNORECASE,
    ),
)

_MIN_CHAPTER_DIGEST_CHARS = 8


def _strip_outer_fence(text: str) -> str:
    cleaned = str(text or "").strip()
    m = _FENCED_BLOCK_RE.match(cleaned)
    if m:
        return m.group(1).strip()
    return cleaned


def _match_chapter_header(line: str, expected_set: set[int]) -> int | None:
    for pat in _CHAPTER_HEADER_PATTERNS:
        m = pat.match(line)
        if not m:
            continue
        for grp in m.groups():
            if grp is not None and grp.isdigit():
                act = int(grp)
                if act in expected_set:
                    return act
    return None


def _is_global_header(line: str) -> bool:
    return any(pat.match(line) for pat in _GLOBAL_HEADER_PATTERNS)


def _try_parse_incremental_json(
    text: str,
    expected_acts: List[int],
) -> Tuple[Dict[int, str], str, bool]:
    """容错解析模型意外输出的 JSON 结构（如 {"chapters": {"0": "..."}, "global_state": "..."}）。"""
    stripped = text.strip()
    if not (stripped.startswith("{") and stripped.endswith("}")):
        return {}, "", False
    try:
        data = json.loads(stripped)
    except (ValueError, TypeError):
        return {}, "", False
    if not isinstance(data, Mapping):
        return {}, "", False

    expected_set = set(expected_acts)
    raw_chapters = data.get("chapters")
    if not isinstance(raw_chapters, Mapping):
        raw_chapters = data.get("chapter_digests")
    if not isinstance(raw_chapters, Mapping):
        raw_chapters = data

    parsed: Dict[int, str] = {}
    for k, v in raw_chapters.items():
        ks = str(k).strip()
        act_match = re.search(r"(\d+)", ks)
        if not act_match:
            continue
        act = int(act_match.group(1))
        if act not in expected_set:
            continue
        if isinstance(v, str) and len(v.strip()) >= _MIN_CHAPTER_DIGEST_CHARS:
            parsed[act] = v.strip()

    if set(parsed.keys()) != expected_set:
        return {}, "", False

    raw_global = (
        data.get("global_state")
        or data.get("global_summary")
        or data.get("summary")
        or ""
    )
    if isinstance(raw_global, Mapping):
        global_text = "\n".join(f"- {k}: {v}" for k, v in raw_global.items())
    else:
        global_text = str(raw_global or "").strip()
    return parsed, global_text, True


def parse_incremental_compaction_output(
    raw_text: str,
    expected_acts: Sequence[int],
) -> Tuple[Dict[int, str], str, bool]:
    """高鲁棒解析增量分章 L2+L3 输出。

    返回 ``(chapter_digests_by_act, global_state_text, parsed_ok)``：
    - 仅当 ``expected_acts`` 中的全部章节均被成功提取出有效非空摘要时，``parsed_ok`` 才为 ``True``；
    - 任何解析失败或漏章情况均返回 ``({}, raw_text.strip(), False)``，由调用方无缝回退为单条 L3 摘要。
    """
    cleaned = _strip_outer_fence(raw_text)
    acts = sorted(
        {
            int(a)
            for a in (expected_acts or [])
            if isinstance(a, int) and not isinstance(a, bool) and a >= 0
        }
    )
    if not cleaned or not acts:
        return {}, cleaned, False

    # 1) 优先尝试 JSON 容错解析（防止模型自动输出 JSON 对象）
    j_chapters, j_global, j_ok = _try_parse_incremental_json(cleaned, acts)
    if j_ok:
        return j_chapters, j_global, True

    # 2) 按独立标题行切分各章节块与 GLOBAL_STATE 块
    expected_set = set(acts)
    sections: Dict[int, List[str]] = {}
    global_lines: List[str] = []
    current_mode: str = "preamble"  # "preamble" | "chapter" | "global"
    current_act: int | None = None

    for line in cleaned.splitlines():
        matched_act = _match_chapter_header(line, expected_set)
        if matched_act is not None:
            current_mode = "chapter"
            current_act = matched_act
            sections.setdefault(matched_act, [])
            continue
        if _is_global_header(line):
            current_mode = "global"
            current_act = None
            continue
        if current_mode == "chapter" and current_act is not None:
            sections[current_act].append(line)
        elif current_mode == "global":
            global_lines.append(line)

    parsed_chapters: Dict[int, str] = {}
    for act in acts:
        body = "\n".join(sections.get(act) or []).strip()
        if len(body) >= _MIN_CHAPTER_DIGEST_CHARS:
            parsed_chapters[act] = body

    if len(parsed_chapters) != len(acts):
        return {}, cleaned, False

    global_text = "\n".join(global_lines).strip()
    return parsed_chapters, global_text, True

# ==================== 系统提示文案 ====================

# 压缩/恢复成功后写回 ``discuss_messages`` 的 ``role="system"`` 消息。
# 历史构造（``history.build_actor_history``、房间快照）都跳过 system 角色，
# 因此这条提示只用于界面展示，不会进入任何 actor 的真实上下文。


def actor_display_name(actor: str, script: Any = None) -> str:
    """把 ``host`` / ``player3`` 这类 actor 标识翻译成界面展示名。"""
    text = str(actor or "").strip()
    if text == "host":
        return "主持人"
    if text.startswith("player") and text[len("player"):].isdigit():
        pid = int(text[len("player"):])
        name = ""
        if script is not None:
            try:
                name = str(script.player_name_hint(pid) or "").strip()
            except Exception:  # noqa: BLE001 - 剧本缺角色名时退回编号
                name = ""
        return f"玩家{pid}({name})" if name else f"玩家{pid}"
    return text or "未知角色"


def describe_actors(actors: Sequence[str], script: Any = None) -> str:
    """把 actor 列表拼成「主持人、玩家3(林小雨)」这样的可读字符串。"""
    names = [actor_display_name(actor, script) for actor in actors]
    return "、".join(name for name in names if name)


def compaction_notice(
    actors: Sequence[str],
    *,
    restored: bool = False,
    automatic: bool = False,
    recent_act_span: int = DEFAULT_RECENT_ACT_SPAN,
    script: Any = None,
) -> str:
    """生成一条压缩（或恢复）完成后的系统提示；无 actor 时返回空串。"""
    described = describe_actors(actors, script)
    if not described:
        return ""
    if restored:
        return f"已恢复压缩前的完整上下文：{described}。"
    span = max(1, int(recent_act_span))
    prefix = "上下文已超过自动压缩阈值，已自动压缩" if automatic else "已压缩上下文"
    return (
        f"{prefix}：{described}。"
        f"最近 {span} 章的线索与对话保持原样，更早的对话已折叠为结构化摘要。"
    )


# ==================== token 估算 ====================

# 每条消息的固定开销（role、分隔符等）。数值是经验值，仅用于「是否触发压缩」的
# 阈值判断，不追求与真实分词完全一致。
_MESSAGE_OVERHEAD_TOKENS = 4


def _is_wide_char(ch: str) -> bool:
    """判断是否为「一字约一 token」的表意/全角字符。"""
    code = ord(ch)
    return (
        0x3000 <= code <= 0x303F      # CJK 标点
        or 0x3040 <= code <= 0x30FF   # 日文假名
        or 0x3400 <= code <= 0x4DBF   # CJK 扩展 A
        or 0x4E00 <= code <= 0x9FFF   # CJK 基本区
        or 0xAC00 <= code <= 0xD7AF   # 韩文音节
        or 0xF900 <= code <= 0xFAFF   # CJK 兼容表意文字
        or 0xFF00 <= code <= 0xFFEF   # 全角字符
    )


def _estimate_text_tokens(text: str) -> int:
    """对单段文本做确定性 token 估算，兼容中英文。"""
    if not text:
        return 0
    wide = 0
    narrow = 0
    for ch in text:
        if _is_wide_char(ch):
            wide += 1
        else:
            narrow += 1
    # 表意/全角字符约 1 字 1 token；英文、数字、空白约 4 字符 1 token。
    # 这样不需要 tiktoken，但对中英文混合文本足够稳定、可复现。
    return wide + (narrow + 3) // 4


def _estimate_tool_calls_tokens(tool_calls: Any) -> int:
    """估算 assistant.tool_calls 中函数名与参数的 token 量。"""
    if isinstance(tool_calls, (str, bytes)) or not isinstance(
        tool_calls, Sequence
    ):
        return 0
    total = 0
    for call in tool_calls:
        if not isinstance(call, Mapping):
            continue
        function = call.get("function")
        if not isinstance(function, Mapping):
            continue
        total += _estimate_text_tokens(str(function.get("name") or ""))
        total += _estimate_text_tokens(str(function.get("arguments") or ""))
    return total


_IMAGE_TOKEN_ESTIMATE = 256


def _estimate_content_tokens(content: Any) -> int:
    """估算文本或多模态 content list 的 token 量。"""
    if isinstance(content, str):
        return _estimate_text_tokens(content)
    if isinstance(content, Sequence) and not isinstance(content, (bytes, bytearray)):
        total = 0
        for part in content:
            if not isinstance(part, Mapping):
                continue
            ptype = str(part.get("type") or "")
            if ptype == "text":
                total += _estimate_text_tokens(str(part.get("text") or ""))
            elif ptype == "image_url":
                total += _IMAGE_TOKEN_ESTIMATE
        return total
    return _estimate_text_tokens(str(content or ""))


def _estimate_tools_schema_tokens(tools: Any) -> int:
    """估算请求中附带的 tools JSON schema token 开销。"""
    if isinstance(tools, (str, bytes)) or not isinstance(tools, Sequence):
        return 0
    total = 0
    for tool in tools:
        if not isinstance(tool, Mapping):
            continue
        fn = tool.get("function")
        if not isinstance(fn, Mapping):
            continue
        total += 12
        total += _estimate_text_tokens(str(fn.get("name") or ""))
        total += _estimate_text_tokens(str(fn.get("description") or ""))
        params = fn.get("parameters")
        if params is not None:
            total += _estimate_text_tokens(str(params))
    return total


def estimate_message_tokens(
    messages: list[dict],
    tools: Any = None,
    *,
    calibration_ratio: float = 1.0,
) -> int:
    """估算一组 OpenAI 格式消息（含多模态与可选 tools schema）的总 token 数。

    支持传入由真实 ``usage.prompt_tokens`` 滑动校准的 ``calibration_ratio``
    （范围自动钳制在 ``[0.6, 1.8]``）。
    """
    if not messages and not tools:
        return 0
    total = 0
    for message in (messages or []):
        if not isinstance(message, Mapping):
            continue
        total += _MESSAGE_OVERHEAD_TOKENS
        total += _estimate_content_tokens(message.get("content"))
        role = message.get("role")
        if role:
            total += _estimate_text_tokens(str(role))
        total += _estimate_tool_calls_tokens(message.get("tool_calls"))
    total += _estimate_tools_schema_tokens(tools)
    ratio = max(0.6, min(1.8, float(calibration_ratio or 1.0)))
    if ratio == 1.0:
        return total
    return max(0, int(round(total * ratio)))


class TokenCalibrationTracker:
    """按真实 usage.prompt_tokens 滑动校准本地估算系数，范围钳制在 [0.6, 1.8]。"""

    MIN_RATIO = 0.6
    MAX_RATIO = 1.8

    def __init__(self, alpha: float = 0.35) -> None:
        self._alpha = float(alpha)
        self._ratios: Dict[str, float] = {}

    def ratio_for(self, actor: str) -> float:
        return self._ratios.get(str(actor), 1.0)

    def observe(self, actor: str, estimated_tokens: int, actual_prompt_tokens: int) -> float:
        if estimated_tokens <= 0 or actual_prompt_tokens <= 0:
            return self.ratio_for(actor)
        sample = max(
            self.MIN_RATIO,
            min(self.MAX_RATIO, float(actual_prompt_tokens) / float(estimated_tokens)),
        )
        key = str(actor)
        prev = self._ratios.get(key)
        if prev is None:
            updated = sample
        else:
            updated = (1.0 - self._alpha) * prev + self._alpha * sample
        updated = max(self.MIN_RATIO, min(self.MAX_RATIO, updated))
        self._ratios[key] = updated
        return updated


def chapter_digest_message(act: int, digest: str) -> dict:
    """构造单章冻结摘要消息（L2 温记忆）。"""
    if not isinstance(digest, str) or not digest.strip():
        raise ValueError("章节冻结摘要不能为空")
    return {
        "role": "user",
        "content": f"{CHAPTER_DIGEST_PREFIX} 第 {int(act)} 章\n{digest.strip()}",
    }


# ==================== 摘要消息与响应解析 ====================


def summary_message(summary: str) -> dict:
    """构造压缩摘要消息：``role="user"``，内容以固定前缀开头。"""
    if not isinstance(summary, str) or not summary.strip():
        raise ValueError("压缩摘要不能为空")
    return {
        "role": "user",
        "content": f"{SUMMARY_MESSAGE_PREFIX}\n{summary.strip()}",
    }


def _read_choice_content(choice: Any) -> Any:
    """用 duck typing 从 ``choice.message.content`` 读取内容。"""
    if choice is None:
        return None
    message = getattr(choice, "message", None)
    if message is not None:
        return getattr(message, "content", None)
    if isinstance(choice, Mapping):
        mapping_message = choice.get("message")
        if isinstance(mapping_message, Mapping):
            return mapping_message.get("content")
    return None


def extract_summary_from_choice(choice: Any) -> str:
    """从 OpenAI 响应 ``choice.message.content`` 提取非空摘要。

    只做 duck typing，不依赖 openai SDK 类型；兼容对象与 dict 两种形态。
    内容为空或缺失时抛出 :class:`ValueError`。
    """
    content = _read_choice_content(choice)
    if not isinstance(content, str) or not content.strip():
        raise ValueError("压缩响应缺少有效的摘要内容(content 为空)")
    return content.strip()


# ==================== 压缩检查点 ====================


def _coerce_str(value: Any, default: str = "") -> str:
    if value is None:
        return default
    if isinstance(value, str):
        return value
    return str(value)


def _coerce_int(value: Any, default: int = 0) -> int:
    if isinstance(value, bool):
        return default
    if isinstance(value, int):
        return value
    if isinstance(value, float) and value.is_integer():
        return int(value)
    if isinstance(value, str):
        try:
            return int(value.strip())
        except ValueError:
            return default
    return default


def _coerce_float(value: Any, default: float = 0.0) -> float:
    if isinstance(value, bool):
        return default
    if isinstance(value, (int, float)):
        return float(value)
    if isinstance(value, str):
        try:
            return float(value.strip())
        except ValueError:
            return default
    return default


def _normalize_message_list(value: Any) -> List[Dict[str, Any]]:
    """把消息列表归一化为 JSON 友好结构，逐条深拷贝，丢弃非法项。"""
    if not isinstance(value, (list, tuple)):
        return []
    result: List[Dict[str, Any]] = []
    for item in value:
        if isinstance(item, Mapping):
            result.append(copy.deepcopy(dict(item)))
    return result


def _normalize_chapter_anchors(value: Any) -> List[List[Any]]:
    """把章节锚点归一化为 ``[[anchor_idx, chapter_msg], ...]``（JSON 友好）。

    与 ``serialize_game_state`` 里 ``[list(t) for t in anchors]`` 的格式保持一致，
    可直接写进现有 snapshot。
    """
    if not isinstance(value, (list, tuple)):
        return []
    result: List[List[Any]] = []
    for item in value:
        if isinstance(item, (str, bytes)):
            continue
        if not isinstance(item, (list, tuple)) or len(item) != 2:
            continue
        anchor, chapter = item
        if not isinstance(chapter, Mapping):
            continue
        result.append([_coerce_int(anchor, -1), copy.deepcopy(dict(chapter))])
    return result


def _normalize_act_list(value: Any) -> List[int]:
    """把章节编号列表归一化为去重升序的非负整数列表。"""
    if isinstance(value, (str, bytes)) or not isinstance(value, (list, tuple, set)):
        return []
    result = set()
    for item in value:
        if isinstance(item, bool):
            continue
        act = _coerce_int(item, -1)
        if act >= 0:
            result.add(act)
    return sorted(result)


@dataclass
class ContextCompactionCheckpoint:
    """一次压缩操作留下的检查点，仅保留「最近一次未压缩上下文」。

    字段都是 JSON/pickle 友好的基础结构，其中列表字段在
    :meth:`to_dict` / :meth:`from_dict` 中都会深拷贝，保证调用方与检查点之间
    相互隔离。

    - ``frozen_acts``: 当前压缩视图最前端挂载的不可变 L2 章节冻结摘要编号列表。
    - ``added_frozen_acts``: 历次压缩期间新写入 ``GameState.chapter_digests`` 的章节编号，
      用于 ``/undocompact`` 无损撤销，避免误删用户手动归档的章节摘要。
    - ``recent_context``: 压缩后仍原样保留的最近上下文（actor 视角消息列表）。
    - ``previous_full_context``: 压缩前的完整 actor 视角上下文，用于恢复/回滚。
    - ``previous_chapter_anchors``: 压缩前的章节锚点，格式见
      :func:`_normalize_chapter_anchors`。
    """

    actor: str = ""
    summary: str = ""
    summarized_raw_message_count: int = 0
    last_injected_act: int = -1
    recent_start_act: int = -1
    recent_context: List[Dict[str, Any]] = field(default_factory=list)
    previous_full_context: List[Dict[str, Any]] = field(default_factory=list)
    previous_raw_message_count: int = 0
    previous_last_injected_act: int = -1
    previous_chapter_anchors: List[List[Any]] = field(default_factory=list)
    frozen_acts: List[int] = field(default_factory=list)
    added_frozen_acts: List[int] = field(default_factory=list)
    created_at: float = 0.0

    def to_dict(self) -> Dict[str, Any]:
        """返回可直接 JSON 序列化的字典（对列表字段做深拷贝）。"""
        return {
            "actor": _coerce_str(self.actor),
            "summary": _coerce_str(self.summary),
            "summarized_raw_message_count": _coerce_int(
                self.summarized_raw_message_count
            ),
            "last_injected_act": _coerce_int(self.last_injected_act, -1),
            "recent_start_act": _coerce_int(self.recent_start_act, -1),
            "recent_context": copy.deepcopy(list(self.recent_context)),
            "previous_full_context": copy.deepcopy(
                list(self.previous_full_context)
            ),
            "previous_raw_message_count": _coerce_int(
                self.previous_raw_message_count
            ),
            "previous_last_injected_act": _coerce_int(
                self.previous_last_injected_act, -1
            ),
            "previous_chapter_anchors": copy.deepcopy(
                list(self.previous_chapter_anchors)
            ),
            "frozen_acts": _normalize_act_list(self.frozen_acts),
            "added_frozen_acts": _normalize_act_list(self.added_frozen_acts),
            "created_at": _coerce_float(self.created_at),
        }

    @classmethod
    def from_dict(cls, data: Mapping[str, Any]) -> "ContextCompactionCheckpoint":
        """从字典还原检查点。

        旧版本/缺字段时使用合理默认值；传入非 mapping 结构时抛出明确的
        :class:`ValueError`。所有列表字段都会深拷贝。
        """
        if not isinstance(data, Mapping):
            raise ValueError(
                "ContextCompactionCheckpoint.from_dict 需要 mapping 数据"
            )
        return cls(
            actor=_coerce_str(data.get("actor")),
            summary=_coerce_str(data.get("summary")),
            summarized_raw_message_count=_coerce_int(
                data.get("summarized_raw_message_count")
            ),
            last_injected_act=_coerce_int(
                data.get("last_injected_act"), -1
            ),
            recent_start_act=_coerce_int(
                data.get("recent_start_act"), -1
            ),
            recent_context=_normalize_message_list(
                data.get("recent_context")
            ),
            previous_full_context=_normalize_message_list(
                data.get("previous_full_context")
            ),
            previous_raw_message_count=_coerce_int(
                data.get("previous_raw_message_count")
            ),
            previous_last_injected_act=_coerce_int(
                data.get("previous_last_injected_act"), -1
            ),
            previous_chapter_anchors=_normalize_chapter_anchors(
                data.get("previous_chapter_anchors")
            ),
            frozen_acts=_normalize_act_list(data.get("frozen_acts")),
            added_frozen_acts=_normalize_act_list(
                data.get("added_frozen_acts")
            ),
            created_at=_coerce_float(data.get("created_at")),
        )


def build_checkpoint(
    actor: str,
    summary: str,
    *,
    summarized_raw_message_count: int,
    last_injected_act: int,
    recent_start_act: int,
    recent_context: Sequence[Mapping[str, Any]],
    previous_full_context: Sequence[Mapping[str, Any]],
    previous_raw_message_count: int,
    previous_last_injected_act: int,
    previous_chapter_anchors: Sequence[Any],
    frozen_acts: Sequence[int] = (),
    added_frozen_acts: Sequence[int] = (),
    created_at: float | None = None,
) -> ContextCompactionCheckpoint:
    """构造检查点的便捷函数；所有列表入参都会被深拷贝。"""
    return ContextCompactionCheckpoint(
        actor=_coerce_str(actor),
        summary=_coerce_str(summary),
        summarized_raw_message_count=_coerce_int(
            summarized_raw_message_count
        ),
        last_injected_act=_coerce_int(last_injected_act, -1),
        recent_start_act=_coerce_int(recent_start_act, -1),
        recent_context=_normalize_message_list(list(recent_context)),
        previous_full_context=_normalize_message_list(
            list(previous_full_context)
        ),
        previous_raw_message_count=_coerce_int(
            previous_raw_message_count
        ),
        previous_last_injected_act=_coerce_int(
            previous_last_injected_act, -1
        ),
        previous_chapter_anchors=_normalize_chapter_anchors(
            list(previous_chapter_anchors)
        ),
        frozen_acts=_normalize_act_list(list(frozen_acts)),
        added_frozen_acts=_normalize_act_list(list(added_frozen_acts)),
        created_at=(
            time.time() if created_at is None else _coerce_float(created_at)
        ),
    )
