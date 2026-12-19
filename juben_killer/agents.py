"""剧本杀 Agents：主持人 + AI 玩家，统一走 OpenAI 客户端。

主持人 Agent 支持流式输出：
- 第一阶段用 stream=True + tools，正文到达即实时转发，同时合并 tool_calls 分片
- 若有工具调用，工具结果回填后，第二阶段继续用流式产出最终台词
- 若接口不支持 stream + tools，且尚未输出正文，则降级到非流式工具检查
这样玩家在剧本杀模式下也能看到逐字打字效果。
"""
import json
import re
import threading
import time
from typing import Any, Callable, Dict, List, Optional, Tuple

from openai import OpenAI

from .game_state import ChatMessage, GameState
from .juben_loader import ScriptBundle
from .multimodal import (
    has_multimodal_images,
    is_vision_rejection_error,
    mark_vision_supported,
    strip_multimodal_images,
)
from .notes import NOTES_TOOL, NoteToolSession, execute_note_tool
from .prompt_engine import (
    MAX_HINT_LEVEL,
    compose_host_system_prompt,
    compose_player_system_prompt,
    format_post_advance_guardrail,
)
from .tools import (
    ADVANCE_TOOL,
    PLAYER_TOOLS,
    execute_host_read_chapter,
    execute_host_search_script,
    execute_inspect_image,
    execute_player_notebook,
    execute_player_read_my_chapter,
    execute_suggest_relation_board,
    execute_whisper_player,
    host_tools_list,
)

from deepseek_app.api_log import (
    normalize_usage,
    record_request, record_response_chunk, record_response_done,
    record_tool_followup,
)
from deepseek_app.llm import adapt_chat_kwargs, create_chat_completion
from deepseek_app.application.context_compression import estimate_message_tokens
from deepseek_app.application.history import (
    coalesce_user_messages,
    format_actor_chapter_message,
)


# ==================== system 提示词模板 ====================

HOST_BASE_SYSTEM = """你是剧本杀的主持人(也称 DM)。
你的职责:
1. 引导玩家按剧本推进剧情,在每一幕开场时清晰交代场景、人物、时间
2. 维护游戏秩序,在玩家偏离剧情或讨论混乱时温柔引导回来
3. 仔细听取玩家发言,只有当玩家**准确无误**地回答出当前章节中的关键信息时,才能调用 advance_script 工具推进剧本
4. 用中文,语气专业且有沉浸感,不要暴露你是 AI 模型
5. 严禁在玩家尚未准确回答之前主动推进剧本
# 对话结构说明
## 数据源
所有 agent（主持人 / 玩家 N）共享**同一份**聊天流 `discuss_messages`，按真实时间顺序排列。每条记录形如 `{role, content}`：
- `role`: `"host"` / `"player1"` / `"player2"` / `"player3"` / `"system"`
- `content`: 纯文本
## 视角映射（actor 视角规则）
调用方把自己视为"我"：
- 数据源 `role == 我` → history 里映射成 `assistant`
- 数据源 `role != 我` → history 里映射成 `user`
- `role == "system"` → 跳过，不进 history
## content 前缀
- 自己的发言映射成 `assistant`，content 保持纯正文，不加任何说话人前缀
- 他人的发言映射成 `user`，content 会自动加说话人展示名前缀：
- `host` → `主持人: ...`
- `player1/2/3` → `玩家N(角色名): ...`
- `system` → 跳过
## 触发语
每次调用流式接口时，history 末尾追加一条 `user` 消息提醒"现在轮到你发言"，例：
- AI玩家：`现在轮到你(玩家N「名字」)发言。请根据当前剧情与所有玩家(包括主持人和真人玩家)的发言,自然地说一段话。`
触发语**不进数据源**，仅当次调用有效。
## 关键约束
1. **严格按时间顺序**：history 顺序就是数据源里消息的写入顺序，不做任何重排
2. **自己说过的话不重复**：同一句发言在数据源里只有一条，视角切换只决定它映射成 assistant 还是 user
3. **他人 = user**：主持人、其他 AI 玩家、真人玩家对你来说都是 `user`
## player2 视角 history 示例
数据源：`host开场 → player2自我介绍 → player3自我介绍 → player1真人说"你怎么看" → host回应`
player2 收到的 history（不含 system）：
```python
[
  {"role": "user",      "content": "主持人: 【主持人开场】..."},
  {"role": "assistant", "content": "我是苏晚,..."},   # 我之前说的，不带身份前缀
  {"role": "user",      "content": "玩家3(陈恪): 我是陈恪,..."},
  {"role": "user",      "content": "玩家1(陆青): 你怎么看"},
  {"role": "user",      "content": "主持人: 三位都已介绍完毕,..."},
 # 末尾追加触发语:
  {"role": "user",      "content": "现在轮到你(玩家2「苏晚」)发言。..."},
]
```
# 输出格式（必须遵守）
1. 只输出**正文**，不要带任何"主持人:"/"玩家N(名字):"等身份前缀，身份由系统自动注入。
2. 保持第一人称、简短自然**不要加戏**，语言简练，每次发言不超过 200 字
"""

PLAYER_BASE_SYSTEM = """
你是剧本杀中的 AI 玩家。
你的职责:
1. 严格根据剧本与当前进度扮演你的角色
2. 用第一人称发言,语气贴合角色性格
3. 不要泄露剧本中尚未解锁的内容,也不要凭空捏造剧本里没有的信息
4. 不要主动暴露你内心最深的秘密,除非剧情已自然发展到那一步
5. 与真人玩家和其他 AI 玩家正常互动、辩论、合作
# 对话结构说明
## 数据源
所有 agent（主持人 / 玩家 N）共享**同一份**聊天流 `discuss_messages`，按真实时间顺序排列。每条记录形如 `{role, content}`：
- `role`: `"host"` / `"player1"` / `"player2"` / `"player3"` / `"system"`
- `content`: 纯文本
## 视角映射（actor 视角规则）
调用方把自己视为"我"：
- 数据源 `role == 我` → history 里映射成 `assistant`
- 数据源 `role != 我` → history 里映射成 `user`
- `role == "system"` → 跳过，不进 history
## content 前缀
- 自己的发言映射成 `assistant`，content 保持纯正文，不加任何说话人前缀
- 他人的发言映射成 `user`，content 会自动加说话人展示名前缀：
- `host` → `主持人: ...`
- `player1/2/3` → `玩家N(角色名): ...`
- `system` → 跳过
## 触发语
每次调用流式接口时，history 末尾追加一条 `user` 消息提醒"现在轮到你发言"，例：
- AI玩家：`现在轮到你(玩家N「名字」)发言。请根据当前剧情与所有玩家(包括主持人和真人玩家)的发言,自然地说一段话。`
触发语**不进数据源**，仅当次调用有效。
## 关键约束
1. **严格按时间顺序**：history 顺序就是数据源里消息的写入顺序，不做任何重排
2. **自己说过的话不重复**：同一句发言在数据源里只有一条，视角切换只决定它映射成 assistant 还是 user
3. **他人 = user**：主持人、其他 AI 玩家、真人玩家对你来说都是 `user`
## player2 视角 history 示例
数据源：`host开场 → player2自我介绍 → player3自我介绍 → player1真人说"你怎么看" → host回应`
player2 收到的 history（不含 system）：
```python
[
  {"role": "user",      "content": "主持人: 【主持人开场】..."},
  {"role": "assistant", "content": "我是苏晚,..."},   # 我之前说的，不带身份前缀
  {"role": "user",      "content": "玩家3(陈恪): 我是陈恪,..."},
  {"role": "user",      "content": "玩家1(陆青): 你怎么看"},
  {"role": "user",      "content": "主持人: 三位都已介绍完毕,..."},
 # 末尾追加触发语:
  {"role": "user",      "content": "现在轮到你(玩家2「苏晚」)发言。..."},
]
```
# 输出格式（必须遵守）
1. 只输出**正文**，不要带任何"主持人:"/"玩家N(名字):"等身份前缀，身份由系统自动注入。
2. 保持第一人称、简短自然**不要加戏**，语言简练，每次发言不超过 200 字
"""


# ==================== 新章节注入辅助 ====================

def _format_chapter_injection(act: int, content: str):
    """构造一条 user 角色的章节注入消息。无内容时返回 None。"""
    if not content or not content.strip():
        return None
    return {
        "role": "user",
        "content": (
            f"[系统提示] 剧本已推进到第 {act} 章。新解锁章节内容如下,请据此继续扮演:\n\n"
            f"{content.strip()}"
        ),
    }




# ==================== 讨论快照辅助 ====================

def _discuss_fingerprint(msgs) -> tuple:
    """用 (长度, 首条 content 前 32 字, 末条 content 前 32 字) 判等。"""
    if not msgs:
        return (0, "", "")
    first = (msgs[0].content or "")[:32]
    last = (msgs[-1].content or "")[:32]
    return (len(msgs), first, last)


