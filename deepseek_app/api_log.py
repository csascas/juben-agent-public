"""OpenAI API 请求日志:详细请求日志与轻量 usage 日志分开落盘。

设计目标:
- debug=1 时,根目录生成 api_requests.log,记录完整 messages、tools、响应等
- 无论 debug 是否开启,都用 api_usage.log 保存每次模型调用的脱敏统计
- 单进程后台线程写文件,主线程零阻塞;写失败仅 stderr,不抛异常影响 API

用法:
    from .api_log import record_request, record_response_chunk, record_response_done
    record_request(actor="host", kind="chat", kwargs={...})
    ... 流式 chunks ...
    record_response_done(actor="host", kind="chat", reply=accumulated, finish_reason="stop")
"""
import hashlib
import json
import os
import sys
import threading
import time
import uuid
from contextlib import contextmanager
from contextvars import ContextVar
from datetime import datetime
from typing import Any, Dict, Iterator, List, Optional

# 日志文件放在项目根目录，绝对路径解析；支持环境变量覆盖，测试运行期自动隔离到临时目录
if getattr(sys, "frozen", False):
    _DEFAULT_LOG_PATH = os.path.join(os.path.dirname(os.path.abspath(sys.executable)), "api_requests.log")
else:
    _DEFAULT_LOG_PATH = os.path.join(
        os.path.dirname(os.path.dirname(os.path.abspath(__file__))),
        "api_requests.log",
    )
_RUNNING_UNDER_TEST = "unittest" in sys.modules or "pytest" in sys.modules
if _RUNNING_UNDER_TEST and not os.environ.get("JUBEN_DEBUG_LOG_PATH") and not os.environ.get("JUBEN_USAGE_LOG_PATH"):
    import atexit
    import shutil
    import tempfile

    _TEST_LOG_TMP = tempfile.mkdtemp(prefix="juben_api_log_test_")
    _LOG_PATH = os.path.join(_TEST_LOG_TMP, "api_requests.log")
    _USAGE_LOG_PATH = os.path.join(_TEST_LOG_TMP, "api_usage.log")

    def _cleanup_auto_test_logs() -> None:
        global _FILE_HANDLE, _USAGE_FILE_HANDLE
        for fh in (_FILE_HANDLE, _USAGE_FILE_HANDLE):
            try:
                if fh is not None and not fh.closed:
                    fh.close()
            except Exception:
                pass
        _FILE_HANDLE = None
        _USAGE_FILE_HANDLE = None
        shutil.rmtree(_TEST_LOG_TMP, ignore_errors=True)

    atexit.register(_cleanup_auto_test_logs)
else:
    _LOG_PATH = os.environ.get("JUBEN_DEBUG_LOG_PATH", "").strip() or _DEFAULT_LOG_PATH
    _USAGE_LOG_PATH = (
        os.environ.get("JUBEN_USAGE_LOG_PATH", "").strip()
        or os.path.join(os.path.dirname(_DEFAULT_LOG_PATH), "api_usage.log")
    )
_LOCK = threading.Lock()
_FILE_HANDLE: Optional[Any] = None
_USAGE_FILE_HANDLE: Optional[Any] = None
_CALL_META: Dict[str, Dict[str, Any]] = {}
_USAGE_PREFIX = "USAGE "
_DEBUG_ENABLED = False
_USAGE_CACHE: Dict[str, Dict[str, Any]] = {}
_USAGE_ENDPOINT = "chat.completions.create"
_USAGE_USER: ContextVar[str] = ContextVar("usage_user", default="")
_USAGE_SCOPE: ContextVar[str] = ContextVar("usage_scope", default="")
_MAX_DEBUG_LOG_BYTES = 20 * 1024 * 1024  # 20 MB 单文件轮转上限


@contextmanager
def usage_user_scope(username: str) -> Iterator[None]:
    """Attach the authenticated user to model calls made in this context."""
    token = _USAGE_USER.set(str(username or ""))
    try:
        yield
    finally:
        _USAGE_USER.reset(token)


