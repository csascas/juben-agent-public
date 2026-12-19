"""静态登录页、认证路由与未认证请求中间件。"""
import ipaddress
import os
from pathlib import Path
from typing import Any, Dict, Optional, Tuple
from urllib.parse import parse_qsl, quote

from fastapi import APIRouter, FastAPI, Request
from fastapi.responses import (
    FileResponse,
    JSONResponse,
    RedirectResponse,
    Response,
)
from starlette.types import ASGIApp, Receive, Scope, Send

from ..api_log import usage_user_scope
from .auth import AuthManager, AuthUser, InvalidCredentials, LoginRateLimited


LOGIN_PAGE = Path(__file__).with_name("auth_login.html")
LOGOUT_PAGE = Path(__file__).with_name("auth_logout.html")
PUBLIC_PATHS = frozenset(
    {
        "/login",
        "/logout",
        "/api/v1/auth/login",
        "/api/v1/auth/logout",
        "/api/v1/health",
    }
)


def _safe_next(value: Any) -> str:
    """仅接受同站绝对路径，拒绝协议地址、双斜杠和反斜杠路径。"""
    target = str(value or "").strip()
    if (
        not target
        or not target.startswith("/")
        or target.startswith("//")
        or "\\" in target
    ):
        return "/"
    return target


def _wants_json(request: Request) -> bool:
    content_type = request.headers.get("content-type", "")
    media_type = content_type.split(";", 1)[0].strip().lower()
    return media_type == "application/json"


def _error_response(
    status_code: int,
    code: str,
    message: str,
    *,
    details: Optional[Dict[str, Any]] = None,
    headers: Optional[Dict[str, str]] = None,
) -> JSONResponse:
    return JSONResponse(
        status_code=status_code,
        content={
            "error": {
                "code": code,
                "message": message,
                "details": details or {},
            }
        },
        headers=headers,
    )


def _trust_proxy_headers() -> bool:
    return os.environ.get("JUBEN_TRUST_PROXY", "").strip().lower() in (
        "1",
        "true",
        "yes",
    )


def _is_secure_request(request: Request) -> bool:
    env_override = os.environ.get("JUBEN_COOKIE_SECURE", "").strip().lower()
    if env_override in ("1", "true", "yes"):
        return True
    if env_override in ("0", "false", "no"):
        return False
    if str(request.url.scheme or "").lower() == "https":
        return True
    if _trust_proxy_headers():
        forwarded = str(request.headers.get("x-forwarded-proto") or "")
        first_proto = forwarded.split(",", 1)[0].strip().lower()
        if first_proto == "https":
            return True
    return False


def _client_ip(request: Request) -> str:
    direct = request.client.host if request.client else "unknown"
    if not _trust_proxy_headers():
        return direct
    try:
        ip_obj = ipaddress.ip_address(direct)
        trusted_peer = ip_obj.is_loopback or ip_obj.is_private
    except ValueError:
        trusted_peer = direct == "localhost"
    if not trusted_peer:
        return direct
    for header in ("cf-connecting-ip", "x-real-ip", "x-forwarded-for"):
        raw = str(request.headers.get(header) or "").strip()
        if not raw:
            continue
        candidate = raw.split(",", 1)[0].strip()
        if candidate:
            return candidate
    return direct


def _session_cookie(
    response: Response,
    auth: AuthManager,
    token: str,
    *,
    secure: bool = False,
) -> None:
    response.set_cookie(
        auth.cookie_name,
        token,
        max_age=auth.cookie_max_age,
        path="/",
        secure=secure,
        httponly=True,
        samesite="lax",
    )


def _clear_session_cookie(
    response: Response,
    auth: AuthManager,
    *,
    secure: bool = False,
) -> None:
    response.delete_cookie(
        auth.cookie_name,
        path="/",
        secure=secure,
        httponly=True,
        samesite="lax",
    )


def _page(
    path: Path,
    status_code: int = 200,
    headers: Optional[Dict[str, str]] = None,
) -> FileResponse:
    response_headers = {"Cache-Control": "no-store"}
    if headers:
        response_headers.update(headers)
    return FileResponse(
        path,
        media_type="text/html",
        status_code=status_code,
        headers=response_headers,
    )


def _request_user(request: Request, auth: AuthManager) -> Optional[AuthUser]:
    user = getattr(request.state, "auth_user", None)
    if user is not None:
        return user
    return auth.get_user(request.cookies.get(auth.cookie_name))


async def _credentials(
    request: Request,
) -> Tuple[str, str, Any]:
    if _wants_json(request):
        try:
            payload = await request.json()
        except (ValueError, TypeError):
            payload = {}
        if not isinstance(payload, dict):
            payload = {}
        return (
            str(payload.get("username") or ""),
            str(payload.get("password") or ""),
            payload.get("next"),
        )

    body = await request.body()
    try:
        fields = dict(
            parse_qsl(
                body.decode("utf-8"),
                keep_blank_values=True,
            )
        )
    except UnicodeDecodeError:
        fields = {}
    return (
        str(fields.get("username") or ""),
        str(fields.get("password") or ""),
        fields.get("next"),
    )


