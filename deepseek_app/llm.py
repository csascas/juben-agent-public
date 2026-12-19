"""LLM 客户端构造、分层模型路由与供应商能力自适应兼容层。

支持：
1. 三档可选模型路由（host / player / utility），未配置覆盖项时无缝复用主客户端。
2. 供应商方言识别（auto / deepseek / openai / compatible）：自动适配
   ``extra_body.thinking``、``reasoning_effort`` 与 ``stream_options.include_usage``。
3. 首次遇到参数不兼容的 400/422 错误时自动降级并缓存该端点的能力标记，避免反复报错。
"""
from __future__ import annotations

import hashlib
import threading
import time
from dataclasses import dataclass
from typing import Any, Dict, List, Mapping, Optional, Sequence, Tuple
from urllib.parse import urlparse

import httpx
from openai import OpenAI

from .api_log import classify_error, public_error_message
from .config import VALID_API_DIALECTS, resolve_tier_config

_OPENAI_REASONING_EFFORTS = frozenset({"low", "medium", "high"})

_CAP_LOCK = threading.Lock()
# (normalized_base_url, normalized_model) -> {"extra_thinking": bool, "reasoning_effort": bool, "stream_options": bool}
_CAPABILITY_CACHE: Dict[Tuple[str, str], Dict[str, bool]] = {}

_HEALTH_LOCK = threading.Lock()
# fingerprint -> {"api_status": str, "api_error_code": str, "api_error_message": str, "api_checked_at": float}
_PROVIDER_HEALTH: Dict[str, Dict[str, Any]] = {}
_ACCOUNT_HEALTH: Dict[str, Dict[str, Any]] = {}


def _config_fingerprint(config: Optional[Mapping[str, Any]]) -> str:
    cfg = config or {}
    base_url = str(cfg.get("base_url") or "").strip().rstrip("/").lower()
    api_key = str(cfg.get("api_key") or "").strip()
    model = str(cfg.get("model") or "").strip().lower()
    if not (base_url or api_key or model):
        return ""
    raw = f"{base_url}\x00{api_key}\x00{model}".encode("utf-8")
    return hashlib.sha256(raw).hexdigest()


def _account_fingerprint(config: Optional[Mapping[str, Any]]) -> str:
    cfg = config or {}
    base_url = str(cfg.get("base_url") or "").strip().rstrip("/").lower()
    api_key = str(cfg.get("api_key") or "").strip()
    if not (base_url or api_key):
        return ""
    raw = f"{base_url}\x00{api_key}".encode("utf-8")
    return hashlib.sha256(raw).hexdigest()


def clear_provider_health(config: Optional[Mapping[str, Any]] = None) -> None:
    """Clear tracked upstream health status (all entries, or just for ``config``)."""
    with _HEALTH_LOCK:
        if config is None:
            _PROVIDER_HEALTH.clear()
            _ACCOUNT_HEALTH.clear()
            return
        fp = _config_fingerprint(config)
        afp = _account_fingerprint(config)
        if fp:
            _PROVIDER_HEALTH.pop(fp, None)
        if afp:
            _ACCOUNT_HEALTH.pop(afp, None)


def record_provider_success(config: Optional[Mapping[str, Any]]) -> None:
    """Mark the upstream provider config as verified healthy."""
    fp = _config_fingerprint(config)
    afp = _account_fingerprint(config)
    if not fp and not afp:
        return
    entry = {
        "api_status": "ok",
        "api_error_code": "",
        "api_error_message": "",
        "api_checked_at": time.time(),
    }
    with _HEALTH_LOCK:
        if fp:
            _PROVIDER_HEALTH[fp] = dict(entry)
        if afp:
            _ACCOUNT_HEALTH.pop(afp, None)