def hash_game_scope(scope_type: str, scope_id: str) -> str:
    """将 session_id / room_id 转为脱敏短哈希，避免日志暴露原始标识符。"""
    clean_id = str(scope_id or "").strip()
    if not clean_id:
        return ""
    kind = "room" if str(scope_type or "").strip().lower() == "room" else "session"
    digest = hashlib.sha256(f"{kind}:{clean_id}".encode("utf-8")).hexdigest()[:10]
    return f"{kind}:{digest}"


@contextmanager
def usage_game_scope(scope_type: str, scope_id: str) -> Iterator[None]:
    """Attach a sanitized session/room scope hash to model calls in this context."""
    token = _USAGE_SCOPE.set(hash_game_scope(scope_type, scope_id))
    try:
        yield
    finally:
        _USAGE_SCOPE.reset(token)


def infer_provider_tier(actor: str, kind: str = "") -> str:
    """根据 actor 与调用类型推断模型路由档位（host / player / utility）。"""
    k = str(kind or "").strip().lower()
    a = str(actor or "").strip().lower()
    if k in ("note_summary", "relation_summary"):
        return "host"
    if k in ("context_compress", "chapter_digest", "turn_select") or a == "director":
        return "utility"
    if a.startswith("player"):
        return "player"
    return "host"


def _get_log_path() -> str:
    return _LOG_PATH


def _open_handle(path: Optional[str] = None):
    """惰性打开文件句柄,所有线程共享。"""
    global _FILE_HANDLE, _USAGE_FILE_HANDLE
    if path == _USAGE_LOG_PATH:
        if _USAGE_FILE_HANDLE is None or _USAGE_FILE_HANDLE.closed:
            _USAGE_FILE_HANDLE = open(_USAGE_LOG_PATH, "a", encoding="utf-8")
        return _USAGE_FILE_HANDLE
    if _FILE_HANDLE is None or _FILE_HANDLE.closed:
        _FILE_HANDLE = open(_LOG_PATH, "a", encoding="utf-8")
    return _FILE_HANDLE


def set_debug_enabled(enabled: bool) -> None:
    """设置是否记录包含完整 messages 的调试日志。"""
    global _DEBUG_ENABLED
    with _LOCK:
        _DEBUG_ENABLED = bool(enabled)


def configure_log_paths(
    *,
    debug_log_path: Optional[str] = None,
    usage_log_path: Optional[str] = None,
) -> None:
    """Safely redirect debug and usage log paths (closes any open handles)."""
    global _LOG_PATH, _USAGE_LOG_PATH, _FILE_HANDLE, _USAGE_FILE_HANDLE
    with _LOCK:
        if debug_log_path is not None:
            if _FILE_HANDLE is not None and not _FILE_HANDLE.closed:
                _FILE_HANDLE.close()
            _FILE_HANDLE = None
            _LOG_PATH = str(debug_log_path)
        if usage_log_path is not None:
            if _USAGE_FILE_HANDLE is not None and not _USAGE_FILE_HANDLE.closed:
                _USAGE_FILE_HANDLE.close()
            _USAGE_FILE_HANDLE = None
            _USAGE_LOG_PATH = str(usage_log_path)


def _sanitize_messages_for_log(messages: Any) -> Any:
    """Redact large base64 data:image URLs before serializing to api_requests.log."""
    if not isinstance(messages, list):
        return messages
    sanitized: List[Any] = []
    for msg in messages:
        if not isinstance(msg, dict) or not isinstance(msg.get("content"), list):
            sanitized.append(msg)
            continue
        new_parts: List[Any] = []
        changed = False
        for part in msg["content"]:
            if (
                isinstance(part, dict)
                and part.get("type") == "image_url"
                and isinstance(part.get("image_url"), dict)
            ):
                url = part["image_url"].get("url")
                if isinstance(url, str) and url.startswith("data:image/") and "," in url:
                    header, b64 = url.split(",", 1)
                    if len(b64) > 128:
                        new_img = dict(part["image_url"])
                        new_img["url"] = f"{header},<redacted base64 {len(b64)} chars>"
                        new_part = dict(part)
                        new_part["image_url"] = new_img
                        new_parts.append(new_part)
                        changed = True
                        continue
            new_parts.append(part)
        if changed:
            copied = dict(msg)
            copied["content"] = new_parts
            sanitized.append(copied)
        else:
            sanitized.append(msg)
    return sanitized


