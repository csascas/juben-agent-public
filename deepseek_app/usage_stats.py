"""Read-only aggregation helpers for ``api_usage.log``.

The log contains only model-call metadata and normalized token counts. Prompt,
reply and raw exception text deliberately never enter this module's responses.
"""
from datetime import datetime
import math
import time
from typing import Any, Dict, Iterable, List, Optional, Tuple


WINDOW_SECONDS = {
    "24h": 24 * 60 * 60,
    "7d": 7 * 24 * 60 * 60,
}
_TIMESTAMP_FORMATS = (
    "%Y-%m-%d %H:%M:%S.%f",
    "%Y-%m-%d %H:%M:%S",
)

# 参考费率（人民币 / 百万 Token，仅用于前端估算展示）：
# 未命中缓存输入 ¥2.0 / 1M，缓存命中输入 ¥0.2 / 1M，输出 ¥3.0 / 1M
_RATE_INPUT_CNY_PER_M = 2.0
_RATE_CACHE_INPUT_CNY_PER_M = 0.2
_RATE_OUTPUT_CNY_PER_M = 3.0


def _non_negative_int(value: Any) -> int:
    try:
        return max(0, int(value or 0))
    except (TypeError, ValueError, OverflowError):
        return 0


def estimate_cost_cny(
    input_tokens: int,
    cache_input_tokens: int,
    output_tokens: int,
) -> float:
    """Estimate rough CNY cost from token breakdown (for observability trend comparison)."""
    cost = (
        max(0, int(input_tokens)) * _RATE_INPUT_CNY_PER_M
        + max(0, int(cache_input_tokens)) * _RATE_CACHE_INPUT_CNY_PER_M
        + max(0, int(output_tokens)) * _RATE_OUTPUT_CNY_PER_M
    ) / 1_000_000.0
    return round(cost, 4)


def parse_timestamp(value: Any) -> Optional[float]:
    """Parse a usage-log timestamp into a local Unix timestamp."""
    if value is None:
        return None
    if isinstance(value, (int, float)):
        return float(value)
    text = str(value).strip()
    if not text:
        return None
    for fmt in _TIMESTAMP_FORMATS:
        try:
            return datetime.strptime(text, fmt).timestamp()
        except ValueError:
            continue
    try:
        return float(text)
    except (TypeError, ValueError, OverflowError):
        return None


def _record_timestamp(record: Dict[str, Any]) -> Optional[float]:
    return parse_timestamp(record.get("timestamp"))


def _window_bounds(
    window: str,
    now: Optional[float] = None,
) -> Tuple[Optional[float], float]:
    if window not in {"all", *WINDOW_SECONDS}:
        raise ValueError(f"不支持的统计窗口：{window}")
    end = float(now if now is not None else time.time())
    if window == "all":
        return None, end
    return end - WINDOW_SECONDS[window], end


def filter_window(
    records: Iterable[Dict[str, Any]],
    *,
    window: str,
    now: Optional[float] = None,
) -> List[Dict[str, Any]]:
    start, end = _window_bounds(window, now)
    filtered: List[Dict[str, Any]] = []
    for record in records:
        timestamp = _record_timestamp(record)
        if timestamp is None or timestamp > end:
            continue
        if start is not None and timestamp < start:
            continue
        filtered.append(record)
    return filtered


def filter_username(
    records: Iterable[Dict[str, Any]],
    username: Optional[str] = None,
) -> List[Dict[str, Any]]:
    """Keep records owned by one account; an empty scope means all accounts."""
    expected = str(username or "").strip()
    if not expected:
        return list(records)
    return [
        record
        for record in records
        if str(record.get("username") or "") == expected
    ]


def available_usernames(records: Iterable[Dict[str, Any]]) -> List[str]:
    """Return distinct attributed usernames for the admin filter."""
    return sorted(
        {
            str(record.get("username") or "")
            for record in records
            if str(record.get("username") or "")
        }
    )