def record_provider_error(
    error: Any,
    config: Optional[Mapping[str, Any]],
    *,
    strict: bool = False,
) -> Tuple[str, str]:
    """Classify an upstream error and record key/quota failures into runtime health state.

    When ``strict=False`` (passive observation during turns), only persistent credential/quota
    failures (``authentication_error`` / ``insufficient_quota``) flip the global health status.
    When ``strict=True`` (explicit connection probe), any failure is recorded.
    Returns ``(api_status, error_code)``.
    """
    code, _http_status = classify_error(error)
    message = public_error_message(error)
    if code == "authentication_error":
        api_status = "auth_error"
    elif code == "insufficient_quota":
        api_status = "quota_error"
    elif strict:
        api_status = "error"
    else:
        return "", code

    fp = _config_fingerprint(config)
    afp = _account_fingerprint(config)
    entry = {
        "api_status": api_status,
        "api_error_code": code,
        "api_error_message": message,
        "api_checked_at": time.time(),
    }
    with _HEALTH_LOCK:
        if fp:
            _PROVIDER_HEALTH[fp] = dict(entry)
        if afp and api_status in ("auth_error", "quota_error"):
            _ACCOUNT_HEALTH[afp] = dict(entry)
    return api_status, code


def get_provider_health(
    config: Optional[Mapping[str, Any]],
    client: Any = None,
) -> Dict[str, Any]:
    """Return the current runtime upstream health snapshot for ``config``."""
    cfg = config or {}
    model = str(cfg.get("model") or "").strip()
    configured = bool(client is not None and model)
    if not configured:
        return {
            "api_status": "unconfigured",
            "api_error_code": "",
            "api_error_message": "",
            "api_checked_at": 0.0,
        }
    fp = _config_fingerprint(cfg)
    afp = _account_fingerprint(cfg)
    with _HEALTH_LOCK:
        acct = dict(_ACCOUNT_HEALTH.get(afp) or {}) if afp else {}
        entry = dict(_PROVIDER_HEALTH.get(fp) or {}) if fp else {}
    # Account-level auth/quota failure overrides stale ok if newer
    if acct and acct.get("api_status") in ("auth_error", "quota_error"):
        if float(acct.get("api_checked_at") or 0.0) >= float(entry.get("api_checked_at") or 0.0):
            return acct
    if entry:
        return entry
    return {
        "api_status": "unknown",
        "api_error_code": "",
        "api_error_message": "",
        "api_checked_at": 0.0,
    }


@dataclass(frozen=True)
class ProviderProfile:
    dialect: str  # "deepseek" | "openai" | "compatible"
    supports_extra_thinking: bool
    supports_reasoning_effort: bool
    supports_stream_options: bool
    supports_consecutive_user: bool = True


def _has_consecutive_user_messages(messages: Any) -> bool:
    if not isinstance(messages, Sequence) or isinstance(messages, (str, bytes)):
        return False
    prev_user = False
    for msg in messages:
        is_user = isinstance(msg, Mapping) and msg.get("role") == "user"
        if is_user and prev_user:
            return True
        prev_user = is_user
    return False


def _content_as_parts(content: Any) -> List[Dict[str, Any]]:
    if isinstance(content, list):
        return [dict(item) if isinstance(item, Mapping) else {"type": "text", "text": str(item)} for item in content]
    text = str(content or "")
    return [{"type": "text", "text": text}] if text else []


def merge_consecutive_user_messages(
    messages: Sequence[Mapping[str, Any]],
) -> List[Dict[str, Any]]:
    """Merge adjacent ``role='user'`` messages (preserving multimodal content lists) for strict alternating gateways."""
    merged: List[Dict[str, Any]] = []
    for raw in messages or []:
        if not isinstance(raw, Mapping):
            continue
        item = dict(raw)
        if item.get("role") == "user" and merged and merged[-1].get("role") == "user":
            prev_content = merged[-1].get("content")
            cur_content = item.get("content")
            if isinstance(prev_content, str) and isinstance(cur_content, str):
                if prev_content and cur_content:
                    merged[-1]["content"] = f"{prev_content}\n\n{cur_content}"
                else:
                    merged[-1]["content"] = prev_content or cur_content
            else:
                merged[-1]["content"] = _content_as_parts(prev_content) + _content_as_parts(cur_content)
        else:
            merged.append(item)
    return merged