HOST_TOOL_MAX_ROUNDS = 6
PLAYER_TOOL_MAX_ROUNDS = 2
EMPTY_UPSTREAM_MAX_RETRIES = 1
_EMPTY_UPSTREAM_BACKOFF_S = 0.8
_NOTE_MUTATING_COMMANDS = {"create", "str_replace", "delete"}
_TOOL_CAP_CONVERGE_PROMPT = (
    "（系统提示：本回合工具查询配额已用尽，严禁再次调用工具或输出任何 "
    "<tool_call>、function 等工具调用标签，请直接用自然语言完成本回合发言。）"
)
_RAW_TOOL_CALL_RE = re.compile(
    r"<tool_call\b[^>]*>.*?(?:</tool_call>|$)",
    re.DOTALL | re.IGNORECASE,
)
_NO_ADVANCE_SENTINEL = "[NO_ADVANCE]"
_NO_ADVANCE_RE = re.compile(r"\s*\[NO_ADVANCE\]\s*", re.IGNORECASE)
_MISSED_ADVANCE_CHECK_PROMPT = (
    "[系统校验] 上条回复似乎在口头宣布翻页/推进章节，但尚未调用 `advance_script`（玩家端仍停留在第 {act} 章）。\n"
    "- 若确需推进至第 {next_act} 章：请立即调用 `advance_script`，拿到新章后再简短补充任务（勿重复前文）。\n"
    "- 若不推进：勿调工具，直接只回复 `{sentinel}`（不会发给玩家）。"
)
_CN_NUM_MAP = {
    "零": 0,
    "〇": 0,
    "一": 1,
    "二": 2,
    "两": 2,
    "三": 3,
    "四": 4,
    "五": 5,
    "六": 6,
    "七": 7,
    "八": 8,
    "九": 9,
}
_VERBAL_ADVANCE_NEGATION_RE = re.compile(
    r"(?:请勿|不要|切勿|勿翻|禁止翻|未经主持人|暂不|先不|暂时不|暂时无法|还不能|不能推进|无法推进|"
    r"不会推进|尚未|还没到|未到|留到|留待|稍后再|之后再|答对.{0,8}后|正确.{0,8}后|解开.{0,8}后|"
    r"推理出.{0,8}后|推导出.{0,8}后|完成后再|结束.{0,6}后再|确认后再|准备好了再|等待.{0,8}再|"
    r"如果.{0,12}才|只有.{0,12}才|才能推进|才可推进|才能进入|才可进入|"
    r"是否.{0,8}(?:进入|推进|翻开|翻页)|要不要.{0,8}(?:进入|推进|翻开|翻页)|"
    r"准备好.{0,10}(?:进入|推进|翻开|开始)|(?:进入|推进|翻开|开启|翻页).{0,8}(?:吗|呢)\s*[？?]?$)"
)
_VERBAL_ADVANCE_RELATIVE_RE = re.compile(
    r"(?:(?:进入|推进至|推进到|翻到|翻至|翻开|开启|解锁)[^，。！？；\n]{0,6}(?:下一[章幕页]|新章节)"
    r"|(?:请大家|请各位|请|现在可以|可以)翻页(?:了|继续)?"
    r"|(?:下一[章幕]|新章节|新线索)[^，。！？；\n]{0,4}已(?:解锁|开启|发放))"
)
_VERBAL_ADVANCE_EXPLICIT_ACT_RE = re.compile(
    r"(?:(?:进入|推进至|推进到|翻到|翻至|翻开|开启|解锁|请(?:大家|各位)?阅读)"
    r"[^，。！？；\n]{0,5}第\s*([0-9]+|[一二三四五六七八九十零〇两]+)\s*[章幕]"
    r"|第\s*([0-9]+|[一二三四五六七八九十零〇两]+)\s*[章幕][^，。！？；\n]{0,4}已(?:解锁|开启))"
)
_VERBAL_ADVANCE_DISTRIBUTE_RE = re.compile(
    r"(?:现在|接下来|下面|正式|已为|为大家|给大家|给各位)"
    r"[^，。！？；\n]{0,6}"
    r"(?:发放|分发|派发|解锁)"
    r"[^，。！？；\n]{0,6}"
    r"(?:下一[章幕轮]?[的]?(?:剧本|线索)|新[的一]?[章幕轮批]?线索|案件报告册?)"
)


def _parse_cn_or_int(raw: str) -> Optional[int]:
    text = str(raw or "").strip()
    if not text:
        return None
    if text.isdigit():
        return int(text)
    if text == "十":
        return 10
    if "十" in text:
        parts = text.split("十", 1)
        tens = 1 if not parts[0] else _CN_NUM_MAP.get(parts[0])
        ones = 0 if not parts[1] else _CN_NUM_MAP.get(parts[1])
        if tens is None or ones is None:
            return None
        return tens * 10 + ones
    if len(text) == 1 and text in _CN_NUM_MAP:
        return _CN_NUM_MAP[text]
    return None


def _strip_no_advance_marker(text: str) -> str:
    cleaned = _NO_ADVANCE_RE.sub("", str(text or ""))
    return cleaned.strip()


def _looks_like_verbal_advance_without_tool(
    reply: str,
    current_act: int,
    max_act: Optional[int],
) -> bool:
    """Detect high-confidence verbal chapter-advance announcements emitted without calling advance_script."""
    text = str(reply or "").strip()
    if not text:
        return False
    if max_act is not None and int(current_act) >= int(max_act):
        return False
    if "advance_script" in text or _contains_raw_tool_call_xml(text):
        return True
    for sentence in re.split(r"[。！？!?;\n]+", text):
        seg = sentence.strip()
        if not seg:
            continue
        if _VERBAL_ADVANCE_NEGATION_RE.search(seg):
            continue
        if _VERBAL_ADVANCE_RELATIVE_RE.search(seg):
            return True
        if _VERBAL_ADVANCE_DISTRIBUTE_RE.search(seg):
            return True
        for match in _VERBAL_ADVANCE_EXPLICIT_ACT_RE.finditer(seg):
            raw_num = match.group(1) or match.group(2)
            target_act = _parse_cn_or_int(raw_num)
            if target_act is not None and target_act > int(current_act):
                if max_act is None or target_act <= int(max_act):
                    return True
    return False


def _is_retryable_empty_upstream_error(exc: Exception) -> bool:
    """Detect transient empty-stream upstream glitches safe to retry before any token is emitted."""
    text = str(exc or "").lower()
    return (
        "empty response from upstream" in text
        or "zero output tokens" in text
    )


def _contains_raw_tool_call_xml(text: str) -> bool:
    return bool(_RAW_TOOL_CALL_RE.search(str(text or "")))


def _strip_raw_tool_call_xml(text: str) -> str:
    cleaned = _RAW_TOOL_CALL_RE.sub("", str(text or ""))
    return cleaned.strip()


def _should_fallback_tool_choice_none(exc: Exception) -> bool:
    raw_status = getattr(exc, "status_code", None)
    try:
        http_status = int(raw_status) if raw_status is not None else None
    except (TypeError, ValueError):
        http_status = None
    if http_status in (401, 402, 403, 408, 429):
        return False
    text = str(exc or "").lower()
    if any(k in text for k in ("tool_choice", "invalid", "unsupported", "bad request", "400")):
        return True
    return http_status == 400


def _create_convergence_call(
    client: Any,
    kw_with_tools: Dict[str, Any],
    kw_no_tools: Dict[str, Any],
    config: Dict[str, Any],
) -> Tuple[Any, bool, Dict[str, Any]]:
    """Prefer ``tool_choice='none'`` with tools retained (preserves KV cache); fallback to no-tools."""
    if kw_with_tools.get("tools"):
        try_kw = dict(kw_with_tools)
        try_kw["tool_choice"] = "none"
        try:
            resp, degraded = _create_with_vision_fallback(client, try_kw, config)
            return resp, degraded, try_kw
        except Exception as exc:
            if not _should_fallback_tool_choice_none(exc):
                raise
    resp, degraded = _create_with_vision_fallback(client, kw_no_tools, config)
    return resp, degraded, kw_no_tools


def _create_with_vision_fallback(
    client: Any,
    kw: Dict[str, Any],
    config: Dict[str, Any],
) -> Tuple[Any, bool]:
    """Call OpenAI chat completions with provider dialect adaptation and vision fallback.

    Returns ``(response_or_stream, degraded_flag)``.
    """
    try:
        return create_chat_completion(client, kw, config=config), False
    except Exception as exc:
        msgs = kw.get("messages") or []
        if has_multimodal_images(msgs) and is_vision_rejection_error(exc):
            mark_vision_supported(
                str(config.get("base_url") or ""),
                str(config.get("model") or ""),
                False,
            )
            degraded_kw = dict(kw)
            degraded_kw["messages"] = strip_multimodal_images(msgs)
            return create_chat_completion(client, degraded_kw, config=config), True
        raise


def _prompt_tokens_from_usage(usage: Any) -> int:
    """从供应商 usage 提取总 prompt tokens，失败时返回 0。"""
    normalized = normalize_usage(usage)
    if not normalized:
        return 0
    return int(normalized.get("input_tokens") or 0) + int(
        normalized.get("cache_input_tokens") or 0
    )


def _should_fallback_stream_to_non_stream(exc: Exception) -> bool:
    """仅当错误疑似「不支持流式工具调用」时才降级非流式，避免对限流/鉴权/网络错盲目重放。"""
    raw_status = getattr(exc, "status_code", None)
    try:
        http_status = int(raw_status) if raw_status is not None else None
    except (TypeError, ValueError):
        http_status = None
    if http_status in (401, 402, 403, 408, 429):
        return False
    if http_status is not None and http_status >= 500 and http_status != 501:
        return False
    type_name = type(exc).__name__.lower()
    text = str(exc).lower()
    if any(
        marker in type_name or marker in text
        for marker in (
            "timeout",
            "timed out",
            "connection",
            "ratelimit",
            "rate limit",
            "auth",
            "insufficient",
            "quota",
            "balance",
        )
    ):
        return False
    return True


def _apply_chapter_anchors(
    msgs: List[Dict[str, Any]],
    anchors: List[Tuple[int, Dict[str, Any]]],
    history_len: int,
) -> List[Dict[str, Any]]:
    """按锚点将章节插入 msgs，保证超界锚点被安全钳制到 history 末尾而不静默丢失。"""
    if not anchors:
        return msgs
    if len(msgs) < 1 + history_len:
        result = list(msgs)
        for _, chap in anchors:
            result.append(chap)
        return result
    sys_msg = msgs[0]
    history_part = msgs[1:1 + history_len]
    trailing = msgs[1 + history_len:]
    anchor_map: Dict[int, List[Dict[str, Any]]] = {}
    for a_idx, chap in anchors:
        clamped = max(0, min(int(a_idx), history_len))
        anchor_map.setdefault(clamped, []).append(chap)
    new_history: List[Dict[str, Any]] = []
    for i, m in enumerate(history_part):
        new_history.append(m)
        for chap in anchor_map.get(i + 1, []):
            new_history.append(chap)
    pre = list(anchor_map.get(0, []))
    return [sys_msg] + pre + new_history + list(trailing)


# ==================== 主持人 Agent ====================