def _safe_json(obj: Any) -> str:
    """尽量把对象序列化;不可序列化的就降级为 repr。"""
    try:
        return json.dumps(obj, ensure_ascii=False, indent=2, default=str)
    except Exception:
        return repr(obj)


def _safe_json_line(obj: Any) -> str:
    """序列化成单行 JSON，便于统计代码逐行解析。"""
    try:
        return json.dumps(obj, ensure_ascii=False, separators=(",", ":"), default=str)
    except Exception:
        return "{}"


def _as_mapping(value: Any) -> Dict[str, Any]:
    """兼容 OpenAI SDK 对象和普通字典。"""
    if value is None:
        return {}
    if isinstance(value, dict):
        return value
    dump = getattr(value, "model_dump", None)
    if callable(dump):
        try:
            data = dump(exclude_none=False)
            if isinstance(data, dict):
                return data
        except Exception:
            pass
    try:
        data = vars(value)
    except TypeError:
        return {}
    return data if isinstance(data, dict) else {}


def _as_non_negative_int(value: Any) -> Optional[int]:
    if value is None or isinstance(value, bool):
        return None
    try:
        number = int(value)
    except (TypeError, ValueError, OverflowError):
        return None
    return max(0, number)


def _first_int(mapping: Dict[str, Any], *keys: str) -> Optional[int]:
    for key in keys:
        value = _as_non_negative_int(mapping.get(key))
        if value is not None:
            return value
    return None


def normalize_usage(usage: Any) -> Optional[Dict[str, int]]:
    """把供应商 usage 统一为 input/output/cache input/total。

    - DeepSeek: prompt_tokens 包含 prompt_cache_hit_tokens；
    - OpenAI 风格: prompt_tokens_details.cached_tokens 是命中量；
    - input_tokens 返回“新增输入”（缓存未命中），便于与缓存输入直接相加。
    """
    raw = _as_mapping(usage)
    if not raw:
        return None

    details = _as_mapping(
        raw.get("prompt_tokens_details") or raw.get("input_tokens_details")
    )
    normalized_input = (
        "cache_input_tokens" in raw and "prompt_tokens" not in raw
    )
    prompt_total = _first_int(raw, "prompt_tokens", "input_tokens")
    output_tokens = _first_int(
        raw, "completion_tokens", "output_tokens"
    )
    cache_input_tokens = _first_int(
        raw,
        "prompt_cache_hit_tokens",
        "cache_read_input_tokens",
        "cached_tokens",
        "cache_input_tokens",
    )
    if cache_input_tokens is None:
        cache_input_tokens = _first_int(details, "cached_tokens")

    miss_input_tokens = _first_int(raw, "prompt_cache_miss_tokens")
    if miss_input_tokens is None and normalized_input:
        miss_input_tokens = _first_int(raw, "input_tokens")
    if miss_input_tokens is None and prompt_total is not None:
        miss_input_tokens = max(0, prompt_total - (cache_input_tokens or 0))

    if (
        prompt_total is None
        and miss_input_tokens is None
        and output_tokens is None
        and cache_input_tokens is None
    ):
        return None

    input_tokens = miss_input_tokens
    if input_tokens is None:
        input_tokens = prompt_total or 0
    output_tokens = output_tokens or 0
    cache_input_tokens = cache_input_tokens or 0
    total_tokens = _first_int(raw, "total_tokens")
    if total_tokens is None:
        total_tokens = (
            (prompt_total if prompt_total is not None else input_tokens + cache_input_tokens)
            + output_tokens
        )

    return {
        "input_tokens": input_tokens,
        "output_tokens": output_tokens,
        "cache_input_tokens": cache_input_tokens,
        "total_tokens": total_tokens,
    }