def _cache_key(base_url: str, model: str) -> Tuple[str, str]:
    return (
        str(base_url or "").strip().rstrip("/").lower(),
        str(model or "").strip().lower(),
    )


def clear_provider_capability_cache() -> None:
    """Clear cached endpoint capability downgrades (mainly for unit tests)."""
    with _CAP_LOCK:
        _CAPABILITY_CACHE.clear()


def _detect_dialect(base_url: str, model: str, api_dialect: str = "auto") -> str:
    explicit = str(api_dialect or "auto").strip().lower()
    if explicit in ("deepseek", "openai", "compatible"):
        return explicit

    host = (urlparse(str(base_url or "").strip()).hostname or "").lower()
    model_l = str(model or "").strip().lower()

    if "deepseek" in host or model_l.startswith("deepseek"):
        return "deepseek"
    if (
        host.endswith("openai.com")
        or host.endswith("openai.azure.com")
        or model_l.startswith(("gpt-", "o1", "o3", "o4", "chatgpt-"))
    ):
        return "openai"
    # 留空 base_url/model 时（例如本地测试 stub），保持历史 DeepSeek 默认行为
    if not host and not model_l:
        return "deepseek"
    return "compatible"


_COMPATIBLE_THINKING_MARKERS = (
    "mimo",
    "thinking",
    "reasoner",
    "r1",
    "qwq",
    "qwen3",
    "kimi-k2",
    "glm-4.5",
    "glm-4.6",
    "minimax-m1",
)


def resolve_provider_profile(
    base_url: str = "",
    model: str = "",
    api_dialect: str = "auto",
) -> ProviderProfile:
    """Resolve effective provider capabilities, combining static dialect + runtime downgrades."""
    dialect = _detect_dialect(base_url, model, api_dialect)
    model_l = str(model or "").strip().lower()

    if dialect == "deepseek":
        extra_thinking = True
        reasoning_effort = False
        stream_options = True
    elif dialect == "openai":
        extra_thinking = False
        reasoning_effort = model_l.startswith(("o1", "o3", "o4", "gpt-5"))
        stream_options = True
    else:
        extra_thinking = any(marker in model_l for marker in _COMPATIBLE_THINKING_MARKERS)
        reasoning_effort = False
        stream_options = True

    key = _cache_key(base_url, model)
    with _CAP_LOCK:
        overrides = dict(_CAPABILITY_CACHE.get(key) or {})

    if "extra_thinking" in overrides:
        extra_thinking = bool(overrides["extra_thinking"])
    if "reasoning_effort" in overrides:
        reasoning_effort = bool(overrides["reasoning_effort"])
    if "stream_options" in overrides:
        stream_options = bool(overrides["stream_options"])
    consecutive_user = bool(overrides.get("consecutive_user", True))

    return ProviderProfile(
        dialect=dialect,
        supports_extra_thinking=extra_thinking,
        supports_reasoning_effort=reasoning_effort,
        supports_stream_options=stream_options,
        supports_consecutive_user=consecutive_user,
    )


def mark_provider_capability(
    base_url: str,
    model: str,
    capability: str,
    supported: bool,
) -> None:
    key = _cache_key(base_url, model)
    with _CAP_LOCK:
        entry = _CAPABILITY_CACHE.setdefault(key, {})
        entry[str(capability)] = bool(supported)


def _normalize_openai_effort(raw_effort: str) -> str:
    effort = str(raw_effort or "").strip().lower()
    if effort in _OPENAI_REASONING_EFFORTS:
        return effort
    if effort in ("xhigh", "max"):
        return "high"
    return "medium"