def _infer_tier(record: Dict[str, Any]) -> str:
    explicit = str(record.get("provider_tier") or "").strip().lower()
    if explicit in ("host", "player", "utility"):
        return explicit
    kind = str(record.get("kind") or "").strip().lower()
    actor = str(record.get("actor") or "").strip().lower()
    if kind in ("context_compress", "chapter_digest", "turn_select") or actor == "director":
        return "utility"
    if actor.startswith("player"):
        return "player"
    return "host"


def _build_tier_breakdown(
    items: List[Dict[str, Any]],
    total_tokens_all: int,
) -> List[Dict[str, Any]]:
    buckets: Dict[str, Dict[str, int]] = {}
    for tier in ("host", "player", "utility"):
        buckets[tier] = {
            "requests": 0,
            "input_tokens": 0,
            "output_tokens": 0,
            "cache_input_tokens": 0,
            "total_tokens": 0,
            "compaction_saved_tokens": 0,
        }
    for item in items:
        tier = _infer_tier(item)
        entry = buckets[tier]
        entry["requests"] += 1
        entry["input_tokens"] += _non_negative_int(item.get("input_tokens"))
        entry["output_tokens"] += _non_negative_int(item.get("output_tokens"))
        entry["cache_input_tokens"] += _non_negative_int(
            item.get("cache_input_tokens")
        )
        entry["total_tokens"] += _non_negative_int(item.get("total_tokens"))
        entry["compaction_saved_tokens"] += _non_negative_int(
            item.get("compaction_saved_tokens")
        )

    result: List[Dict[str, Any]] = []
    for tier in ("host", "player", "utility"):
        entry = buckets[tier]
        prompt = entry["input_tokens"] + entry["cache_input_tokens"]
        cache_rate = (entry["cache_input_tokens"] / prompt) if prompt else 0.0
        share = (
            entry["total_tokens"] / total_tokens_all if total_tokens_all else 0.0
        )
        result.append(
            {
                "tier": tier,
                "requests": entry["requests"],
                "input_tokens": entry["input_tokens"],
                "output_tokens": entry["output_tokens"],
                "cache_input_tokens": entry["cache_input_tokens"],
                "total_tokens": entry["total_tokens"],
                "cache_hit_rate": round(cache_rate, 6),
                "token_share": round(share, 6),
                "estimated_cost_cny": estimate_cost_cny(
                    entry["input_tokens"],
                    entry["cache_input_tokens"],
                    entry["output_tokens"],
                ),
            }
        )
    return result


def _build_scope_breakdown(
    items: List[Dict[str, Any]],
    limit: int = 8,
) -> List[Dict[str, Any]]:
    grouped: Dict[str, Dict[str, Any]] = {}
    for item in items:
        scope_id = str(item.get("scope_id") or "").strip()
        if not scope_id:
            continue
        ts = _record_timestamp(item) or 0.0
        entry = grouped.setdefault(
            scope_id,
            {
                "scope_id": scope_id,
                "requests": 0,
                "input_tokens": 0,
                "output_tokens": 0,
                "cache_input_tokens": 0,
                "total_tokens": 0,
                "compaction_saved_tokens": 0,
                "last_timestamp": 0.0,
            },
        )
        entry["requests"] += 1
        entry["input_tokens"] += _non_negative_int(item.get("input_tokens"))
        entry["output_tokens"] += _non_negative_int(item.get("output_tokens"))
        entry["cache_input_tokens"] += _non_negative_int(
            item.get("cache_input_tokens")
        )
        entry["total_tokens"] += _non_negative_int(item.get("total_tokens"))
        entry["compaction_saved_tokens"] += _non_negative_int(
            item.get("compaction_saved_tokens")
        )
        if ts > entry["last_timestamp"]:
            entry["last_timestamp"] = ts

    ordered = sorted(
        grouped.values(),
        key=lambda row: (row["last_timestamp"], row["total_tokens"]),
        reverse=True,
    )[: max(1, int(limit))]

    rows: List[Dict[str, Any]] = []
    for entry in ordered:
        prompt = entry["input_tokens"] + entry["cache_input_tokens"]
        cache_rate = (entry["cache_input_tokens"] / prompt) if prompt else 0.0
        rows.append(
            {
                "scope_id": entry["scope_id"],
                "requests": entry["requests"],
                "total_tokens": entry["total_tokens"],
                "cache_hit_rate": round(cache_rate, 6),
                "compaction_saved_tokens": entry["compaction_saved_tokens"],
                "estimated_cost_cny": estimate_cost_cny(
                    entry["input_tokens"],
                    entry["cache_input_tokens"],
                    entry["output_tokens"],
                ),
            }
        )
    return rows


