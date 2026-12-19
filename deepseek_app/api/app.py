"""FastAPI application factory for the Juben modular monolith."""
import os
from contextlib import asynccontextmanager
from typing import Any, Dict, Optional

from fastapi import FastAPI, Request
from fastapi.exception_handlers import request_validation_exception_handler
from fastapi.exceptions import RequestValidationError
from fastapi.responses import JSONResponse

from ..api_log import set_debug_enabled
from ..application.session import GameSessionFactory
from ..application.room_service import RoomManager
from ..config import ConfigManager
from ..llm import build_llm_client
from .auth import AuthManager, load_auth_for_host
from .auth_routes import install_auth, install_local_access
from .errors import ApiError
from .registry import SessionLimitError, SessionNotFoundError, SessionRegistry
from .routes import router
from .room_routes import router as room_router
from .static import attach_frontend
from .usage_routes import router as usage_router


#: 兼容旧名字：客户端构造逻辑已挪到 ``deepseek_app.llm``，供 config 路由复用
_build_client = build_llm_client


def create_app(
    project_root: Optional[str] = None,
    *,
    registry: Optional[SessionRegistry] = None,
    client: Any = None,
    config: Optional[Dict[str, Any]] = None,
    auth: Optional[AuthManager] = None,
    room_manager: Optional[RoomManager] = None,
    local_mode: bool = False,
) -> FastAPI:
    """Create the API adapter.

    Dependencies can be injected for tests or for a larger server composition
    root. The default path loads ``config.ini`` and creates a model client only
    when API key, model and endpoint settings are all present.
    """
    root = os.path.abspath(project_root or os.getcwd())
    if registry is not None:
        runtime_config = (
            dict(config)
            if config is not None
            else registry.config
        )
        runtime_client = client if client is not None else registry.client
    else:
        runtime_config = (
            dict(config)
            if config is not None
            else ConfigManager(root).load()
        )
        runtime_client = (
            client
            if client is not None
            else _build_client(runtime_config)
        )
    set_debug_enabled(runtime_config.get("debug", 0))
    session_registry = registry or SessionRegistry(
        GameSessionFactory(root),
        root,
        client=runtime_client,
        config=runtime_config,
    )
    rooms = room_manager or RoomManager(
        root,
        GameSessionFactory(root),
        storage_root=root,
        client=runtime_client,
        config=runtime_config,
    )

    @asynccontextmanager
    async def lifespan(_app: FastAPI):
        yield
        session_registry.close_all()
        rooms.close_all()

    api = FastAPI(
        title="DeepSeek Juben API",
        version="0.1.0",
        description="剧本杀 Web 应用的 FastAPI adapter。",
        lifespan=lifespan,
    )
    api.state.project_root = root
    api.state.config = runtime_config
    api.state.client = runtime_client
    api.state.session_registry = session_registry
    api.state.room_manager = rooms
    api.state.auth_manager = auth

    @api.exception_handler(RequestValidationError)
    async def _handle_request_validation(
        request: Request,
        exc: RequestValidationError,
    ):
        path = request.url.path.rstrip("/")
        if request.method == "PUT" and path.endswith("/relation-board"):
            return JSONResponse(
                status_code=400,
                content={
                    "error": {
                        "code": "invalid_relation_board",
                        "message": "人物关系板数据不合法",
                        "details": {},
                    }
                },
            )
        return await request_validation_exception_handler(request, exc)

    @api.exception_handler(ApiError)
    async def _handle_api_error(_request: Request, exc: ApiError):
        return JSONResponse(status_code=exc.status_code, content=exc.payload())

    @api.exception_handler(KeyError)
    async def _handle_key_error(_request: Request, exc: KeyError):
        return JSONResponse(
            status_code=404,
            content={
                "error": {
                    "code": "not_found",
                    "message": str(exc).strip("'"),
                    "details": {},
                }
            },
        )

    @api.exception_handler(SessionNotFoundError)
    async def _handle_session_not_found(
        _request: Request,
        exc: SessionNotFoundError,
    ):
        return JSONResponse(
            status_code=404,
            content={
                "error": {
                    "code": "session_not_found",
                    "message": f"会话 '{str(exc).strip(chr(39))}' 不存在",
                    "details": {},
                }
            },
        )

    @api.exception_handler(ValueError)
    async def _handle_value_error(_request: Request, exc: ValueError):
        return JSONResponse(
            status_code=400,
            content={
                "error": {
                    "code": "invalid_request",
                    "message": str(exc),
                    "details": {},
                }
            },
        )

    @api.exception_handler(SessionLimitError)
    async def _handle_session_limit(_request: Request, exc: SessionLimitError):
        return JSONResponse(
            status_code=429,
            content={
                "error": {
                    "code": "session_limit_reached",
                    "message": str(exc),
                    "details": {
                        "max_sessions": session_registry.max_sessions,
                    },
                }
            },
        )

    if auth is not None:
        install_auth(api, auth)
    elif local_mode:
        install_local_access(api)
    api.include_router(router)
    api.include_router(room_router)
    api.include_router(usage_router)
    api.state.frontend_dir = attach_frontend(api, root)
    return api


def create_default_app(
    project_root: Optional[str] = None,
    *,
    host: Optional[str] = None,
) -> FastAPI:
    """按监听地址与账号配置选择本地模式或多账号登录。"""
    root = os.path.abspath(
        project_root
        or os.environ.get("JUBEN_PROJECT_ROOT")
        or os.getcwd()
    )
    # 未经启动器声明监听地址的应用工厂，继续要求账号配置。
    bind_host = host or os.environ.get("JUBEN_HOST") or os.environ.get("JUBEN_API_HOST") or ""
    auth = load_auth_for_host(root, bind_host)
    return create_app(root, auth=auth, local_mode=auth is None)


def __getattr__(name: str):
    """Lazily build the default authenticated app instead of creating an unauthenticated instance at import time."""
    if name == "app":
        return create_default_app()
    raise AttributeError(f"module {__name__!r} has no attribute {name!r}")


__all__ = ["app", "create_app", "create_default_app"]