def adapt_chat_kwargs(
    kw: Mapping[str, Any],
    *,
    config: Optional[Mapping[str, Any]] = None,
    base_url: str = "",
    api_dialect: str = "auto",
    thinking: Optional[str] = None,
    reasoning_effort: Optional[str] = None,
) -> Dict[str, Any]:
    """Adapt ``chat.completions.create`` kwargs to the target provider profile."""
    cfg = config or {}
    eff_base_url = str(base_url or cfg.get("base_url") or "")
    eff_dialect = str(
        api_dialect
        if api_dialect and api_dialect != "auto"
        else (cfg.get("api_dialect") or "auto")
    ).strip().lower()
    if eff_dialect not in VALID_API_DIALECTS:
        eff_dialect = "auto"

    out = dict(kw)
    model = str(out.get("model") or cfg.get("model") or "")
    profile = resolve_provider_profile(eff_base_url, model, eff_dialect)

    # Extract requested thinking / effort intent from either arguments or existing extra_body
    existing_extra = out.get("extra_body")
    extra_dict = dict(existing_extra) if isinstance(existing_extra, Mapping) else {}
    raw_thinking_cfg = extra_dict.get("thinking")
    if thinking is None:
        if isinstance(raw_thinking_cfg, Mapping) and raw_thinking_cfg.get("type"):
            req_thinking = str(raw_thinking_cfg.get("type"))
        else:
            req_thinking = str(cfg.get("thinking") or "disabled")
    else:
        req_thinking = str(thinking)
    if reasoning_effort is None:
        if isinstance(raw_thinking_cfg, Mapping) and raw_thinking_cfg.get("effort"):
            req_effort = str(raw_thinking_cfg.get("effort"))
        else:
            req_effort = str(cfg.get("reasoning_effort") or "")
    else:
        req_effort = str(reasoning_effort)

    req_thinking_enabled = req_thinking.strip().lower() == "enabled"

    # Adapt thinking / reasoning_effort
    if profile.supports_extra_thinking:
        thinking_payload: Dict[str, Any] = {
            "type": "enabled" if req_thinking_enabled else "disabled"
        }
        if req_thinking_enabled and req_effort:
            thinking_payload["effort"] = req_effort
        extra_dict["thinking"] = thinking_payload
        out["extra_body"] = extra_dict
        out.pop("reasoning_effort", None)
    else:
        extra_dict.pop("thinking", None)
        if extra_dict:
            out["extra_body"] = extra_dict
        else:
            out.pop("extra_body", None)
        if profile.supports_reasoning_effort and req_thinking_enabled:
            out["reasoning_effort"] = _normalize_openai_effort(req_effort)
        else:
            out.pop("reasoning_effort", None)

    # Adapt stream_options
    if out.get("stream"):
        if profile.supports_stream_options:
            out.setdefault("stream_options", {"include_usage": True})
        else:
            out.pop("stream_options", None)
    else:
        out.pop("stream_options", None)

    # Adapt consecutive user messages for strict alternating-role gateways (only after cached downgrade)
    if not profile.supports_consecutive_user and _has_consecutive_user_messages(
        out.get("messages")
    ):
        out["messages"] = merge_consecutive_user_messages(out["messages"])

    return out