def _metrics(records: Iterable[Dict[str, Any]]) -> Dict[str, Any]:
    items = list(records)
    input_tokens = sum(_non_negative_int(item.get("input_tokens")) for item in items)
    output_tokens = sum(_non_negative_int(item.get("output_tokens")) for item in items)
    cache_input_tokens = sum(
        _non_negative_int(item.get("cache_input_tokens")) for item in items
    )
    total_tokens = sum(
        _non_negative_int(item.get("total_tokens")) for item in items
    )
    compaction_saved_tokens = sum(
        _non_negative_int(item.get("compaction_saved_tokens")) for item in items
    )
    successful_requests = sum(
        1 for item in items if str(item.get("status") or "success") != "error"
    )
    failed_requests = len(items) - successful_requests
    legacy_requests = sum(1 for item in items if bool(item.get("legacy")))
    prompt_tokens = input_tokens + cache_input_tokens
    cache_hit_rate = (
        cache_input_tokens / prompt_tokens if prompt_tokens else 0.0
    )

    latencies = sorted(
        value
        for value in (
            _optional_int(item.get("latency_ms")) for item in items
        )
        if value is not None
    )
    average_latency = (
        sum(latencies) / len(latencies) if latencies else 0.0
    )
    p95_latency = 0
    if latencies:
        index = max(0, math.ceil(len(latencies) * 0.95) - 1)
        p95_latency = latencies[index]

    return {
        "requests": len(items),
        "successful_requests": successful_requests,
        "failed_requests": failed_requests,
        "legacy_requests": legacy_requests,
        "input_tokens": input_tokens,
        "output_tokens": output_tokens,
        "cache_input_tokens": cache_input_tokens,
        "total_tokens": total_tokens,
        "compaction_saved_tokens": compaction_saved_tokens,
        "estimated_cost_cny": estimate_cost_cny(
            input_tokens, cache_input_tokens, output_tokens
        ),
        "cache_hit_rate": round(cache_hit_rate, 6),
        "avg_latency_ms": round(average_latency, 1),
        "p95_latency_ms": p95_latency,
        "by_tier": _build_tier_breakdown(items, total_tokens),
        "by_scope": _build_scope_breakdown(items),
    }


def _optional_int(value: Any) -> Optional[int]:
    if value is None or isinstance(value, bool):
        return None
    try:
        return max(0, int(value))
    except (TypeError, ValueError, OverflowError):
        return None


def _percent_change(current: float, previous: float) -> Optional[float]:
    if previous == 0:
        return None
    return round((current - previous) / previous * 100, 2)


