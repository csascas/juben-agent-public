"""配置管理:默认值、INI 读写与类型转换。

对于含换行/反斜杠/% 等特殊字符的多行字段(目前仅 system_prompt),
使用 base64 编码以完全规避 ConfigParser 对 value 的转义/反斜杠处理。
"""
import base64
import binascii
import configparser
import ipaddress
import os
from typing import Any, Dict, Optional, Tuple
from urllib.parse import urlparse

import httpx

_BLOCKED_METADATA_HOSTS = frozenset(
    {
        "169.254.169.254",
        "metadata.google.internal",
        "metadata.goog",
        "100.100.100.200",
    }
)


def _endpoint_origin(url: str) -> Optional[Tuple[str, str, int]]:
    parsed = urlparse(str(url or "").strip())
    scheme = (parsed.scheme or "").lower()
    host = (parsed.hostname or "").lower()
    if scheme not in ("http", "https") or not host:
        return None
    try:
        port = parsed.port
    except ValueError:
        return None
    if port is None:
        port = 443 if scheme == "https" else 80
    return (scheme, host, port)


def same_endpoint_origin(url_a: str, url_b: str) -> bool:
    """Return whether two URLs share the exact same (scheme, host, port)."""
    origin_a = _endpoint_origin(url_a)
    origin_b = _endpoint_origin(url_b)
    return origin_a is not None and origin_a == origin_b


def validate_base_url(
    base_url: str,
    *,
    block_private: Optional[bool] = None,
) -> str:
    """Validate an LLM API base URL against invalid schemes and metadata SSRF."""
    cleaned = str(base_url or "").strip()
    if not cleaned:
        raise ValueError("Base URL 不能为空")
    if any(ch.isspace() or ord(ch) < 32 for ch in cleaned):
        raise ValueError("Base URL 包含非法空白或控制字符")
    parsed = urlparse(cleaned)
    scheme = (parsed.scheme or "").lower()
    host = (parsed.hostname or "").lower()
    if scheme not in ("http", "https") or not host:
        raise ValueError("Base URL 必须是合法的 http 或 https 地址")
    if parsed.username or parsed.password:
        raise ValueError("Base URL 不能包含内嵌凭据")
    try:
        _ = parsed.port
    except ValueError as exc:
        raise ValueError("Base URL 端口不合法") from exc
    if host in _BLOCKED_METADATA_HOSTS:
        raise ValueError("Base URL 指向受禁止的元数据地址")

    should_block_private = (
        block_private
        if block_private is not None
        else os.environ.get("JUBEN_BLOCK_PRIVATE_BASE_URL", "")
        .strip()
        .lower()
        in ("1", "true", "yes")
    )
    try:
        ip = ipaddress.ip_address(host)
    except ValueError:
        ip = None
    if ip is not None:
        if ip.is_link_local or ip.is_multicast or ip.is_unspecified:
            raise ValueError("Base URL 不能指向链路本地或保留地址")
        if should_block_private and (ip.is_private or ip.is_loopback or ip.is_reserved):
            raise ValueError("当前安全策略禁止将 Base URL 指向私网或回环地址")
    elif should_block_private and host in ("localhost", "localhost.localdomain"):
        raise ValueError("当前安全策略禁止将 Base URL 指向回环地址")
    return cleaned

DEFAULT_CONFIG: Dict[str, Any] = {
    "api_key": "",
    "base_url": "https://api.deepseek.com",
    "beta_base_url": "https://api.deepseek.com/beta",
    "model": "",
    "api_dialect": "auto",
    "thinking": "enabled",
    "reasoning_effort": "high",
    "temperature": 0.7,
    "max_tokens": 2048,
    "top_p": 1.0,
    "debug": 0,
    "system_prompt": "你是一个乐于助人的AI助手。",
    # 可选分层模型路由（留空即继承主配置，完全向下兼容）
    "player_model": "",
    "player_base_url": "",
    "player_api_key": "",
    "player_api_dialect": "",
    "player_thinking": "",
    "player_reasoning_effort": "low",
    "utility_model": "",
    "utility_base_url": "",
    "utility_api_key": "",
    "utility_api_dialect": "",
    # 已废弃字段: 读取旧 config.ini 时仍可解析,但 UI 不再提供
    "frequency_penalty": 0.0,
    "presence_penalty": 0.0,
}

VALID_API_DIALECTS = frozenset({"auto", "deepseek", "openai", "compatible"})