def _detect_unsupported_capability(exc: Exception, kw: Mapping[str, Any]) -> Optional[str]:
    """Identify which optional provider field triggered a 400/422 error."""
    raw_status = getattr(exc, "status_code", None)
    try:
        http_status = int(raw_status) if raw_status is not None else None
    except (TypeError, ValueError):
        http_status = None
    type_name = type(exc).__name__.lower()
    is_client_param_err = (
        http_status in (400, 422)
        or "badrequest" in type_name
        or "unprocessable" in type_name
    )
    if not is_client_param_err:
        return None

    text = str(exc).lower()
    if "stream_options" in kw and (
        "stream_options" in text or "include_usage" in text
    ):
        return "stream_options"

    extra = kw.get("extra_body")
    has_extra_thinking = isinstance(extra, Mapping) and "thinking" in extra
    if has_extra_thinking and (
        "thinking" in text
        or "extra_body" in text
        or "unknown field" in text
        or "unrecognized" in text
        or "extra_forbidden" in text
        or "additional properties" in text
        or "not permitted" in text
    ):
        return "extra_thinking"

    if "reasoning_effort" in kw and (
        "reasoning_effort" in text
        or "unrecognized" in text
        or "unsupported parameter" in text
        or "unknown" in text
    ):
        return "reasoning_effort"

    if _has_consecutive_user_messages(kw.get("messages")) and (
        "conversation roles must alternate" in text
        or "roles must alternate" in text
        or "alternate user/assistant" in text
        or "alternate between user and assistant" in text
        or "consecutive user" in text
        or "adjacent user" in text
        or "two user messages" in text
        or "multiple user messages in a row" in text
        or "user messages cannot be consecutive" in text
        or ("must alternate" in text and ("user" in text or "role" in text))
        or ("cannot follow" in text and "user" in text)
        or ("不能连续" in text and "user" in text)
        or ("交替" in text and ("user" in text or "角色" in text))
    ):
        return "consecutive_user"

    return None


def create_chat_completion(
    client: Any,
    kw: Mapping[str, Any],
    *,
    config: Optional[Mapping[str, Any]] = None,
    base_url: str = "",
    api_dialect: str = "auto",
) -> Any:
    """Invoke ``client.chat.completions.create`` with automatic provider capability adaptation.

    On a 400/422 caused by unsupported ``extra_body.thinking``, ``reasoning_effort``,
    or ``stream_options``, caches the downgrade for ``(base_url, model)`` and retries cleanly.
    """
    cfg = config or {}
    eff_base_url = str(base_url or cfg.get("base_url") or "")
    eff_dialect = str(
        api_dialect
        if api_dialect and api_dialect != "auto"
        else (cfg.get("api_dialect") or "auto")
    ).strip().lower()
    current_kw = adapt_chat_kwargs(
        kw,
        config=cfg,
        base_url=eff_base_url,
        api_dialect=eff_dialect,
    )
    model = str(current_kw.get("model") or cfg.get("model") or "")

    health_cfg = {
        "base_url": eff_base_url,
        "api_key": str(cfg.get("api_key") or ""),
        "model": model,
    }
    for _attempt in range(5):
        try:
            result = client.chat.completions.create(**current_kw)
            record_provider_success(health_cfg)
            return result
        except Exception as exc:
            cap = _detect_unsupported_capability(exc, current_kw)
            if cap is None:
                record_provider_error(exc, health_cfg)
                raise
            mark_provider_capability(eff_base_url, model, cap, False)
            if cap == "stream_options":
                current_kw.pop("stream_options", None)
            elif cap == "extra_thinking":
                extra = dict(current_kw.get("extra_body") or {})
                extra.pop("thinking", None)
                if extra:
                    current_kw["extra_body"] = extra
                else:
                    current_kw.pop("extra_body", None)
            elif cap == "reasoning_effort":
                current_kw.pop("reasoning_effort", None)
            elif cap == "consecutive_user":
                current_kw["messages"] = merge_consecutive_user_messages(
                    current_kw.get("messages") or []
                )
    try:
        result = client.chat.completions.create(**current_kw)
        record_provider_success(health_cfg)
        return result
    except Exception as exc:
        record_provider_error(exc, health_cfg)
        raise