class HostAgent:
    """剧本杀主持人 Agent。负责推进剧本、引导玩家。"""

    def __init__(self, client: OpenAI, config: Dict[str, Any], script: ScriptBundle,
                 state: GameState,
                 on_advance: Optional[Callable[[str], None]] = None,  # 签名: 主持人通知中要展示的 reason
                 on_notes_changed: Optional[Callable[[], None]] = None,
                 script_system_prompt: str = "",
                 enable_notes_tool: bool = True,
                 on_usage_observed: Optional[Callable[[str, int, int], None]] = None,
                 on_relation_suggestion: Optional[Callable[[Dict[str, Any]], None]] = None,
                 on_whisper: Optional[Callable[[int, str], None]] = None,
                 on_call_ai_players: Optional[Callable[[List[int], str], Dict[str, Any]]] = None) -> None:
        self.client = client
        self.config = config
        self.script = script
        self.state = state
        self.on_advance = on_advance
        self.on_notes_changed = on_notes_changed
        self.on_usage_observed = on_usage_observed
        self.on_relation_suggestion = on_relation_suggestion
        self.on_whisper = on_whisper
        self.on_call_ai_players = on_call_ai_players
        self.enable_notes_tool = bool(enable_notes_tool)
        self.note_tool_session = NoteToolSession()
        self.actor = "host"
        self.lock = threading.Lock()
        self._system_cache: Optional[str] = None
        self._last_injected_act: int = -1  # 已注入到第几章的 user 消息,用于防止重复注入
        # 章节锚点列表（兼容历史快照与未开启事件化章节流的独立调用）
        self._chapter_anchors: List[Tuple[int, Dict[str, Any]]] = []
        self._context_compaction: Optional[Any] = None
        self._last_prompt_tokens: int = 0
        # 剧本内置 system.md (juben/0/system.md);为空时按优先级回退到 config / HOST_BASE_SYSTEM
        self._script_system_prompt: str = script_system_prompt or ""

    def _observe_usage(
        self,
        messages: List[Dict[str, Any]],
        tools: Optional[List[Dict[str, Any]]],
        usage: Any,
    ) -> None:
        prompt_tokens = _prompt_tokens_from_usage(usage)
        if prompt_tokens <= 0:
            return
        self._last_prompt_tokens = prompt_tokens
        if self.on_usage_observed is not None:
            try:
                estimated = estimate_message_tokens(messages, tools=tools)
                self.on_usage_observed(self.actor, estimated, prompt_tokens)
            except Exception:
                pass

    def _build_system(self, current_act: int,
                      discuss_snapshot=None) -> str:
        # 三层解耦组合引擎：引擎协议层（不可覆盖）+ 主持风格/全局配置层 + 剧本自定义层。
        # 整局缓存冻结，不注入章节正文，确保 LLM KV Prefix Cache 稳定命中。
        ai_roster: Optional[List[Tuple[int, str]]] = None
        if self.on_call_ai_players is not None and getattr(self.state, "ai_player_ids", None):
            ai_roster = [
                (
                    int(pid),
                    str(
                        self.state.player_names.get(int(pid))
                        or (self.script.player_name_hint(int(pid)) if self.script else f"玩家{pid}")
                    ),
                )
                for pid in self.state.ai_player_ids
            ]
        return compose_host_system_prompt(
            config_system_prompt=str(self.config.get("system_prompt") or ""),
            script_system_prompt=self._script_system_prompt,
            ai_roster=ai_roster,
        )

    def system_prompt(self, current_act: int, discuss_snapshot=None) -> str:
        with self.lock:
            if self._system_cache is None:
                self._system_cache = self._build_system(current_act, discuss_snapshot)
            return self._system_cache

    # ==================== 新章节注入 ====================

    def _maybe_inject_chapter(self, msgs: List[Dict[str, Any]], current_act: int,
                              history_len: int, *, mutate: bool = True) -> List[Dict[str, Any]]:
        """按"锚点"机制注入章节,使每个章节的位置在它注入那一刻永久固定。

        mutate=False 用于纯只读预览（例如估算 token），不修改 agent 内部状态。
        """
        anchors = (
            self._chapter_anchors
            if mutate
            else list(self._chapter_anchors)
        )
        if current_act > self._last_injected_act:
            for act in range(self._last_injected_act + 1, current_act + 1):
                chap = format_actor_chapter_message("host", act, self.script)
                if chap is None:
                    content = self.script.host_text(act)
                    chap = _format_chapter_injection(act, content)
                if chap is not None:
                    # 第 0 章始终锚定在历史开头（pos=0），与事件化流（_eventized_history）保持字节一致，
                    # 避免 Act 0 -> Act 1 切换时全员前缀重排导致 KV Prefix Cache 归零。
                    anchors.append((0 if act == 0 else history_len, chap))
            if mutate:
                self._last_injected_act = current_act
        return _apply_chapter_anchors(msgs, anchors, history_len)

    def build_messages(
        self,
        history: List[Dict[str, Any]],
        current_act: int,
        extra_user_messages: Optional[List[Dict[str, Any]]] = None,
        discuss_snapshot=None,
        *,
        mutate: bool = True,
        chapter_events_in_history: bool = False,
    ) -> List[Dict[str, Any]]:
        """Build the complete request messages without calling the model."""
        extra_user_messages = list(extra_user_messages or [])
        sys_msg = {
            "role": "system",
            "content": self.system_prompt(current_act, discuss_snapshot),
        }
        if chapter_events_in_history:
            if mutate and current_act > self._last_injected_act:
                self._last_injected_act = current_act
            return [sys_msg] + coalesce_user_messages(list(history)) + extra_user_messages

        base_msgs = [sys_msg] + list(history) + extra_user_messages
        injected = self._maybe_inject_chapter(
            base_msgs,
            current_act,
            history_len=len(history),
            mutate=mutate,
        )
        body_end = len(injected) - len(extra_user_messages)
        return (
            [injected[0]]
            + coalesce_user_messages(injected[1:body_end])
            + injected[body_end:]
        )

    def _active_tools(self) -> List[Dict[str, Any]]:
        enable_call_ai = bool(
            self.on_call_ai_players is not None
            and getattr(self.state, "ai_player_ids", None)
        )
        return host_tools_list(
            enable_notes_tool=self.enable_notes_tool,
            enable_call_ai_tool=enable_call_ai,
        )

    def _request_kwargs(self, messages: List[Dict[str, Any]], tools: bool,
                        stream: bool = False) -> Dict[str, Any]:
        kwargs: Dict[str, Any] = {
            "model": self.config["model"],
            "messages": messages,
            "temperature": self.config.get("temperature", 0.7),
            "max_tokens": self.config.get("max_tokens", 2048),
            "top_p": self.config.get("top_p", 1.0),
            "stream": stream,
        }
        if tools:
            kwargs["tools"] = self._active_tools()
        return adapt_chat_kwargs(
            kwargs,
            config=self.config,
            thinking="enabled" if self.config.get("thinking") == "enabled" else "disabled",
            reasoning_effort=str(self.config.get("reasoning_effort") or ""),
        )

    # ==================== 非流式 chat（兼容老调用） ====================

    def chat(self, history: List[Dict[str, Any]], current_act: int,
             extra_user_messages: Optional[List[Dict[str, Any]]] = None,
             discuss_snapshot=None,
             *,
             chapter_events_in_history: bool = False) -> Dict[str, Any]:
        """主持人非流式回复，支持多轮工具调用。"""
        prepared_base = self.build_messages(
            history,
            current_act,
            extra_user_messages=extra_user_messages,
            discuss_snapshot=discuss_snapshot,
            mutate=True,
            chapter_events_in_history=chapter_events_in_history,
        )
        return self._run_non_stream_tool_loop(
            prepared_base,
            current_act,
            len(history),
            request_kind="chat",
            followup_kind="chat_followup",
            chapter_events_in_history=chapter_events_in_history,
        )

    # ==================== 流式 chat（剧本杀模式推荐） ====================

    @staticmethod
    def _merge_tool_call_delta(
        accumulator: Dict[int, Dict[str, str]],
        tool_delta,
    ) -> None:
        """合并流式 tool_calls 分片。"""
        index = getattr(tool_delta, "index", 0)
        if index is None:
            index = 0
        entry = accumulator.setdefault(
            int(index),
            {"id": "", "name": "", "arguments": ""},
        )
        call_id = getattr(tool_delta, "id", None)
        if call_id:
            entry["id"] = call_id
        function = getattr(tool_delta, "function", None)
        if function is None:
            return
        name = getattr(function, "name", None)
        if name:
            entry["name"] += name
        arguments = getattr(function, "arguments", None)
        if arguments:
            entry["arguments"] += arguments

    @staticmethod
    def _finalize_tool_calls(
        accumulator: Dict[int, Dict[str, str]],
    ) -> List[Dict[str, Any]]:
        """把流式 tool_calls 分片整理成标准 assistant.tool_calls。"""
        calls = []
        for index in sorted(accumulator):
            entry = accumulator[index]
            name = entry.get("name") or ""
            if not name:
                continue
            calls.append({
                "id": entry.get("id") or f"call_{index}",
                "type": "function",
                "function": {
                    "name": name,
                    "arguments": entry.get("arguments") or "{}",
                },
            })
        return calls

    def _consume_stream(
        self,
        stream_iter,
        on_token: Callable[[str], None],
        cancel_event: Optional[threading.Event] = None,
    ) -> Tuple[str, str, Optional[str], List[Dict[str, Any]], Any]:
        """消费一次流式响应，实时转发正文并收集 reasoning/tool_calls/usage。"""
        accumulated = ""
        reasoning_content = ""
        finish_reason: Optional[str] = None
        tool_call_parts: Dict[int, Dict[str, str]] = {}
        usage = None
        for chunk in stream_iter:
            if cancel_event is not None and cancel_event.is_set():
                close_fn = getattr(stream_iter, "close", None)
                if callable(close_fn):
                    try:
                        close_fn()
                    except Exception:
                        pass
                break
            chunk_usage = getattr(chunk, "usage", None)
            if chunk_usage is not None:
                usage = chunk_usage
            try:
                choice = chunk.choices[0] if getattr(chunk, "choices", None) else None
            except Exception:
                choice = None
            if choice is None:
                continue
            delta = getattr(choice, "delta", None)
            if delta is not None:
                reasoning = getattr(delta, "reasoning_content", None) or ""
                if reasoning:
                    reasoning_content += reasoning
                content = getattr(delta, "content", None) or ""
                if content:
                    accumulated += content
                    on_token(content)
                for tool_delta in (getattr(delta, "tool_calls", None) or []):
                    self._merge_tool_call_delta(tool_call_parts, tool_delta)
            fr = getattr(choice, "finish_reason", None)
            if fr:
                finish_reason = fr
        return (
            accumulated,
            reasoning_content,
            finish_reason,
            self._finalize_tool_calls(tool_call_parts),
            usage,
        )

    def _advance_from_tool_calls(
        self,
        tool_calls: List[Dict[str, Any]],
        current_act: int,
    ) -> Optional[Dict[str, Any]]:
        """从标准 tool_calls 中提取 advance_script，并触发状态推进回调。"""
        for call in tool_calls:
            function = call.get("function") or {}
            if function.get("name") != "advance_script":
                continue
            try:
                args = json.loads(function.get("arguments") or "{}")
            except json.JSONDecodeError:
                args = {}
            advance = {
                "next_act": current_act + 1,
                "reason": str(args.get("reason", "")),
                "call_id": call.get("id") or f"call_{current_act + 1}",
            }
            if self.on_advance:
                try:
                    self.on_advance(advance["reason"])
                except Exception:
                    pass
            return advance
        return None

    @staticmethod
    def _tool_calls_as_dicts(tool_calls) -> List[Dict[str, Any]]:
        """把 OpenAI SDK 对象或流式累积结果统一为标准字典。"""
        normalized: List[Dict[str, Any]] = []
        for call in tool_calls or []:
            if isinstance(call, dict):
                normalized.append(call)
                continue
            function = getattr(call, "function", None)
            normalized.append({
                "id": getattr(call, "id", "") or "",
                "type": getattr(call, "type", "function") or "function",
                "function": {
                    "name": getattr(function, "name", "") or "",
                    "arguments": getattr(function, "arguments", "") or "{}",
                },
            })
        return normalized

    @staticmethod
    def _assistant_tool_message(
        content: str,
        reasoning_content: str,
        tool_calls: List[Dict[str, Any]],
    ) -> Dict[str, Any]:
        """构造带 reasoning_content 的 assistant 工具调用消息。"""
        return {
            "role": "assistant",
            "content": content or "",
            "reasoning_content": reasoning_content or "",
            "tool_calls": tool_calls,
        }

    @staticmethod
    def _tool_result_message(call_id: str, result: Dict[str, Any]) -> Dict[str, Any]:
        return {
            "role": "tool",
            "tool_call_id": call_id,
            "content": json.dumps(result, ensure_ascii=False),
        }

    def _execute_tool_calls(
        self,
        tool_calls: List[Dict[str, Any]],
        active_act: int,
        *,
        already_advanced: bool = False,
        next_chapter_anchor_idx: Optional[int] = None,
        chapter_events_in_history: bool = False,
    ) -> Tuple[List[Dict[str, Any]], int, Optional[Dict[str, Any]]]:
        """按顺序执行一轮工具调用，返回 tool（及可选多模态 user）消息、最新章节和推进信息。

        - advance_script 不限制单回合推进次数（允许按剧情需要连续推进多章），仅校验 max_act 上界；
          新章节内容直接随 tool 结果返回，确保本轮前缀不变以命中 KV Prefix Cache。
        - read_chapter / search_script 允许主持人查阅全本（不受 current_act 限制）。
        - inspect_image 采用方案 B 按需多模态，多模态 user 消息排在全部 tool 消息之后以符合 OpenAI 协议。
        - 所有状态变更类工具自动写入 host_only 的 tool_audit 审计记录。
        """
        tool_messages: List[Dict[str, Any]] = []
        followup_user_messages: List[Dict[str, Any]] = []
        latest_advance: Optional[Dict[str, Any]] = None
        _ = already_advanced  # 保留参数签名兼容，不再限制单回合推进次数

        for call in self._tool_calls_as_dicts(tool_calls):
            call_id = str(call.get("id") or "")
            function = call.get("function") or {}
            name = str(function.get("name") or "")
            arguments_text = function.get("arguments") or "{}"
            try:
                args = json.loads(arguments_text)
                if not isinstance(args, dict):
                    raise ValueError("工具参数必须是 JSON 对象")
            except (TypeError, ValueError, json.JSONDecodeError) as exc:
                result = {"ok": False, "error": f"工具参数解析失败：{exc}"}
                tool_messages.append(self._tool_result_message(call_id, result))
                continue

            if name == "advance_script":
                next_act = active_act + 1
                max_act = getattr(self.script, "max_act", None)
                if max_act is not None and next_act > int(max_act):
                    result = {
                        "ok": False,
                        "error": f"已经到达最后一章（第 {max_act} 章）",
                    }
                else:
                    reason = str(args.get("reason", ""))
                    verified_points = args.get("verified_points")
                    try:
                        if self.on_advance:
                            self.on_advance(reason)
                    except Exception as exc:
                        result = {
                            "ok": False,
                            "error": f"章节推进失败：{exc}",
                        }
                    else:
                        if hasattr(self.state, "reset_hint_level"):
                            self.state.reset_hint_level()
                        active_act = next_act
                        latest_advance = {
                            "next_act": next_act,
                            "reason": reason,
                            "call_id": call_id,
                        }
                        chapter_text = self.script.host_text(next_act)
                        chap = format_actor_chapter_message("host", next_act, self.script)
                        if chap is None:
                            chap = _format_chapter_injection(next_act, chapter_text)
                        if (
                            not chapter_events_in_history
                            and chap is not None
                            and next_act > self._last_injected_act
                        ):
                            anchor_pos = (
                                int(next_chapter_anchor_idx)
                                if next_chapter_anchor_idx is not None
                                else 0
                            )
                            self._chapter_anchors.append((anchor_pos, chap))
                        self._last_injected_act = max(
                            self._last_injected_act,
                            next_act,
                        )
                        pts = (
                            [str(p).strip() for p in verified_points if str(p).strip()]
                            if isinstance(verified_points, list)
                            else []
                        )
                        audit_text = f"advance_script -> 推进至第 {next_act} 章"
                        if reason:
                            audit_text += f"（原因：{reason}）"
                        if pts:
                            audit_text += f" [核对要点：{'; '.join(pts)}]"
                        if hasattr(self.state, "append_tool_audit"):
                            self.state.append_tool_audit(audit_text)
                        images: List[str] = []
                        if hasattr(self.script, "player_ids") and hasattr(
                            self.script, "player_image_entries"
                        ):
                            for pid in self.script.player_ids:
                                for img_name, _p in self.script.player_image_entries(
                                    pid, next_act
                                ):
                                    images.append(f"玩家{pid}:{img_name}")
                        result = {
                            "ok": True,
                            "advanced_to": next_act,
                            "hint_level": 0,
                            "hint_reset": (
                                f"已切至第{next_act}章，提示等级已自动重置为 "
                                f"L0/{MAX_HINT_LEVEL}（零提示）。"
                            ),
                        }
                        if chapter_text and chapter_text.strip():
                            result["chapter_content"] = chapter_text.strip()
                        if images:
                            result["images"] = images
                tool_messages.append(self._tool_result_message(call_id, result))
                continue

            if name == "read_chapter":
                result = execute_host_read_chapter(args, self.script)
                tool_messages.append(self._tool_result_message(call_id, result))
                continue

            if name == "search_script":
                result = execute_host_search_script(args, self.script)
                tool_messages.append(self._tool_result_message(call_id, result))
                continue

            if name == "inspect_image":
                result, mm_msg = execute_inspect_image(
                    args,
                    self.script,
                    config=self.config,
                    allowed_max_act=None,
                    fixed_player_id=None,
                )
                tool_messages.append(self._tool_result_message(call_id, result))
                if mm_msg is not None:
                    followup_user_messages.append(mm_msg)
                continue

            if name == "suggest_relation_board":
                result = execute_suggest_relation_board(args, self.state)
                if result.get("ok"):
                    if hasattr(self.state, "append_tool_audit"):
                        self.state.append_tool_audit(
                            f"suggest_relation_board -> 提交关系板建议「{args.get('summary', '')}」"
                            f"（+{result.get('node_count', 0)}节点/+{result.get('edge_count', 0)}边）"
                        )
                    if self.on_relation_suggestion:
                        try:
                            self.on_relation_suggestion(result)
                        except Exception:
                            pass
                tool_messages.append(self._tool_result_message(call_id, result))
                continue

            if name == "whisper_player":
                result = execute_whisper_player(args, self.script, self.state)
                if result.get("ok"):
                    if hasattr(self.state, "append_tool_audit"):
                        self.state.append_tool_audit(
                            f"whisper_player -> 向玩家{result['player_id']}({result['player_name']})发送私密传音"
                        )
                    if self.on_whisper:
                        try:
                            self.on_whisper(
                                int(result["player_id"]),
                                str(args.get("content") or ""),
                            )
                        except Exception:
                            pass
                tool_messages.append(self._tool_result_message(call_id, result))
                continue

            if name == "call_ai_players":
                if self.on_call_ai_players is None:
                    result = {"ok": False, "error": "当前模式不支持主持人点名 AI 发言"}
                    tool_messages.append(self._tool_result_message(call_id, result))
                    continue
                raw_ids = args.get("player_ids")
                if not isinstance(raw_ids, list) or not raw_ids:
                    result = {"ok": False, "error": "player_ids 必须是非空整数数组"}
                    tool_messages.append(self._tool_result_message(call_id, result))
                    continue
                cleaned_ids: List[int] = []
                invalid_items: List[Any] = []
                for item in raw_ids:
                    if isinstance(item, bool) or not isinstance(item, int):
                        invalid_items.append(item)
                        continue
                    if item not in cleaned_ids:
                        cleaned_ids.append(item)
                    if len(cleaned_ids) >= 5:
                        break
                if not cleaned_ids:
                    result = {"ok": False, "error": f"无效的 player_ids：{invalid_items}"}
                    tool_messages.append(self._tool_result_message(call_id, result))
                    continue
                prompt_text = str(args.get("prompt") or "").strip()
                try:
                    result = self.on_call_ai_players(cleaned_ids, prompt_text)
                except Exception as exc:
                    result = {"ok": False, "error": f"点名 AI 发言失败：{exc}"}
                if isinstance(result, dict) and result.get("ok"):
                    spoken_labels = [
                        f"玩家{r['player_id']}({r.get('name', '')})"
                        for r in (result.get("responses") or [])
                        if isinstance(r, dict) and r.get("status") == "spoken"
                    ]
                    if spoken_labels and hasattr(self.state, "append_tool_audit"):
                        self.state.append_tool_audit(
                            f"call_ai_players -> 点名 {', '.join(spoken_labels)} 公开发言"
                        )
                tool_messages.append(self._tool_result_message(call_id, result))
                continue

            if name == "notes":
                if not self.enable_notes_tool:
                    result = {
                        "ok": False,
                        "error": "当前模式不支持主持人操作笔记",
                    }
                    tool_messages.append(self._tool_result_message(call_id, result))
                    continue
                result = execute_note_tool(
                    args,
                    self.note_tool_session,
                    self.state,
                )
                if result.get("ok") and args.get("command") in _NOTE_MUTATING_COMMANDS:
                    if hasattr(self.state, "append_tool_audit"):
                        cmd = str(args.get("command") or "")
                        label = str(
                            result.get("title")
                            or args.get("title")
                            or result.get("note_id")
                            or args.get("note_id")
                            or "ok"
                        )
                        self.state.append_tool_audit(f"notes({cmd}) -> {label}")
                    if self.on_notes_changed:
                        try:
                            self.on_notes_changed()
                        except Exception:
                            pass
                tool_messages.append(self._tool_result_message(call_id, result))
                continue

            result = {"ok": False, "error": f"不支持的工具：{name or '(未命名)'}"}
            tool_messages.append(self._tool_result_message(call_id, result))

        if latest_advance is not None:
            # 切章后在所有 tool 消息之后追加一次性 L0 重置围栏：
            # 1) 不改写 prepared_base，完整保留上一轮 KV Prefix Cache；
            # 2) 放在新章正文之后、紧贴生成位，立即覆写本轮切章前残留的 L1–L3 提示/围栏。
            followup_user_messages.append(
                {
                    "role": "user",
                    "content": format_post_advance_guardrail(
                        int(latest_advance["next_act"])
                    ),
                }
            )

        return tool_messages + followup_user_messages, active_act, latest_advance

    def _prepare_tool_messages(
        self,
        prepared_base_msgs: List[Dict[str, Any]],
        conversation: List[Dict[str, Any]],
    ) -> List[Dict[str, Any]]:
        """在保持前缀不变的前提下拼接本轮工具对话，确保多轮工具调用命中 Prefix Cache。"""
        return list(prepared_base_msgs) + list(conversation)

    def _run_non_stream_tool_loop(
        self,
        prepared_base: List[Dict[str, Any]],
        current_act: int,
        history_len: int,
        *,
        on_token: Optional[Callable[[str], None]] = None,
        request_kind: str = "chat",
        followup_kind: str = "chat_followup",
        chapter_events_in_history: bool = False,
    ) -> Dict[str, Any]:
        """非流式兼容路径：支持最多 HOST_TOOL_MAX_ROUNDS 轮工具调用。"""
        conversation: List[Dict[str, Any]] = []
        active_act = current_act
        reply_parts: List[str] = []
        latest_advance: Optional[Dict[str, Any]] = None
        parent_call_id = ""
        advance_recovery_attempted = False
        in_advance_recovery = False

        for round_index in range(HOST_TOOL_MAX_ROUNDS):
            msgs = self._prepare_tool_messages(prepared_base, conversation)
            kw = self._request_kwargs(msgs, tools=True, stream=False)
            if round_index == 0:
                cid = record_request(self.actor, request_kind, kw)
                parent_call_id = cid
            else:
                cid = record_tool_followup(
                    self.actor,
                    followup_kind,
                    kw,
                    call_id_parent=parent_call_id,
                    followup_index=round_index,
                )

            try:
                resp, degraded = _create_with_vision_fallback(
                    self.client, kw, self.config
                )
                if degraded:
                    conversation = strip_multimodal_images(conversation)
                    prepared_base = strip_multimodal_images(prepared_base)
            except Exception as exc:
                response_kind = request_kind if round_index == 0 else followup_kind
                record_response_done(
                    self.actor, response_kind, cid, "", error=exc,
                )
                raise

            choice = resp.choices[0]
            msg = choice.message
            reply = msg.content or ""
            reasoning = getattr(msg, "reasoning_content", None) or ""
            tool_calls = self._tool_calls_as_dicts(
                getattr(msg, "tool_calls", None) or []
            )
            usage = getattr(resp, "usage", None)
            self._observe_usage(kw["messages"], kw.get("tools"), usage)
            response_kind = request_kind if round_index == 0 else followup_kind
            record_response_done(
                self.actor,
                response_kind,
                cid,
                reply,
                finish_reason=getattr(choice, "finish_reason", None),
                tool_calls=tool_calls or None,
                reasoning_content=reasoning,
                usage=usage,
            )

            if not tool_calls:
                if in_advance_recovery:
                    return {
                        "reply": _strip_no_advance_marker("".join(reply_parts)),
                        "advance": latest_advance,
                    }
                clean_reply = _strip_no_advance_marker(reply) if _NO_ADVANCE_RE.search(reply) else reply
                if clean_reply and any(part.strip() for part in reply_parts) and not clean_reply.startswith("\n"):
                    sep = "\n\n"
                    reply_parts.append(sep)
                    if on_token:
                        for char in sep:
                            on_token(char)
                if on_token and clean_reply:
                    for char in clean_reply:
                        on_token(char)
                reply_parts.append(clean_reply)
                if (
                    latest_advance is None
                    and not advance_recovery_attempted
                    and round_index + 1 < HOST_TOOL_MAX_ROUNDS
                    and _looks_like_verbal_advance_without_tool(
                        clean_reply,
                        active_act,
                        getattr(self.script, "max_act", None),
                    )
                ):
                    advance_recovery_attempted = True
                    in_advance_recovery = True
                    conversation.append({"role": "assistant", "content": clean_reply})
                    conversation.append(
                        {
                            "role": "user",
                            "content": _MISSED_ADVANCE_CHECK_PROMPT.format(
                                act=active_act,
                                next_act=active_act + 1,
                                sentinel=_NO_ADVANCE_SENTINEL,
                            ),
                        }
                    )
                    continue
                return {
                    "reply": _strip_no_advance_marker("".join(reply_parts)),
                    "advance": latest_advance,
                }

            was_recovery = in_advance_recovery
            in_advance_recovery = False
            if reply and not was_recovery:
                if any(part.strip() for part in reply_parts) and not reply.startswith("\n"):
                    reply_parts.append("\n\n")
                reply_parts.append(reply)
            conversation.append(
                self._assistant_tool_message(reply, reasoning, tool_calls)
            )
            tool_messages, active_act, advance = self._execute_tool_calls(
                tool_calls,
                active_act,
                next_chapter_anchor_idx=history_len + 1,
                chapter_events_in_history=chapter_events_in_history,
            )
            conversation.extend(tool_messages)
            if advance is not None:
                latest_advance = advance

        # 安全兜底：保留工具定义并设 tool_choice="none"（维持 KV 缓存），附加明确收束提示。
        converge_conv = list(conversation) + [
            {"role": "user", "content": _TOOL_CAP_CONVERGE_PROMPT}
        ]
        msgs = self._prepare_tool_messages(prepared_base, converge_conv)
        kw_with_tools = self._request_kwargs(msgs, tools=True, stream=False)
        kw_no_tools = self._request_kwargs(msgs, tools=False, stream=False)
        cid = record_tool_followup(
            self.actor,
            followup_kind,
            kw_with_tools,
            call_id_parent=parent_call_id,
            followup_index=HOST_TOOL_MAX_ROUNDS + 1,
        )
        try:
            resp, _degraded, used_kw = _create_convergence_call(
                self.client, kw_with_tools, kw_no_tools, self.config
            )
        except Exception as exc:
            record_response_done(
                self.actor, followup_kind, cid, "", error=exc
            )
            raise
        choice = resp.choices[0]
        raw_reply = choice.message.content or ""
        reply = _strip_raw_tool_call_xml(raw_reply) if _contains_raw_tool_call_xml(raw_reply) else raw_reply
        usage = getattr(resp, "usage", None)
        self._observe_usage(used_kw["messages"], used_kw.get("tools"), usage)
        record_response_done(
            self.actor,
            followup_kind,
            cid,
            reply,
            finish_reason=getattr(choice, "finish_reason", None),
            reasoning_content=getattr(choice.message, "reasoning_content", None) or "",
            usage=usage,
        )
        if reply and any(part.strip() for part in reply_parts) and not reply.startswith("\n"):
            sep = "\n\n"
            reply_parts.append(sep)
            if on_token:
                for char in sep:
                    on_token(char)
        if on_token:
            for char in reply:
                on_token(char)
        reply_parts.append(reply)
        return {"reply": "".join(reply_parts), "advance": latest_advance}

    def stream_chat(self, history: List[Dict[str, Any]], current_act: int,
                    on_token: Callable[[str], None],
                    extra_user_messages: Optional[List[Dict[str, Any]]] = None,
                    discuss_snapshot=None,
                    cancel_event: Optional[threading.Event] = None,
                    *,
                    chapter_events_in_history: bool = False) -> Dict[str, Any]:
        """
        主持人流式生成。
        - 每轮直接使用 stream=True 并带 tools，正文到达即通过 on_token 输出。
        - 合并并执行本轮 tool_calls，按原顺序回填 role=tool 结果后继续下一轮。
        - assistant 工具消息完整保留 content、reasoning_content、tool_calls。
        - 若接口在产生任何内容前因不支持“stream + tools”拒绝，自动降级到非流式工具循环。
        - 若接口拒绝多模态 image_url，自动缓存并降级为纯文本重试。
        返回 {"reply": str, "advance": Optional[dict]}
        """
        prepared_base = self.build_messages(
            history,
            current_act,
            extra_user_messages=extra_user_messages,
            discuss_snapshot=discuss_snapshot,
            mutate=True,
            chapter_events_in_history=chapter_events_in_history,
        )
        conversation: List[Dict[str, Any]] = []
        active_act = current_act
        reply_parts: List[str] = []
        latest_advance: Optional[Dict[str, Any]] = None
        emitted_any = False
        parent_call_id = ""
        advance_recovery_attempted = False
        in_advance_recovery = False

        for round_index in range(HOST_TOOL_MAX_ROUNDS):
            if cancel_event is not None and cancel_event.is_set():
                return {
                    "reply": _strip_no_advance_marker("".join(reply_parts)),
                    "advance": latest_advance,
                }
            msgs = self._prepare_tool_messages(prepared_base, conversation)
            kw = self._request_kwargs(msgs, tools=True, stream=True)
            if round_index == 0:
                cid = record_request(self.actor, "stream", kw)
                parent_call_id = cid
            else:
                cid = record_tool_followup(
                    self.actor,
                    "stream_followup",
                    kw,
                    call_id_parent=parent_call_id,
                    followup_index=round_index,
                )

            round_emitted = False
            needs_sep = any(part.strip() for part in reply_parts)
            suppress_stream = in_advance_recovery

            def stream_token(token: str) -> None:
                nonlocal emitted_any, round_emitted, needs_sep
                if suppress_stream:
                    return
                if needs_sep and token and not token.startswith("\n"):
                    needs_sep = False
                    reply_parts.append("\n\n")
                    on_token("\n\n")
                else:
                    needs_sep = False
                emitted_any = True
                round_emitted = True
                on_token(token)

            retry_attempt = 0
            while True:
                round_emitted = False
                try:
                    stream_iter, degraded = _create_with_vision_fallback(
                        self.client, kw, self.config
                    )
                    if degraded:
                        conversation = strip_multimodal_images(conversation)
                        prepared_base = strip_multimodal_images(prepared_base)
                    (
                        accumulated,
                        reasoning_content,
                        finish_reason,
                        tool_calls,
                        usage,
                    ) = self._consume_stream(
                        stream_iter,
                        stream_token,
                        cancel_event=cancel_event,
                    )
                    break
                except Exception as exc:
                    if (
                        not round_emitted
                        and retry_attempt < EMPTY_UPSTREAM_MAX_RETRIES
                        and _is_retryable_empty_upstream_error(exc)
                        and (cancel_event is None or not cancel_event.is_set())
                    ):
                        retry_attempt += 1
                        time.sleep(_EMPTY_UPSTREAM_BACKOFF_S)
                        continue
                    record_response_done(
                        self.actor,
                        "stream" if round_index == 0 else "stream_followup",
                        cid,
                        "",
                        error=exc,
                    )
                    if (
                        round_index == 0
                        and not emitted_any
                        and _should_fallback_stream_to_non_stream(exc)
                    ):
                        return self._stream_chat_non_stream_fallback(
                            prepared_base,
                            current_act,
                            len(history),
                            on_token,
                            chapter_events_in_history=chapter_events_in_history,
                        )
                    raise

            self._observe_usage(kw["messages"], kw.get("tools"), usage)
            response_kind = "stream" if round_index == 0 else "stream_followup"
            record_response_done(
                self.actor,
                response_kind,
                cid,
                accumulated,
                finish_reason=finish_reason,
                tool_calls=tool_calls or None,
                reasoning_content=reasoning_content,
                usage=usage,
            )

            cancelled = cancel_event is not None and cancel_event.is_set()
            if in_advance_recovery:
                if not tool_calls or cancelled:
                    return {
                        "reply": _strip_no_advance_marker("".join(reply_parts)),
                        "advance": latest_advance,
                    }
                in_advance_recovery = False
            else:
                reply_parts.append(accumulated)
                if not tool_calls or cancelled:
                    if (
                        not cancelled
                        and latest_advance is None
                        and not advance_recovery_attempted
                        and round_index + 1 < HOST_TOOL_MAX_ROUNDS
                        and _looks_like_verbal_advance_without_tool(
                            accumulated,
                            active_act,
                            getattr(self.script, "max_act", None),
                        )
                    ):
                        advance_recovery_attempted = True
                        in_advance_recovery = True
                        conversation.append({"role": "assistant", "content": accumulated})
                        conversation.append(
                            {
                                "role": "user",
                                "content": _MISSED_ADVANCE_CHECK_PROMPT.format(
                                    act=active_act,
                                    next_act=active_act + 1,
                                    sentinel=_NO_ADVANCE_SENTINEL,
                                ),
                            }
                        )
                        continue
                    return {
                        "reply": _strip_no_advance_marker("".join(reply_parts)),
                        "advance": latest_advance,
                    }

            conversation.append(
                self._assistant_tool_message(
                    accumulated, reasoning_content, tool_calls
                )
            )
            tool_messages, active_act, advance = self._execute_tool_calls(
                tool_calls,
                active_act,
                next_chapter_anchor_idx=len(history) + 1,
                chapter_events_in_history=chapter_events_in_history,
            )
            conversation.extend(tool_messages)
            if advance is not None:
                latest_advance = advance

        # 工具轮次达到上限后，优先以 tool_choice="none" 保留 KV 缓存并附加收束指令，防止裸吐 <tool_call> XML。
        converge_conv = list(conversation) + [
            {"role": "user", "content": _TOOL_CAP_CONVERGE_PROMPT}
        ]
        msgs = self._prepare_tool_messages(prepared_base, converge_conv)
        kw_with_tools = self._request_kwargs(msgs, tools=True, stream=True)
        kw_no_tools = self._request_kwargs(msgs, tools=False, stream=True)
        cid = record_tool_followup(
            self.actor,
            "stream_followup",
            kw_with_tools,
            call_id_parent=parent_call_id,
            followup_index=HOST_TOOL_MAX_ROUNDS + 1,
        )
        needs_sep = any(part.strip() for part in reply_parts)

        def emit_clean(text: str) -> None:
            nonlocal needs_sep
            if not text:
                return
            if needs_sep and not text.startswith("\n"):
                needs_sep = False
                reply_parts.append("\n\n")
                on_token("\n\n")
            else:
                needs_sep = False
            on_token(text)

        retry_attempt = 0
        while True:
            try:
                stream_iter, _degraded, used_kw = _create_convergence_call(
                    self.client, kw_with_tools, kw_no_tools, self.config
                )
                final, final_reasoning, finish_reason, _, usage = self._consume_stream(
                    stream_iter,
                    lambda _tok: None,
                    cancel_event=cancel_event,
                )
                break
            except Exception as exc:
                if (
                    retry_attempt < EMPTY_UPSTREAM_MAX_RETRIES
                    and _is_retryable_empty_upstream_error(exc)
                    and (cancel_event is None or not cancel_event.is_set())
                ):
                    retry_attempt += 1
                    time.sleep(_EMPTY_UPSTREAM_BACKOFF_S)
                    continue
                record_response_done(
                    self.actor, "stream_followup", cid, "", error=exc
                )
                raise
        if _contains_raw_tool_call_xml(final):
            final = _strip_raw_tool_call_xml(final)
        self._observe_usage(used_kw["messages"], used_kw.get("tools"), usage)
        record_response_done(
            self.actor,
            "stream_followup",
            cid,
            final,
            finish_reason=finish_reason,
            reasoning_content=final_reasoning,
            usage=usage,
        )
        emit_clean(final)
        reply_parts.append(final)
        return {"reply": "".join(reply_parts), "advance": latest_advance}

    def _stream_chat_non_stream_fallback(
        self,
        prepared_base: List[Dict[str, Any]],
        current_act: int,
        history_len: int,
        on_token: Callable[[str], None],
        *,
        chapter_events_in_history: bool = False,
    ) -> Dict[str, Any]:
        """兼容不支持流式工具调用的接口，改走非流式多轮工具循环。"""
        return self._run_non_stream_tool_loop(
            prepared_base,
            current_act,
            history_len,
            on_token=on_token,
            request_kind="stream_fallback",
            followup_kind="stream_fallback_followup",
            chapter_events_in_history=chapter_events_in_history,
        )