def summarize_window(
    records: Iterable[Dict[str, Any]],
    *,
    window: str,
    now: Optional[float] = None,
) -> Dict[str, Any]:
    """Build summary cards plus comparison against the previous equal window."""
    all_records = list(records)
    start, end = _window_bounds(window, now)
    current = filter_window(all_records, window=window, now=end)
    current_metrics = _metrics(current)

    delta = {
        "total_tokens_pct": None,
        "requests_pct": None,
        "avg_latency_pct": None,
        "cache_hit_rate_points": None,
    }
    if start is not None:
        duration = end - start
        previous: List[Dict[str, Any]] = []
        for record in all_records:
            timestamp = _record_timestamp(record)
            if timestamp is None:
                continue
            if start - duration <= timestamp < start:
                previous.append(record)
        previous_metrics = _metrics(previous)
        if previous_metrics["requests"]:
            delta = {
                "total_tokens_pct": _percent_change(
                    current_metrics["total_tokens"],
                    previous_metrics["total_tokens"],
                ),
                "requests_pct": _percent_change(
                    current_metrics["requests"],
                    previous_metrics["requests"],
                ),
                "avg_latency_pct": _percent_change(
                    current_metrics["avg_latency_ms"],
                    previous_metrics["avg_latency_ms"],
                ),
                "cache_hit_rate_points": round(
                    (
                        current_metrics["cache_hit_rate"]
                        - previous_metrics["cache_hit_rate"]
                    )
                    * 100,
                    2,
                ),
            }

    return {
        "window": window,
        "from": start,
        "to": end,
        **current_metrics,
        "delta": delta,
    }


def _floor_timestamp(timestamp: float, bucket_seconds: int) -> float:
    value = datetime.fromtimestamp(timestamp)
    if bucket_seconds == 60 * 60:
        value = value.replace(minute=0, second=0, microsecond=0)
    else:
        value = value.replace(hour=0, minute=0, second=0, microsecond=0)
    return value.timestamp()


def _empty_point(start: float) -> Dict[str, Any]:
    return {
        "start": start,
        "requests": 0,
        "input_tokens": 0,
        "output_tokens": 0,
        "cache_input_tokens": 0,
        "total_tokens": 0,
        "cache_hit_rate": 0.0,
        "avg_latency_ms": 0.0,
    }


def _add_to_point(point: Dict[str, Any], record: Dict[str, Any]) -> None:
    point["requests"] += 1
    point["input_tokens"] += _non_negative_int(record.get("input_tokens"))
    point["output_tokens"] += _non_negative_int(record.get("output_tokens"))
    point["cache_input_tokens"] += _non_negative_int(
        record.get("cache_input_tokens")
    )
    point["total_tokens"] += _non_negative_int(record.get("total_tokens"))
    prompt = point["input_tokens"] + point["cache_input_tokens"]
    point["cache_hit_rate"] = (
        round(point["cache_input_tokens"] / prompt, 6) if prompt else 0.0
    )
    latency = _optional_int(record.get("latency_ms"))
    if latency is not None:
        latency_sum = point.get("_latency_sum", 0) + latency
        latency_count = point.get("_latency_count", 0) + 1
        point["_latency_sum"] = latency_sum
        point["_latency_count"] = latency_count
        point["avg_latency_ms"] = round(latency_sum / latency_count, 1)


def build_timeseries(
    records: Iterable[Dict[str, Any]],
    *,
    window: str,
    now: Optional[float] = None,
) -> Dict[str, Any]:
    """Aggregate records into aligned hourly or daily token & cache-rate buckets."""
    all_records = list(records)
    _, end = _window_bounds(window, now)
    bucket_seconds = 60 * 60 if window == "24h" else 24 * 60 * 60
    bucket_label = "1h" if bucket_seconds == 60 * 60 else "1d"
    end_bucket = _floor_timestamp(end, bucket_seconds)

    if window == "24h":
        first_bucket = end_bucket - 23 * bucket_seconds
    elif window == "7d":
        first_bucket = end_bucket - 6 * bucket_seconds
    else:
        timestamps = [
            timestamp
            for timestamp in (
                _record_timestamp(record) for record in all_records
            )
            if timestamp is not None and timestamp <= end
        ]
        first_bucket = (
            _floor_timestamp(min(timestamps), bucket_seconds)
            if timestamps
            else end_bucket
        )

    points: Dict[float, Dict[str, Any]] = {}
    cursor = first_bucket
    while cursor <= end_bucket:
        points[cursor] = _empty_point(cursor)
        cursor += bucket_seconds

    for record in filter_window(all_records, window=window, now=end):
        timestamp = _record_timestamp(record)
        if timestamp is None:
            continue
        bucket = _floor_timestamp(timestamp, bucket_seconds)
        point = points.get(bucket)
        if point is not None:
            _add_to_point(point, record)

    ordered = []
    for point in points.values():
        point.pop("_latency_sum", None)
        point.pop("_latency_count", None)
        ordered.append(point)
    return {
        "window": window,
        "bucket": bucket_label,
        "from": first_bucket,
        "to": end,
        "points": ordered,
    }