def probe_llm_connection(
    config: Mapping[str, Any],
    *,
    client: Any = None,
    timeout: float = 10.0,
) -> Dict[str, Any]:
    """Send a minimal 1-token chat completion to verify API key, quota/balance, and model."""
    resolved = resolve_tier_config(dict(config or {}), tier="host")
    api_key = str(resolved.get("api_key") or "").strip()
    model = str(resolved.get("model") or "").strip()
    base_url = str(resolved.get("base_url") or "").strip()
    if not (api_key and model and base_url):
        return {
            "ok": False,
            "api_status": "unconfigured",
            "error_code": "api_key_missing" if not api_key else "model_missing",
            "message": "请先填写完整的 Base URL、API Key 与模型名称。",
            "model": model,
            "latency_ms": 0,
        }

    probe_client = client
    if probe_client is None:
        probe_client = OpenAI(
            api_key=api_key,
            base_url=base_url,
            timeout=timeout,
            max_retries=0,
        )

    probe_cfg = dict(resolved)
    probe_cfg["thinking"] = "disabled"
    probe_cfg["reasoning_effort"] = ""
    kw: Dict[str, Any] = {
        "model": model,
        "messages": [{"role": "user", "content": "hi"}],
        "max_tokens": 1,
        "stream": False,
    }
    started = time.perf_counter()
    try:
        create_chat_completion(
            probe_client,
            kw,
            config=probe_cfg,
            base_url=base_url,
            api_dialect=str(probe_cfg.get("api_dialect") or "auto"),
        )
    except Exception as exc:
        latency_ms = max(0, int(round((time.perf_counter() - started) * 1000)))
        api_status, err_code = record_provider_error(exc, resolved, strict=True)
        return {
            "ok": False,
            "api_status": api_status or "error",
            "error_code": err_code or "upstream_error",
            "message": public_error_message(exc),
            "model": model,
            "latency_ms": latency_ms,
        }
    latency_ms = max(0, int(round((time.perf_counter() - started) * 1000)))
    record_provider_success(resolved)
    return {
        "ok": True,
        "api_status": "ok",
        "error_code": "",
        "message": "API Key、额度与模型均可用。",
        "model": model,
        "latency_ms": latency_ms,
    }


DEFAULT_LLM_TIMEOUT = httpx.Timeout(
    connect=15.0,
    read=180.0,
    write=30.0,
    pool=15.0,
)


def build_llm_client(
    config: Mapping[str, Any],
    *,
    tier: str = "host",
) -> Optional[OpenAI]:
    """构造供 Agent / 会话使用的原生 OpenAI 客户端（支持按档位解析与合理超时上限）。"""
    resolved = resolve_tier_config(dict(config or {}), tier=tier)
    api_key = str(resolved.get("api_key") or "").strip()
    model = str(resolved.get("model") or "").strip()
    base_url = str(resolved.get("base_url") or "").strip()
    if not (api_key and model and base_url):
        return None
    return OpenAI(
        api_key=api_key,
        base_url=base_url,
        timeout=DEFAULT_LLM_TIMEOUT,
        max_retries=0,
    )


def resolve_tier_client(
    primary_client: Any,
    config: Optional[Mapping[str, Any]],
    tier: str = "host",
) -> Tuple[Any, Dict[str, Any]]:
    """Return ``(client, tier_config)`` for ``tier``, reusing ``primary_client`` when endpoints match."""
    cfg = dict(config or {})
    host_cfg = resolve_tier_config(cfg, tier="host")
    tier_cfg = resolve_tier_config(cfg, tier=tier)

    if tier == "host":
        return primary_client, tier_cfg

    same_conn = (
        tier_cfg.get("base_url") == host_cfg.get("base_url")
        and tier_cfg.get("api_key") == host_cfg.get("api_key")
    )
    if same_conn:
        return primary_client, tier_cfg

    dedicated = build_llm_client(cfg, tier=tier)
    if dedicated is not None:
        return dedicated, tier_cfg
    return primary_client, host_cfg


__all__ = [
    "DEFAULT_LLM_TIMEOUT",
    "ProviderProfile",
    "adapt_chat_kwargs",
    "build_llm_client",
    "clear_provider_capability_cache",
    "clear_provider_health",
    "create_chat_completion",
    "get_provider_health",
    "mark_provider_capability",
    "probe_llm_connection",
    "record_provider_error",
    "record_provider_success",
    "resolve_provider_profile",
    "resolve_tier_client",
]