def _truncate(s: str, n: int = 8000) -> str:
    """响应内容可能很长,日志里做个软截断方便人眼扫。完整版可看 JSON 文件。"""
    if len(s) <= n:
        return s
    return s[:n] + f"\n... (truncated, total {len(s)} chars)"


def _rotate_debug_log_if_needed() -> None:
    global _FILE_HANDLE
    try:
        if os.path.exists(_LOG_PATH) and os.path.getsize(_LOG_PATH) >= _MAX_DEBUG_LOG_BYTES:
            if _FILE_HANDLE is not None and not _FILE_HANDLE.closed:
                _FILE_HANDLE.close()
            _FILE_HANDLE = None
            os.replace(_LOG_PATH, f"{_LOG_PATH}.1")
    except OSError:
        pass


def _write_line(line: str, path: Optional[str] = None) -> None:
    """后台写文件;失败仅 print。"""
    try:
        with _LOCK:
            if path is None or path == _LOG_PATH:
                _rotate_debug_log_if_needed()
            fh = _open_handle(path)
            fh.write(line)
            fh.write("\n")
            fh.flush()
    except Exception as e:
        print(f"[api_log] 写日志失败:{e}", file=sys.stderr)


def _now_str() -> str:
    return datetime.now().strftime("%Y-%m-%d %H:%M:%S.%f")[:-3]


_QUOTA_ERROR_MARKERS = (
    "insufficient_quota",
    "insufficient balance",
    "insufficient_balance",
    "exceeded your current quota",
    "quota exceeded",
    "out of quota",
    "credit balance",
    "balance is too low",
    "billing_not_active",
    "account_deactivated",
    "payment required",
    "arrears",
    "余额不足",
    "额度不足",
    "欠费",
)

_AUTH_ERROR_MARKERS = (
    "invalid_api_key",
    "incorrect api key",
    "invalid api key",
    "authentication fails",
    "authentication_error",
    "unauthorized",
    "api key is invalid",
    "api key expired",
    "token expired",
)


def classify_error(error: Any) -> tuple[str, Optional[int]]:
    """把上游异常归类为稳定的公开错误码，不暴露异常正文。"""
    if error is None:
        return "", None

    raw_status = getattr(error, "status_code", None)
    try:
        http_status = int(raw_status) if raw_status is not None else None
    except (TypeError, ValueError, OverflowError):
        http_status = None

    type_name = type(error).__name__.lower()
    text = str(error).lower()

    # 余额/额度不足（如 DeepSeek 402 Insufficient Balance、OpenAI 429 insufficient_quota）
    if http_status == 402 or any(marker in text for marker in _QUOTA_ERROR_MARKERS):
        return "insufficient_quota", http_status
    # API Key 无效 / 过期 / 鉴权失败（401 / 403 / AuthenticationError）
    if (
        http_status in (401, 403)
        or "authentication" in type_name
        or "permissiondenied" in type_name
        or any(marker in text for marker in _AUTH_ERROR_MARKERS)
    ):
        return "authentication_error", http_status
    if http_status == 429 or "ratelimit" in type_name:
        return "rate_limited", http_status
    if "timeout" in type_name or "timed out" in text:
        return "timeout", http_status
    if "connection" in type_name or "connecterror" in type_name:
        return "connection_error", http_status
    if http_status is not None and 400 <= http_status < 500:
        return "request_error", http_status
    return "upstream_error", http_status


_classify_error = classify_error


_PUBLIC_ERROR_MESSAGES = {
    "insufficient_quota": "模型账号余额或额度不足，请充值或更换可用 API Key。",
    "rate_limited": "模型服务当前请求过于频繁，请稍后重试。",
    "timeout": "模型服务响应超时，请稍后重试。",
    "connection_error": "无法连接到模型服务，请检查网络或接口配置。",
    "authentication_error": "API Key 无效或已失效，请在「设置」中检查并更新 API Key。",
    "request_error": "模型请求参数被拒绝，请检查模型配置或稍后重试。",
    "upstream_error": "模型服务暂时不可用，请稍后重试。",
}