def _public_record(record: Dict[str, Any]) -> Dict[str, Any]:
    return {
        "timestamp": _record_timestamp(record),
        "started_at": parse_timestamp(
            record.get("started_at") or record.get("timestamp")
        ),
        "call_id": str(record.get("call_id") or ""),
        "endpoint": str(record.get("endpoint") or "chat.completions.create"),
        "username": str(record.get("username") or ""),
        "scope_id": str(record.get("scope_id") or ""),
        "provider_tier": _infer_tier(record),
        "actor": str(record.get("actor") or ""),
        "kind": str(record.get("kind") or ""),
        "model": str(record.get("model") or ""),
        "status": str(record.get("status") or "success"),
        "error_code": str(record.get("error_code") or ""),
        "http_status": _optional_int(record.get("http_status")),
        "latency_ms": _optional_int(record.get("latency_ms")),
        "usage_available": bool(record.get("usage_available")),
        "compaction_saved_tokens": _non_negative_int(
            record.get("compaction_saved_tokens")
        ),
        "legacy": bool(record.get("legacy")),
        "input_tokens": _non_negative_int(record.get("input_tokens")),
        "output_tokens": _non_negative_int(record.get("output_tokens")),
        "cache_input_tokens": _non_negative_int(
            record.get("cache_input_tokens")
        ),
        "total_tokens": _non_negative_int(record.get("total_tokens")),
    }


def query_records(
    records: Iterable[Dict[str, Any]],
    *,
    window: str,
    page: int = 1,
    size: int = 20,
    status: str = "",
    model: str = "",
    actor: str = "",
    kind: str = "",
    sort: str = "timestamp",
    order: str = "desc",
    now: Optional[float] = None,
) -> Dict[str, Any]:
    """Filter, sort and paginate public-safe usage records."""
    items = filter_window(records, window=window, now=now)
    if status:
        items = [
            item
            for item in items
            if str(item.get("status") or "success") == status
        ]
    if model:
        items = [item for item in items if str(item.get("model") or "") == model]
    if actor:
        items = [item for item in items if str(item.get("actor") or "") == actor]
    if kind:
        items = [item for item in items if str(item.get("kind") or "") == kind]

    sort_keys = {
        "timestamp": lambda item: _record_timestamp(item) or 0.0,
        "total_tokens": lambda item: _non_negative_int(item.get("total_tokens")),
        "latency_ms": lambda item: _optional_int(item.get("latency_ms")) or -1,
    }
    if sort not in sort_keys:
        raise ValueError(f"不支持的排序字段：{sort}")
    if order not in {"asc", "desc"}:
        raise ValueError(f"不支持的排序方向：{order}")
    items.sort(key=sort_keys[sort], reverse=order == "desc")

    total = len(items)
    start_index = (page - 1) * size
    selected = items[start_index:start_index + size]
    return {
        "page": page,
        "size": size,
        "total": total,
        "items": [_public_record(item) for item in selected],
    }


__all__ = [
    "available_usernames",
    "build_timeseries",
    "estimate_cost_cny",
    "filter_username",
    "filter_window",
    "parse_timestamp",
    "query_records",
    "summarize_window",
]