def resolve_tier_config(
    config: Optional[Dict[str, Any]],
    tier: str = "host",
) -> Dict[str, Any]:
    """解析指定档位（host / player / utility）的有效模型配置。

    - 未配置档位覆盖项时 100% 继承主配置（host）；
    - 当 player/utility 指向与主端点不同源的 base_url 且未填写独立 api_key 时，
      严禁将主 api_key 跨源复用；
    - utility 档位始终强制关闭 thinking。
    """
    base = {**DEFAULT_CONFIG, **(config or {})}
    normalized_tier = str(tier or "host").strip().lower()
    if normalized_tier not in ("host", "player", "utility"):
        normalized_tier = "host"

    main_base_url = str(base.get("base_url") or "").strip()
    main_api_key = str(base.get("api_key") or "").strip()
    main_model = str(base.get("model") or "").strip()
    main_dialect = str(base.get("api_dialect") or "auto").strip().lower()
    if main_dialect not in VALID_API_DIALECTS:
        main_dialect = "auto"

    resolved = dict(base)
    resolved["tier"] = normalized_tier
    resolved["base_url"] = main_base_url
    resolved["api_key"] = main_api_key
    resolved["model"] = main_model
    resolved["api_dialect"] = main_dialect

    if normalized_tier == "host":
        return resolved

    prefix = f"{normalized_tier}_"
    tier_model = str(base.get(f"{prefix}model") or "").strip()
    tier_base_url = str(base.get(f"{prefix}base_url") or "").strip()
    tier_api_key = str(base.get(f"{prefix}api_key") or "").strip()
    tier_dialect = str(base.get(f"{prefix}api_dialect") or "").strip().lower()

    if tier_model:
        resolved["model"] = tier_model
    if tier_base_url:
        resolved["base_url"] = tier_base_url
        if tier_api_key:
            resolved["api_key"] = tier_api_key
        elif main_base_url and not same_endpoint_origin(tier_base_url, main_base_url):
            resolved["api_key"] = ""
    elif tier_api_key:
        resolved["api_key"] = tier_api_key

    if tier_dialect in VALID_API_DIALECTS:
        resolved["api_dialect"] = tier_dialect

    if normalized_tier == "player":
        tier_thinking = str(base.get("player_thinking") or "").strip().lower()
        if tier_thinking in ("enabled", "disabled"):
            resolved["thinking"] = tier_thinking
        tier_effort = str(base.get("player_reasoning_effort") or "").strip().lower()
        if tier_effort == "inherit":
            # 显式选择继承主配置思考深度
            pass
        elif tier_effort:
            resolved["reasoning_effort"] = tier_effort
        else:
            # 未显式配置时默认使用 low，避免 AI 玩家继承 high 造成长尾过度思考
            resolved["reasoning_effort"] = "low"
    elif normalized_tier == "utility":
        resolved["thinking"] = "disabled"
        resolved["reasoning_effort"] = ""

    return resolved

# 需要走 base64 通道的多行字段(其他字段保持单行 strip)
_MULTILINE_KEYS = frozenset({"system_prompt"})


def _encode_value(key, value):
    if value is None:
        value = ""
    s = str(value)
    if key in _MULTILINE_KEYS:
        return "B64:" + base64.b64encode(s.encode("utf-8")).decode("ascii")
    return s.replace("\r\n", " ").replace("\n", " ").replace("\r", " ").strip()


def _decode_value(key, raw):
    if raw is None:
        return ""
    if key in _MULTILINE_KEYS:
        if raw.startswith("B64:"):
            try:
                return base64.b64decode(raw[4:].encode("ascii")).decode("utf-8")
            except (binascii.Error, ValueError, UnicodeDecodeError):
                return raw
        return raw
    return raw.strip()


class ConfigManager:
    def __init__(self, project_root):
        self.project_root = project_root

    def resolve(self, file_name):
        return os.path.join(self.project_root, file_name)

    def _make_parser(self):
        return configparser.ConfigParser(interpolation=None, strict=False)

    def load(self, file_path="config.ini", section="Settings"):
        result = dict(DEFAULT_CONFIG)
        full_path = self.resolve(file_path)
        if not os.path.exists(full_path):
            return result
        parser = self._make_parser()
        try:
            parser.read(full_path, encoding="utf-8")
        except configparser.ParsingError:
            parser = self._make_parser()
            parser.read(full_path, encoding="utf-8")
        if section not in parser:
            return result
        for key, value in parser[section].items():
            if key in result:
                if key in _MULTILINE_KEYS:
                    result[key] = self._coerce(key, _decode_value(key, value))
                else:
                    result[key] = self._coerce(key, value)
        return result

    def save(self, config, file_path="config.ini", section="Settings"):
        parser = self._make_parser()
        encoded = {}
        for key, value in config.items():
            if key in ("frequency_penalty", "presence_penalty"):
                continue
            encoded[key] = _encode_value(key, "" if value is None else str(value))
        parser[section] = encoded
        with open(self.resolve(file_path), "w", encoding="utf-8") as f:
            parser.write(f)

    @classmethod
    def _coerce(cls, key, value):
        default = DEFAULT_CONFIG.get(key)
        if isinstance(default, int):
            try:
                return int(value)
            except (ValueError, TypeError):
                return default
        if isinstance(default, float):
            try:
                return float(value)
            except (ValueError, TypeError):
                return default
        if isinstance(default, bool):
            return str(value).strip().lower() in ("1", "true", "yes", "on")
        return value

    @staticmethod
    def fetch_models(api_key, base_url, timeout=8.0):
        try:
            resp = httpx.get(
                f"{base_url.rstrip('/')}/models",
                headers={"Authorization": f"Bearer {api_key}"},
                timeout=timeout,
            )
        except Exception as e:
            return [], f"网络错误: {e}"
        if resp.status_code != 200:
            snippet = resp.text.strip()[:200]
            if resp.status_code in (401, 403):
                return [], f"API Key 无效或鉴权失败（HTTP {resp.status_code}）"
            if resp.status_code == 402:
                return [], "模型账号余额或额度不足（HTTP 402）"
            return [], f"HTTP {resp.status_code}: {snippet}"
        try:
            data = resp.json()
        except Exception as e:
            return [], f"响应不是 JSON: {e}"
        models = []
        for item in (data.get("data") or []):
            mid = item.get("id")
            if isinstance(mid, str) and mid:
                models.append(mid)
        if not models:
            return [], "响应中没有模型数据"
        return models, ""