def public_error_message(error: Any) -> str:
    """将底层异常转为脱敏的公开错误提示，避免向前端泄露敏感内部信息。"""
    code, _status = classify_error(error)
    return _PUBLIC_ERROR_MESSAGES.get(code, "服务内部异常，请稍后重试。")


def get_log_path() -> str:
    return _LOG_PATH


def get_usage_log_path() -> str:
    return _USAGE_LOG_PATH


# ==================== 主接口 ====================

def record_request(
    actor: str,
    kind: str,
    kwargs: Dict[str, Any],
    *,
    provider_tier: Optional[str] = None,
) -> str:
    """开始记录一次 API 请求。

    actor: "host" / "playerN" / "director" / "single_chat"
    kind: "chat"(含 tools/普通非流式) / "stream"(流式阶段1) / "stream_final"(流式阶段2/tool-call后续)
    kwargs: 准备发给 client.chat.completions.create(...) 的字典

    返回 call_id(用于后续 chunk 拼接到同一次请求)。
    """
    call_id = uuid.uuid4().hex[:12]
    model = kwargs.get("model")
    tier = str(provider_tier or infer_provider_tier(actor, kind)).strip().lower()
    with _LOCK:
        _CALL_META[call_id] = {
            "actor": actor,
            "kind": kind,
            "model": model,
            "username": _USAGE_USER.get(),
            "scope_id": _USAGE_SCOPE.get(),
            "provider_tier": tier,
            "started_at": _now_str(),
            "started_monotonic": time.perf_counter(),
        }
    if not _DEBUG_ENABLED:
        return call_id

    ts = _now_str()
    # 只挑我们要看的字段,避免把 stream iterator 或大体积 base64 图片原文写入日志
    payload = {
        "model": model,
        "messages": _sanitize_messages_for_log(kwargs.get("messages")),
        "tools": kwargs.get("tools"),
        "temperature": kwargs.get("temperature"),
        "max_tokens": kwargs.get("max_tokens"),
        "top_p": kwargs.get("top_p"),
        "stream": kwargs.get("stream", False),
        "stream_options": kwargs.get("stream_options"),
        "extra_body": kwargs.get("extra_body"),
    }
    msg_count = len(payload.get("messages") or [])

    sep = "=" * 80
    block = (
        f"\n{sep}\n"
        f"[{ts}] REQUEST call_id={call_id} actor={actor} kind={kind}\n"
        f"model={payload['model']} stream={payload['stream']} messages={msg_count}\n"
        f"--- kwargs (key fields) ---\n{_safe_json(payload)}\n"
    )
    _write_line(block)
    return call_id


def record_response_chunk(actor: str, call_id: str, chunk_text: str) -> None:
    """流式 chunk:只累计到一个临时区,完成时由 record_response_done 统一写。"""
    if not _DEBUG_ENABLED:
        return
    # 为避免日志爆炸,中间 chunk 不逐条写,只在 done 时合并。
    _pending_chunks.setdefault(call_id, []).append(chunk_text)


