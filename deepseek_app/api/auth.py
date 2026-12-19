"""内存会话认证与基于 auth.json 的多账号配置。"""
import base64
import hashlib
import json
import ipaddress
import math
import os
import secrets
import threading
import time
from collections import defaultdict, deque
from dataclasses import dataclass
from pathlib import Path
from typing import Deque, Dict, Mapping, Optional, Tuple


SESSION_COOKIE_NAME = "juben_session"
MAX_ACTIVE_SESSIONS = 1024
MAX_FAILURE_KEYS = 4096
_DUMMY_SCRYPT_SALT = b"juben-auth-timing-pad"


def hash_password(password: str) -> str:
    """使用 scrypt 生成可安全存入 auth.json 的加盐密码哈希。"""
    salt = secrets.token_bytes(16)
    digest = hashlib.scrypt(
        str(password).encode("utf-8"),
        salt=salt,
        n=16384,
        r=8,
        p=1,
        dklen=32,
    )
    return (
        "scrypt$"
        f"{base64.b64encode(salt).decode('ascii')}$"
        f"{base64.b64encode(digest).decode('ascii')}"
    )


def verify_password(stored: Optional[str], provided: str) -> bool:
    """校验密码；支持 scrypt$ / pbkdf2_sha256$ 哈希，并向后兼容明文密码。"""
    provided_bytes = str(provided).encode("utf-8")
    if stored is None:
        # 未知用户也执行一次常量时间摘要，降低用户名枚举时间差
        hashlib.pbkdf2_hmac("sha256", provided_bytes, _DUMMY_SCRYPT_SALT, 10000)
        return False

    if stored.startswith("scrypt$"):
        parts = stored.split("$")
        if len(parts) != 3:
            return False
        try:
            salt = base64.b64decode(parts[1].encode("ascii"))
            expected = base64.b64decode(parts[2].encode("ascii"))
            actual = hashlib.scrypt(
                provided_bytes,
                salt=salt,
                n=16384,
                r=8,
                p=1,
                dklen=len(expected),
            )
            return secrets.compare_digest(expected, actual)
        except (ValueError, TypeError):
            return False

    if stored.startswith("pbkdf2_sha256$"):
        parts = stored.split("$")
        if len(parts) != 4:
            return False
        try:
            iterations = int(parts[1])
            if iterations < 10000:
                return False
            salt = base64.b64decode(parts[2].encode("ascii"))
            expected = base64.b64decode(parts[3].encode("ascii"))
            actual = hashlib.pbkdf2_hmac(
                "sha256",
                provided_bytes,
                salt,
                iterations,
                dklen=len(expected),
            )
            return secrets.compare_digest(expected, actual)
        except (ValueError, TypeError):
            return False

    return secrets.compare_digest(stored.encode("utf-8"), provided_bytes)


def load_auth_for_host(project_root: os.PathLike[str] | str, host: str) -> Optional["AuthManager"]:
    """无账号配置的回环监听使用本地模式，其余启动仍校验账号配置。"""
    try:
        loopback = ipaddress.ip_address(host).is_loopback
    except ValueError:
        loopback = host.lower() == "localhost"
    if (
        loopback
        and not os.environ.get("JUBEN_AUTH_FILE", "").strip()
        and not os.path.lexists(Path(project_root) / "auth.json")
    ):
        return None
    return AuthManager.from_project_root(project_root)


class AuthConfigError(RuntimeError):
    """认证配置无法读取或格式无效。"""


class InvalidCredentials(RuntimeError):
    """用户名或密码错误。"""


class LoginRateLimited(RuntimeError):
    """同一客户端和用户名的失败次数超过限制。"""

    def __init__(self, retry_after: int) -> None:
        self.retry_after = max(1, int(retry_after))
        super().__init__(f"登录失败次数过多，请在 {self.retry_after} 秒后重试")


@dataclass(frozen=True)
class AuthUser:
    username: str
    role: str


@dataclass
class AuthSession:
    token: str
    user: AuthUser
    created_at: float
    last_seen_at: float
    expires_at: float