# ==================== AI 玩家 Agent ====================

class AIPlayerAgent:
    """剧本杀 AI 玩家 Agent。每个玩家一个实例，配备轻量化防滥用工具集。"""

    def __init__(self, player_id: int, client: OpenAI, config: Dict[str, Any],
                 script: ScriptBundle, state: GameState,
                 script_system_prompt: str = "",
                 enable_tools: bool = True,
                 on_usage_observed: Optional[Callable[[str, int, int], None]] = None,
                 persona_id: Optional[str] = None) -> None:
        self.player_id = player_id
        self.client = client
        self.config = config
        self.script = script
        self.state = state
        self.name = script.player_name_hint(player_id)
        self.actor = f"player{player_id}"
        self.enable_tools = bool(enable_tools)
        self.on_usage_observed = on_usage_observed
        self.persona_id: Optional[str] = (
            persona_id
            if persona_id is not None
            else (
                state.get_ai_persona(player_id)
                if hasattr(state, "get_ai_persona")
                else None
            )
        )
        self.last_yield_reason: Optional[str] = None
        self.lock = threading.Lock()
        self._system_cache: Optional[str] = None
        self._system_act: int = -2
        self._last_injected_act: int = -1  # 已注入到第几章的 user 消息,用于防止重复注入
        self._chapter_anchors: List[Tuple[int, Dict[str, Any]]] = []
        self._context_compaction: Optional[Any] = None
        self._last_prompt_tokens: int = 0
        # 剧本内置 system.md (juben/<pid>/system.md)
        self._script_system_prompt: str = script_system_prompt or ""

    def _observe_usage(
        self,
        messages: List[Dict[str, Any]],
        tools: Optional[List[Dict[str, Any]]],
        usage: Any,
    ) -> None:
        prompt_tokens = _prompt_tokens_from_usage(usage)
        if prompt_tokens <= 0:
            return
        self._last_prompt_tokens = prompt_tokens
        if self.on_usage_observed is not None:
            try:
                estimated = estimate_message_tokens(messages, tools=tools)
                self.on_usage_observed(self.actor, estimated, prompt_tokens)
            except Exception:
                pass

    def _build_system(self, current_act: int) -> str:
        # 三层解耦组合引擎：引擎协议层 + 角色身份与固定玩家性格标签层 + 剧本自定义层。
        # 开局生成后整局冻结，绝不中途改写，确保 KV Prefix Cache 命中。
        return compose_player_system_prompt(
            player_id=self.player_id,
            player_name=self.name,
            persona_id=self.persona_id,
            script_system_prompt=self._script_system_prompt,
        )

    def system_prompt(self, current_act: int) -> str:
        with self.lock:
            if self._system_cache is None:
                self._system_cache = self._build_system(current_act)
                self._system_act = current_act
            return self._system_cache

    # ==================== 新章节注入 ====================

    def _maybe_inject_chapter(self, msgs: List[Dict[str, Any]], current_act: int,
                              history_len: int, *, mutate: bool = True) -> List[Dict[str, Any]]:
        """按"锚点"机制注入章节,使每个章节的位置在它注入那一刻永久固定。"""
        anchors = (
            self._chapter_anchors
            if mutate
            else list(self._chapter_anchors)
        )
        if current_act > self._last_injected_act:
            for act in range(self._last_injected_act + 1, current_act + 1):
                chap = format_actor_chapter_message(self.actor, act, self.script)
                if chap is None:
                    content = self.script.player_text(self.player_id, act)
                    chap = _format_chapter_injection(act, content)
                if chap is not None:
                    # 第 0 章始终锚定在历史开头（pos=0），与事件化流（_eventized_history）保持字节一致，
                    # 避免 Act 0 -> Act 1 切换时全员前缀重排导致 KV Prefix Cache 归零。
                    anchors.append((0 if act == 0 else history_len, chap))
            if mutate:
                self._last_injected_act = current_act
        return _apply_chapter_anchors(msgs, anchors, history_len)

    def build_messages(
        self,
        history: List[Dict[str, Any]],
        current_act: int,
        extra_user_messages: Optional[List[Dict[str, Any]]] = None,
        *,
        mutate: bool = True,
        chapter_events_in_history: bool = False,
    ) -> List[Dict[str, Any]]:
        """Build the complete request messages without calling the model."""
        extra_user_messages = list(extra_user_messages or [])
        sys_msg = {"role": "system", "content": self.system_prompt(current_act)}
        if chapter_events_in_history:
            if mutate and current_act > self._last_injected_act:
                self._last_injected_act = current_act
            return [sys_msg] + coalesce_user_messages(list(history)) + extra_user_messages

        msgs = [sys_msg] + list(history) + extra_user_messages
        injected = self._maybe_inject_chapter(
            msgs,
            current_act,
            history_len=len(history),
            mutate=mutate,
        )
        body_end = len(injected) - len(extra_user_messages)
        return (
            [injected[0]]
            + coalesce_user_messages(injected[1:body_end])
            + injected[body_end:]
        )

    def _active_tools(self) -> List[Dict[str, Any]]:
        return list(PLAYER_TOOLS) if self.enable_tools else []

    def _request_kwargs(
        self,
        messages: List[Dict[str, Any]],
        *,
        tools: bool,
        stream: bool,
    ) -> Dict[str, Any]:
        kwargs: Dict[str, Any] = {
            "model": self.config["model"],
            "messages": messages,
            "temperature": self.config.get("temperature", 0.7),
            "max_tokens": self.config.get("max_tokens", 2048),
            "top_p": self.config.get("top_p", 1.0),
            "stream": stream,
        }
        if tools and self.enable_tools:
            kwargs["tools"] = self._active_tools()
        return adapt_chat_kwargs(
            kwargs,
            config=self.config,
            thinking="enabled" if self.config.get("thinking") == "enabled" else "disabled",
            reasoning_effort=str(self.config.get("reasoning_effort") or ""),
        )

    def _execute_player_tool_calls(
        self,
        tool_calls: List[Dict[str, Any]],
        current_act: int,
    ) -> Tuple[List[Dict[str, Any]], Optional[str]]:
        """Execute lightweight AI player tools (anti-spoiler & bounded).

        Returns ``(tool_and_followup_messages, yield_reason_or_none)``.
        """
        tool_messages: List[Dict[str, Any]] = []
        followup_user_messages: List[Dict[str, Any]] = []
        yield_reason: Optional[str] = None

        for call in HostAgent._tool_calls_as_dicts(tool_calls):
            call_id = str(call.get("id") or "")
            function = call.get("function") or {}
            name = str(function.get("name") or "")
            arguments_text = function.get("arguments") or "{}"
            try:
                args = json.loads(arguments_text)
                if not isinstance(args, dict):
                    raise ValueError("工具参数必须是 JSON 对象")
            except (TypeError, ValueError, json.JSONDecodeError) as exc:
                result = {"ok": False, "error": f"工具参数解析失败：{exc}"}
                tool_messages.append(HostAgent._tool_result_message(call_id, result))
                continue

            if name == "read_my_chapter":
                result = execute_player_read_my_chapter(
                    args, self.script, self.player_id, current_act
                )
                tool_messages.append(HostAgent._tool_result_message(call_id, result))
                continue

            if name == "inspect_image":
                result, mm_msg = execute_inspect_image(
                    args,
                    self.script,
                    config=self.config,
                    allowed_max_act=current_act,
                    fixed_player_id=self.player_id,
                )
                tool_messages.append(HostAgent._tool_result_message(call_id, result))
                if mm_msg is not None:
                    followup_user_messages.append(mm_msg)
                continue

            if name == "my_notebook":
                result = execute_player_notebook(args, self.state, self.player_id)
                tool_messages.append(HostAgent._tool_result_message(call_id, result))
                continue

            if name == "yield_turn":
                reason = str(args.get("reason") or "").strip() or "暂不补充发言"
                yield_reason = reason
                result = {"ok": True, "yielded": True, "reason": reason}
                tool_messages.append(HostAgent._tool_result_message(call_id, result))
                continue

            result = {"ok": False, "error": f"不支持的工具：{name or '(未命名)'}"}
            tool_messages.append(HostAgent._tool_result_message(call_id, result))

        return tool_messages + followup_user_messages, yield_reason

    def _run_non_stream_loop(
        self,
        prepared_base: List[Dict[str, Any]],
        current_act: int,
        *,
        on_token: Optional[Callable[[str], None]] = None,
        request_kind: str = "chat",
        followup_kind: str = "chat_followup",
    ) -> str:
        conversation: List[Dict[str, Any]] = []
        reply_parts: List[str] = []
        parent_call_id = ""
        max_rounds = PLAYER_TOOL_MAX_ROUNDS if self.enable_tools else 1

        for round_index in range(max_rounds):
            msgs = list(prepared_base) + list(conversation)
            kw = self._request_kwargs(
                msgs, tools=self.enable_tools, stream=False
            )
            if round_index == 0:
                cid = record_request(self.actor, request_kind, kw)
                parent_call_id = cid
            else:
                cid = record_tool_followup(
                    self.actor,
                    followup_kind,
                    kw,
                    call_id_parent=parent_call_id,
                    followup_index=round_index,
                )
            try:
                resp, degraded = _create_with_vision_fallback(
                    self.client, kw, self.config
                )
                if degraded:
                    conversation = strip_multimodal_images(conversation)
                    prepared_base = strip_multimodal_images(prepared_base)
            except Exception as exc:
                record_response_done(
                    self.actor,
                    request_kind if round_index == 0 else followup_kind,
                    cid,
                    "",
                    error=exc,
                )
                raise

            choice = resp.choices[0]
            msg = choice.message
            reply = msg.content or ""
            reasoning = getattr(msg, "reasoning_content", None) or ""
            tool_calls = HostAgent._tool_calls_as_dicts(
                getattr(msg, "tool_calls", None) or []
            )
            usage = getattr(resp, "usage", None)
            self._observe_usage(kw["messages"], kw.get("tools"), usage)
            record_response_done(
                self.actor,
                request_kind if round_index == 0 else followup_kind,
                cid,
                reply,
                finish_reason=getattr(choice, "finish_reason", None),
                tool_calls=tool_calls or None,
                reasoning_content=reasoning,
                usage=usage,
            )

            if not tool_calls or not self.enable_tools:
                if reply and any(part.strip() for part in reply_parts) and not reply.startswith("\n"):
                    sep = "\n\n"
                    reply_parts.append(sep)
                    if on_token:
                        for ch in sep:
                            on_token(ch)
                if on_token:
                    for ch in reply:
                        on_token(ch)
                reply_parts.append(reply)
                return "".join(reply_parts)

            if reply:
                if any(part.strip() for part in reply_parts) and not reply.startswith("\n"):
                    reply_parts.append("\n\n")
                reply_parts.append(reply)
            conversation.append(
                HostAgent._assistant_tool_message(reply, reasoning, tool_calls)
            )
            tool_messages, yield_reason = self._execute_player_tool_calls(
                tool_calls, current_act
            )
            conversation.extend(tool_messages)
            if yield_reason is not None:
                self.last_yield_reason = yield_reason
                return "".join(reply_parts)

        # 达到轻量化工具轮次上限（2轮）：优先保留 tools + tool_choice="none" 维持 KV 缓存，并附加收束提示防止裸吐 <tool_call> XML
        converge_msgs = list(prepared_base) + list(conversation) + [
            {"role": "user", "content": _TOOL_CAP_CONVERGE_PROMPT}
        ]
        kw_with_tools = self._request_kwargs(
            converge_msgs, tools=self.enable_tools, stream=False
        )
        kw_no_tools = self._request_kwargs(
            converge_msgs, tools=False, stream=False
        )
        cid = record_tool_followup(
            self.actor,
            followup_kind,
            kw_with_tools,
            call_id_parent=parent_call_id,
            followup_index=PLAYER_TOOL_MAX_ROUNDS + 1,
        )
        try:
            resp, _degraded, used_kw = _create_convergence_call(
                self.client, kw_with_tools, kw_no_tools, self.config
            )
        except Exception as exc:
            record_response_done(self.actor, followup_kind, cid, "", error=exc)
            raise
        choice = resp.choices[0]
        raw_reply = choice.message.content or ""
        if _contains_raw_tool_call_xml(raw_reply):
            reply = _strip_raw_tool_call_xml(raw_reply)
            if not reply:
                rewrite_msgs = list(converge_msgs) + [
                    {
                        "role": "user",
                        "content": "请直接用中文自然语言发表你的推理看法，不要输出任何标签或代码。",
                    }
                ]
                rewrite_kw = self._request_kwargs(
                    rewrite_msgs, tools=False, stream=False
                )
                try:
                    resp2, _ = _create_with_vision_fallback(
                        self.client, rewrite_kw, self.config
                    )
                    reply = _strip_raw_tool_call_xml(
                        resp2.choices[0].message.content or ""
                    )
                except Exception:
                    reply = ""
        else:
            reply = raw_reply
        usage = getattr(resp, "usage", None)
        self._observe_usage(used_kw["messages"], used_kw.get("tools"), usage)
        record_response_done(
            self.actor,
            followup_kind,
            cid,
            reply,
            finish_reason=getattr(choice, "finish_reason", None),
            reasoning_content=getattr(choice.message, "reasoning_content", None) or "",
            usage=usage,
        )
        if reply and any(part.strip() for part in reply_parts) and not reply.startswith("\n"):
            sep = "\n\n"
            reply_parts.append(sep)
            if on_token:
                for ch in sep:
                    on_token(ch)
        if on_token:
            for ch in reply:
                on_token(ch)
        reply_parts.append(reply)
        return "".join(reply_parts)

    def chat(self, history: List[Dict[str, Any]], current_act: int,
             extra_user_messages: Optional[List[Dict[str, Any]]] = None,
             *,
             chapter_events_in_history: bool = False) -> str:
        """单轮玩家发言（非流式，支持轻量化工具调用）。"""
        self.last_yield_reason = None
        prepared_base = self.build_messages(
            history,
            current_act,
            extra_user_messages=extra_user_messages,
            mutate=True,
            chapter_events_in_history=chapter_events_in_history,
        )
        return self._run_non_stream_loop(
            prepared_base,
            current_act,
            request_kind="chat",
            followup_kind="chat_followup",
        )

    def stream_chat(self, history: List[Dict[str, Any]], current_act: int,
                    on_token: Callable[[str], None],
                    extra_user_messages: Optional[List[Dict[str, Any]]] = None,
                    cancel_event: Optional[threading.Event] = None,
                    *,
                    chapter_events_in_history: bool = False) -> str:
        """单轮玩家发言（流式，支持最多 PLAYER_TOOL_MAX_ROUNDS 轮轻量化工具调用）。"""
        self.last_yield_reason = None
        prepared_base = self.build_messages(
            history,
            current_act,
            extra_user_messages=extra_user_messages,
            mutate=True,
            chapter_events_in_history=chapter_events_in_history,
        )
        conversation: List[Dict[str, Any]] = []
        reply_parts: List[str] = []
        emitted_any = False
        parent_call_id = ""
        max_rounds = PLAYER_TOOL_MAX_ROUNDS if self.enable_tools else 1

        for round_index in range(max_rounds):
            if cancel_event is not None and cancel_event.is_set():
                return "".join(reply_parts)
            msgs = list(prepared_base) + list(conversation)
            kw = self._request_kwargs(
                msgs, tools=self.enable_tools, stream=True
            )
            if round_index == 0:
                cid = record_request(self.actor, "stream", kw)
                parent_call_id = cid
            else:
                cid = record_tool_followup(
                    self.actor,
                    "stream_followup",
                    kw,
                    call_id_parent=parent_call_id,
                    followup_index=round_index,
                )

            needs_sep = any(part.strip() for part in reply_parts)

            def stream_token(token: str) -> None:
                nonlocal emitted_any, needs_sep
                if needs_sep and token and not token.startswith("\n"):
                    needs_sep = False
                    reply_parts.append("\n\n")
                    on_token("\n\n")
                else:
                    needs_sep = False
                emitted_any = True
                on_token(token)

            retry_attempt = 0
            while True:
                round_emitted = False

                def _round_stream_token(token: str) -> None:
                    nonlocal round_emitted
                    round_emitted = True
                    stream_token(token)

                try:
                    stream_iter, degraded = _create_with_vision_fallback(
                        self.client, kw, self.config
                    )
                    if degraded:
                        conversation = strip_multimodal_images(conversation)
                        prepared_base = strip_multimodal_images(prepared_base)
                    (
                        accumulated,
                        reasoning_content,
                        finish_reason,
                        tool_calls,
                        usage,
                    ) = HostAgent._consume_stream(
                        HostAgent,  # type: ignore[arg-type]
                        stream_iter,
                        _round_stream_token,
                        cancel_event=cancel_event,
                    )
                    break
                except Exception as exc:
                    if (
                        not round_emitted
                        and retry_attempt < EMPTY_UPSTREAM_MAX_RETRIES
                        and _is_retryable_empty_upstream_error(exc)
                        and (cancel_event is None or not cancel_event.is_set())
                    ):
                        retry_attempt += 1
                        time.sleep(_EMPTY_UPSTREAM_BACKOFF_S)
                        continue
                    record_response_done(
                        self.actor,
                        "stream" if round_index == 0 else "stream_followup",
                        cid,
                        "",
                        error=exc,
                    )
                    if (
                        round_index == 0
                        and not emitted_any
                        and self.enable_tools
                        and _should_fallback_stream_to_non_stream(exc)
                    ):
                        return self._run_non_stream_loop(
                            prepared_base,
                            current_act,
                            on_token=on_token,
                            request_kind="stream_fallback",
                            followup_kind="stream_fallback_followup",
                        )
                    raise

            self._observe_usage(kw["messages"], kw.get("tools"), usage)
            record_response_done(
                self.actor,
                "stream" if round_index == 0 else "stream_followup",
                cid,
                accumulated,
                finish_reason=finish_reason,
                tool_calls=tool_calls or None,
                reasoning_content=reasoning_content,
                usage=usage,
            )
            reply_parts.append(accumulated)

            if (
                not tool_calls
                or not self.enable_tools
                or (cancel_event is not None and cancel_event.is_set())
            ):
                return "".join(reply_parts)

            conversation.append(
                HostAgent._assistant_tool_message(
                    accumulated, reasoning_content, tool_calls
                )
            )
            tool_messages, yield_reason = self._execute_player_tool_calls(
                tool_calls, current_act
            )
            conversation.extend(tool_messages)
            if yield_reason is not None:
                self.last_yield_reason = yield_reason
                return "".join(reply_parts)

        # 达到工具轮次上限：优先保留 tools + tool_choice="none" 维持 KV 缓存，并附加收束提示防止裸吐 <tool_call> XML
        converge_msgs = list(prepared_base) + list(conversation) + [
            {"role": "user", "content": _TOOL_CAP_CONVERGE_PROMPT}
        ]
        kw_with_tools = self._request_kwargs(
            converge_msgs, tools=self.enable_tools, stream=True
        )
        kw_no_tools = self._request_kwargs(converge_msgs, tools=False, stream=True)
        cid = record_tool_followup(
            self.actor,
            "stream_followup",
            kw_with_tools,
            call_id_parent=parent_call_id,
            followup_index=PLAYER_TOOL_MAX_ROUNDS + 1,
        )
        needs_sep = any(part.strip() for part in reply_parts)

        def emit_clean(text: str) -> None:
            nonlocal needs_sep
            if not text:
                return
            if needs_sep and not text.startswith("\n"):
                needs_sep = False
                reply_parts.append("\n\n")
                on_token("\n\n")
            else:
                needs_sep = False
            on_token(text)

        retry_attempt = 0
        while True:
            try:
                stream_iter, _degraded, used_kw = _create_convergence_call(
                    self.client, kw_with_tools, kw_no_tools, self.config
                )
                final, final_reasoning, finish_reason, _, usage = HostAgent._consume_stream(
                    HostAgent,  # type: ignore[arg-type]
                    stream_iter,
                    lambda _tok: None,
                    cancel_event=cancel_event,
                )
                break
            except Exception as exc:
                if (
                    retry_attempt < EMPTY_UPSTREAM_MAX_RETRIES
                    and _is_retryable_empty_upstream_error(exc)
                    and (cancel_event is None or not cancel_event.is_set())
                ):
                    retry_attempt += 1
                    time.sleep(_EMPTY_UPSTREAM_BACKOFF_S)
                    continue
                record_response_done(
                    self.actor, "stream_followup", cid, "", error=exc
                )
                raise

        if _contains_raw_tool_call_xml(final):
            final = _strip_raw_tool_call_xml(final)
            if not final and (cancel_event is None or not cancel_event.is_set()):
                # 兜底：若模型仅输出了工具标签，强制以无工具纯文本重写一次，避免空白或污染公屏
                rewrite_msgs = list(converge_msgs) + [
                    {
                        "role": "user",
                        "content": "请直接用中文自然语言发表你的推理看法，不要输出任何标签或代码。",
                    }
                ]
                rewrite_kw = self._request_kwargs(
                    rewrite_msgs, tools=False, stream=True
                )
                try:
                    stream_iter2, _ = _create_with_vision_fallback(
                        self.client, rewrite_kw, self.config
                    )
                    final2, _, _, _, _ = HostAgent._consume_stream(
                        HostAgent,  # type: ignore[arg-type]
                        stream_iter2,
                        lambda _tok: None,
                        cancel_event=cancel_event,
                    )
                    final = _strip_raw_tool_call_xml(final2)
                except Exception:
                    final = ""

        self._observe_usage(used_kw["messages"], used_kw.get("tools"), usage)
        record_response_done(
            self.actor,
            "stream_followup",
            cid,
            final,
            finish_reason=finish_reason,
            reasoning_content=final_reasoning,
            usage=usage,
        )
        emit_clean(final)
        reply_parts.append(final)
        return "".join(reply_parts)