def record_response_done(actor: str, kind: str, call_id: str,
                         reply: str, finish_reason: Optional[str] = None,
                         tool_calls: Optional[List[Dict[str, Any]]] = None,
                         error: Any = None,
                         reasoning_content: Optional[str] = None,
                         usage: Any = None,
                         compaction_saved_tokens: int = 0) -> None:
    """记录一次 API 响应结束(成功或失败)。"""
    ts = _now_str()
    chunks = _pending_chunks.pop(call_id, [])
    with _LOCK:
        call_meta = _CALL_META.pop(call_id, {})

    normalized_usage = normalize_usage(usage)
    error_code, http_status = _classify_error(error)
    started_monotonic = call_meta.get("started_monotonic")
    latency_ms = None
    if isinstance(started_monotonic, (int, float)):
        latency_ms = max(
            0,
            int(round((time.perf_counter() - started_monotonic) * 1000)),
        )
    token_usage = normalized_usage or {
        "input_tokens": 0,
        "output_tokens": 0,
        "cache_input_tokens": 0,
        "total_tokens": 0,
    }
    usage_record = {
        "timestamp": ts,
        "started_at": str(call_meta.get("started_at") or ts),
        "call_id": call_id,
        "endpoint": _USAGE_ENDPOINT,
        "username": str(call_meta.get("username") or ""),
        "scope_id": str(call_meta.get("scope_id") or _USAGE_SCOPE.get() or ""),
        "provider_tier": str(
            call_meta.get("provider_tier") or infer_provider_tier(actor, kind)
        ),
        "actor": actor,
        "kind": kind,
        "model": call_meta.get("model") or "",
        "status": "error" if error is not None else "success",
        "error_code": error_code,
        "http_status": http_status,
        "latency_ms": latency_ms,
        "usage_available": normalized_usage is not None,
        "compaction_saved_tokens": max(0, int(compaction_saved_tokens or 0)),
        **token_usage,
    }
    _write_line(_safe_json_line(usage_record), _USAGE_LOG_PATH)

    if not _DEBUG_ENABLED:
        return

    parts: List[str] = [
        f"[{ts}] RESPONSE call_id={call_id} actor={actor} kind={kind}",
    ]
    if error:
        parts.append(f"ERROR: {str(error)}")
    else:
        parts.append(f"finish_reason={finish_reason!r}")
        if normalized_usage is not None:
            usage_record = {
                "timestamp": ts,
                "call_id": call_id,
                "actor": actor,
                "kind": kind,
                "model": call_meta.get("model") or "",
                **normalized_usage,
            }
            parts.append(_USAGE_PREFIX + _safe_json_line(usage_record))
        if tool_calls:
            parts.append("tool_calls:")
            parts.append(_safe_json(tool_calls))
        if reasoning_content:
            parts.append(f"reasoning_content({len(reasoning_content)} chars):")
            parts.append(_truncate(reasoning_content))
        parts.append(f"reply({len(reply or '')} chars):")
        parts.append(_truncate(reply or ""))
    _write_line("\n".join(parts) + "\n" + "=" * 80 + "\n")


def record_tool_followup(actor: str, kind: str, kwargs: Dict[str, Any],
                         call_id_parent: str,
                         followup_index: int = 1,
                         *,
                         provider_tier: Optional[str] = None) -> str:
    """工具调用后第二轮(纯流式)请求:挂到同一次响应的 call_id 下,方便回溯。"""
    call_id = f"{call_id_parent}-f{max(1, int(followup_index))}"
    model = kwargs.get("model")
    tier = str(provider_tier or infer_provider_tier(actor, kind)).strip().lower()
    with _LOCK:
        _CALL_META[call_id] = {
            "actor": actor,
            "kind": kind,
            "model": model,
            "username": _USAGE_USER.get(),
            "scope_id": _USAGE_SCOPE.get(),
            "provider_tier": tier,
            "started_at": _now_str(),
            "started_monotonic": time.perf_counter(),
        }
    if not _DEBUG_ENABLED:
        return call_id

    ts = _now_str()
    payload = {
        "model": model,
        "messages": _sanitize_messages_for_log(kwargs.get("messages")),
        "tools": kwargs.get("tools"),
        "temperature": kwargs.get("temperature"),
        "max_tokens": kwargs.get("max_tokens"),
        "top_p": kwargs.get("top_p"),
        "stream": kwargs.get("stream", False),
        "stream_options": kwargs.get("stream_options"),
        "extra_body": kwargs.get("extra_body"),
    }
    block = (
        f"\n--- [{ts}] FOLLOWUP call_id={call_id} actor={actor} kind={kind} ---\n"
        f"--- kwargs (key fields) ---\n{_safe_json(payload)}\n"
    )
    _write_line(block)
    return call_id


# 待拼装流式 chunks 的暂存区(call_id -> list[str])
_pending_chunks: Dict[str, List[str]] = {}