class AuthManager:
    """线程安全的内存认证管理器。"""

    cookie_name = SESSION_COOKIE_NAME

    def __init__(
        self,
        *,
        users: Mapping[str, AuthUser],
        passwords: Mapping[str, str],
        idle_seconds: int,
        absolute_seconds: int,
        max_failures: int,
        window_seconds: int,
        config_path: Optional[Path] = None,
    ) -> None:
        self.idle_seconds = int(idle_seconds)
        self.absolute_seconds = int(absolute_seconds)
        self.cookie_max_age = self.absolute_seconds
        self.max_failures = int(max_failures)
        self.window_seconds = int(window_seconds)
        self.config_path = config_path

        self._users = dict(users)
        self._passwords = dict(passwords)
        self._sessions: Dict[str, AuthSession] = {}
        self._failures: Dict[Tuple[str, str], Deque[float]] = defaultdict(deque)
        self._lock = threading.Lock()

    @classmethod
    def from_file(cls, path: os.PathLike[str] | str) -> "AuthManager":
        config_path = Path(path).expanduser().resolve()
        try:
            with config_path.open("r", encoding="utf-8") as handle:
                data = json.load(handle)
        except (OSError, ValueError) as exc:
            raise AuthConfigError(
                f"无法读取认证配置：{config_path}"
            ) from exc

        try:
            session_config = data["sessions"]
            login_config = data["login"]
            raw_users = data["users"]
            if not isinstance(raw_users, dict) or not raw_users:
                raise ValueError("users 必须是非空对象")

            users: Dict[str, AuthUser] = {}
            passwords: Dict[str, str] = {}
            for username, item in raw_users.items():
                password = item["password"]
                role = item["role"]
                if not isinstance(password, str) or not isinstance(role, str):
                    raise ValueError(f"用户 {username!r} 配置无效")
                users[username] = AuthUser(username=username, role=role)
                passwords[username] = password

            idle_seconds = _positive_int(
                session_config["idle_minutes"],
                "sessions.idle_minutes",
            ) * 60
            absolute_seconds = _positive_int(
                session_config["absolute_hours"],
                "sessions.absolute_hours",
            ) * 3600
            max_failures = _positive_int(
                login_config["max_failures"],
                "login.max_failures",
            )
            window_seconds = _positive_int(
                login_config["window_minutes"],
                "login.window_minutes",
            ) * 60
        except (KeyError, TypeError, ValueError) as exc:
            raise AuthConfigError(
                f"认证配置格式无效：{config_path}（{exc}）"
            ) from exc

        return cls(
            users=users,
            passwords=passwords,
            idle_seconds=idle_seconds,
            absolute_seconds=absolute_seconds,
            max_failures=max_failures,
            window_seconds=window_seconds,
            config_path=config_path,
        )

    @classmethod
    def from_project_root(
        cls,
        project_root: os.PathLike[str] | str,
    ) -> "AuthManager":
        root = Path(project_root).expanduser().resolve()
        override = os.environ.get("JUBEN_AUTH_FILE", "").strip()
        if override:
            path = Path(override).expanduser()
            if not path.is_absolute():
                path = root / path
        else:
            path = root / "auth.json"
        return cls.from_file(path)

    def authenticate(
        self,
        username: str,
        password: str,
        client_ip: str,
    ) -> AuthSession:
        """校验明文密码，成功时创建新会话。"""
        now = time.time()
        failure_key = (str(client_ip), str(username))

        with self._lock:
            self._cleanup_locked(now)
            failures = self._failures.get(failure_key)
            if failures is not None and len(failures) >= self.max_failures:
                retry_after = math.ceil(
                    failures[0] + self.window_seconds - now
                )
                raise LoginRateLimited(retry_after)

            expected = self._passwords.get(str(username))
            valid = verify_password(expected, str(password))
            if not valid:
                if failure_key not in self._failures:
                    while len(self._failures) >= MAX_FAILURE_KEYS:
                        oldest_key = next(iter(self._failures))
                        del self._failures[oldest_key]
                    self._failures[failure_key] = deque()
                failures = self._failures[failure_key]
                failures.append(now)
                if len(failures) >= self.max_failures:
                    retry_after = math.ceil(
                        failures[0] + self.window_seconds - now
                    )
                    raise LoginRateLimited(retry_after)
                raise InvalidCredentials

            self._failures.pop(failure_key, None)
            user = self._users[str(username)]
            token = secrets.token_urlsafe(32)
            session = AuthSession(
                token=token,
                user=user,
                created_at=now,
                last_seen_at=now,
                expires_at=now + self.absolute_seconds,
            )
            while len(self._sessions) >= MAX_ACTIVE_SESSIONS:
                oldest_token = min(
                    self._sessions,
                    key=lambda item: self._sessions[item].last_seen_at,
                )
                del self._sessions[oldest_token]
            self._sessions[token] = session
            return session

    def get_session(
        self,
        token: Optional[str],
        touch: bool = True,
    ) -> Optional[AuthSession]:
        if not token:
            return None
        now = time.time()
        with self._lock:
            self._cleanup_locked(now)
            session = self._sessions.get(token)
            if session is None:
                return None
            if (
                session.last_seen_at + self.idle_seconds <= now
                or session.expires_at <= now
            ):
                self._sessions.pop(token, None)
                return None
            if touch:
                session.last_seen_at = now
            return session

    def get_user(
        self,
        token: Optional[str],
        touch: bool = True,
    ) -> Optional[AuthUser]:
        session = self.get_session(token, touch=touch)
        return session.user if session is not None else None

    def logout(self, token: Optional[str]) -> None:
        if not token:
            return
        with self._lock:
            self._sessions.pop(token, None)

    def cleanup(self) -> int:
        """清理过期会话和窗口外失败记录，返回删除的会话数。"""
        now = time.time()
        with self._lock:
            return self._cleanup_locked(now)

    def _cleanup_locked(self, now: float) -> int:
        removed = 0
        for token, session in list(self._sessions.items()):
            if (
                session.last_seen_at + self.idle_seconds <= now
                or session.expires_at <= now
            ):
                del self._sessions[token]
                removed += 1

        cutoff = now - self.window_seconds
        for key, failures in list(self._failures.items()):
            while failures and failures[0] <= cutoff:
                failures.popleft()
            if not failures:
                del self._failures[key]
        return removed


def _positive_int(value: object, field: str) -> int:
    if isinstance(value, bool):
        raise ValueError(f"{field} 必须是正整数")
    number = int(value)
    if number <= 0:
        raise ValueError(f"{field} 必须是正整数")
    return number


__all__ = [
    "AuthConfigError",
    "AuthManager",
    "AuthSession",
    "AuthUser",
    "InvalidCredentials",
    "LoginRateLimited",
    "SESSION_COOKIE_NAME",
    "hash_password",
    "load_auth_for_host",
    "verify_password",
]