def create_auth_router(auth: AuthManager) -> APIRouter:
    """创建认证路由；调用方负责另行注册 AuthMiddleware。"""
    router = APIRouter()

    @router.get("/login", include_in_schema=False)
    async def login_page(request: Request) -> Response:
        if _request_user(request, auth) is not None:
            return RedirectResponse(
                _safe_next(request.query_params.get("next")),
                status_code=303,
            )
        return _page(LOGIN_PAGE)

    @router.get("/logout", include_in_schema=False)
    async def logout_page() -> Response:
        return _page(LOGOUT_PAGE)

    @router.post("/api/v1/auth/login", include_in_schema=False)
    async def login(request: Request) -> Response:
        username, password, form_next = await _credentials(request)
        client_ip = _client_ip(request)
        wants_json = _wants_json(request)

        try:
            session = auth.authenticate(username, password, client_ip)
        except LoginRateLimited as exc:
            headers = {"Retry-After": str(exc.retry_after)}
            if wants_json:
                return _error_response(
                    429,
                    "login_rate_limited",
                    str(exc),
                    details={"retry_after": exc.retry_after},
                    headers=headers,
                )
            return _page(LOGIN_PAGE, status_code=429, headers=headers)
        except InvalidCredentials:
            if wants_json:
                return _error_response(
                    401,
                    "invalid_credentials",
                    "用户名或密码错误",
                )
            return RedirectResponse(
                "/login?error=invalid_credentials",
                status_code=303,
            )

        next_value = (
            form_next
            if form_next is not None
            else request.query_params.get("next")
        )
        if wants_json:
            response: Response = JSONResponse(
                {
                    "username": session.user.username,
                    "role": session.user.role,
                    "expires_at": session.expires_at,
                }
            )
        else:
            response = RedirectResponse(
                _safe_next(next_value),
                status_code=303,
            )
        _session_cookie(
            response,
            auth,
            session.token,
            secure=_is_secure_request(request),
        )
        return response

    @router.post("/api/v1/auth/logout", include_in_schema=False)
    async def logout(request: Request) -> Response:
        token = request.cookies.get(auth.cookie_name)
        auth.logout(token)
        if _wants_json(request):
            response: Response = Response(status_code=204)
        else:
            response = RedirectResponse("/login", status_code=303)
        _clear_session_cookie(
            response,
            auth,
            secure=_is_secure_request(request),
        )
        return response

    @router.get("/api/v1/auth/me", include_in_schema=False)
    async def me(request: Request) -> Response:
        session = getattr(request.state, "auth_session", None)
        if session is None:
            session = auth.get_session(
                request.cookies.get(auth.cookie_name),
                touch=False,
            )
        if session is None:
            return _error_response(
                401,
                "authentication_required",
                "请先登录",
            )
        return JSONResponse(
            {
                "username": session.user.username,
                "role": session.user.role,
                "expires_at": session.expires_at,
            }
        )

    return router


class AuthMiddleware:
    """原生 ASGI 认证中间件，不读取响应体，兼容 SSE。"""

    def __init__(self, app: ASGIApp, auth: AuthManager) -> None:
        self.app = app
        self.auth = auth

    async def __call__(
        self,
        scope: Scope,
        receive: Receive,
        send: Send,
    ) -> None:
        if scope["type"] != "http":
            await self.app(scope, receive, send)
            return

        request = Request(scope, receive=receive)
        token = request.cookies.get(self.auth.cookie_name)
        session = self.auth.get_session(token, touch=True)
        if session is not None:
            state = scope.setdefault("state", {})
            state["auth_user"] = session.user
            state["auth_session"] = session

        path = str(scope.get("path") or "")
        if path in PUBLIC_PATHS:
            await self.app(scope, receive, send)
            return
        if session is not None:
            with usage_user_scope(session.user.username):
                await self.app(scope, receive, send)
            return

        if path == "/api" or path.startswith("/api/"):
            response = _error_response(
                401,
                "authentication_required",
                "请先登录",
            )
        else:
            query = scope.get("query_string", b"").decode("latin-1")
            target = path + (f"?{query}" if query else "")
            response = RedirectResponse(
                f"/login?next={quote(target, safe='')}",
                status_code=303,
            )
        await response(scope, receive, send)


def install_auth(app: FastAPI, auth: AuthManager) -> FastAPI:
    """把认证管理器、中间件和路由注册到 FastAPI 应用。"""
    app.state.auth_manager = auth
    app.add_middleware(AuthMiddleware, auth=auth)
    app.include_router(create_auth_router(auth))
    return app


class LocalAccessMiddleware:
    """本地模式仍提供统一用户身份，供对局归属与用量记录使用。"""

    def __init__(self, app: ASGIApp) -> None:
        self.app = app

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        if scope["type"] == "http":
            scope.setdefault("state", {})["auth_user"] = AuthUser("local", "admin")
            with usage_user_scope("local"):
                await self.app(scope, receive, send)
        else:
            await self.app(scope, receive, send)


def install_local_access(app: FastAPI) -> FastAPI:
    """仅供启动器在无账号配置且监听回环地址时启用。"""
    app.add_middleware(LocalAccessMiddleware)
    router = APIRouter()

    @router.get("/api/v1/auth/me", include_in_schema=False)
    async def me() -> Response:
        return JSONResponse({
            "username": "local", "role": "admin", "expires_at": 0, "local_mode": True,
        })

    @router.get("/login", include_in_schema=False)
    @router.get("/logout", include_in_schema=False)
    async def local_page() -> Response:
        return RedirectResponse("/dashboard", status_code=303)

    @router.post("/api/v1/auth/logout", include_in_schema=False)
    async def logout() -> Response:
        return Response(status_code=204)

    app.include_router(router)
    return app


__all__ = [
    "AuthMiddleware",
    "PUBLIC_PATHS",
    "create_auth_router",
    "install_auth",
]