def _parse_usage_line(line: str) -> Optional[Dict[str, Any]]:
    text = line.strip()
    if text.startswith(_USAGE_PREFIX):
        text = text[len(_USAGE_PREFIX):].strip()
    if not text.startswith("{"):
        return None
    try:
        item = json.loads(text)
    except (TypeError, ValueError):
        return None
    if not isinstance(item, dict):
        return None
    normalized = normalize_usage(item)
    if normalized is None and "status" not in item:
        return None
    usage_available = item.get("usage_available")
    if usage_available is None:
        usage_available = normalized is not None
    actor = str(item.get("actor") or "")
    kind = str(item.get("kind") or "")
    return {
        "timestamp": str(item.get("timestamp") or ""),
        "started_at": str(item.get("started_at") or item.get("timestamp") or ""),
        "call_id": str(item.get("call_id") or ""),
        "endpoint": str(item.get("endpoint") or _USAGE_ENDPOINT),
        "username": str(item.get("username") or ""),
        "scope_id": str(item.get("scope_id") or ""),
        "provider_tier": str(
            item.get("provider_tier") or infer_provider_tier(actor, kind)
        ),
        "actor": actor,
        "kind": kind,
        "model": str(item.get("model") or ""),
        "status": str(item.get("status") or "success"),
        "error_code": str(item.get("error_code") or ""),
        "http_status": _as_non_negative_int(item.get("http_status")),
        "latency_ms": _as_non_negative_int(item.get("latency_ms")),
        "usage_available": bool(usage_available),
        "compaction_saved_tokens": _as_non_negative_int(
            item.get("compaction_saved_tokens")
        ) or 0,
        "legacy": "status" not in item,
        **(normalized or {
            "input_tokens": 0,
            "output_tokens": 0,
            "cache_input_tokens": 0,
            "total_tokens": 0,
        }),
    }


def read_usage_records(log_path: Optional[str] = None) -> List[Dict[str, Any]]:
    """增量读取 usage 日志，返回按记录时间排序的统计明细。"""
    path = os.path.abspath(log_path or _USAGE_LOG_PATH)
    with _LOCK:
        try:
            file_size = os.path.getsize(path)
        except OSError:
            _USAGE_CACHE.pop(path, None)
            return []

        cache = _USAGE_CACHE.get(path)
        if cache is None or file_size < cache["offset"]:
            cache = {"offset": 0, "records": []}
            _USAGE_CACHE[path] = cache

        if file_size == cache["offset"]:
            return cache["records"]

        try:
            with open(path, "r", encoding="utf-8") as fh:
                fh.seek(cache["offset"])
                while True:
                    line_start = fh.tell()
                    line = fh.readline()
                    if not line:
                        break
                    if not line.endswith("\n"):
                        fh.seek(line_start)
                        break
                    record = _parse_usage_line(line)
                    if record is not None:
                        cache["records"].append(record)
                cache["offset"] = fh.tell()
        except (OSError, UnicodeError):
            _USAGE_CACHE.pop(path, None)
            return []
        return cache["records"]


def summarize_usage(records: Optional[List[Dict[str, Any]]] = None) -> Dict[str, Any]:
    """汇总调用次数、输入、输出、缓存输入、总 token 与缓存命中率。"""
    items = read_usage_records() if records is None else records
    input_tokens = sum(int(item.get("input_tokens") or 0) for item in items)
    output_tokens = sum(int(item.get("output_tokens") or 0) for item in items)
    cache_input_tokens = sum(
        int(item.get("cache_input_tokens") or 0) for item in items
    )
    total_tokens = sum(int(item.get("total_tokens") or 0) for item in items)
    prompt_tokens = input_tokens + cache_input_tokens
    cache_rate = (cache_input_tokens / prompt_tokens) if prompt_tokens else 0.0
    return {
        "requests": len(items),
        "input_tokens": input_tokens,
        "output_tokens": output_tokens,
        "cache_input_tokens": cache_input_tokens,
        "total_tokens": total_tokens,
        "cache_rate": cache_rate,
    }


def close() -> None:
    """关闭文件句柄,供程序退出时调用。"""
    global _FILE_HANDLE, _USAGE_FILE_HANDLE
    with _LOCK:
        for handle in (_FILE_HANDLE, _USAGE_FILE_HANDLE):
            try:
                if handle and not handle.closed:
                    handle.close()
            except Exception:
                pass
        _FILE_HANDLE = None
        _USAGE_FILE_HANDLE = None
