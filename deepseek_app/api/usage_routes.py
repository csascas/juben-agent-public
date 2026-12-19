"""Read-only model usage statistics endpoints."""
from typing import Literal

from fastapi import APIRouter, Query, Request
from starlette.concurrency import run_in_threadpool

from ..api_log import read_usage_records
from ..usage_stats import (
    available_usernames,
    build_timeseries,
    filter_username,
    query_records,
    summarize_window,
)
from .auth import AuthUser
from .errors import ApiError
from .schemas import (
    UsageRecordsResponse,
    UsageSummaryResponse,
    UsageTimeseriesResponse,
    UsageWindow,
)


router = APIRouter(prefix="/api/v1")


def _auth_user(request: Request) -> AuthUser:
    user = getattr(request.state, "auth_user", None)
    if user is None:
        raise ApiError(
            status_code=401,
            code="authentication_required",
            message="请先登录",
        )
    return user


def _usage_scope(request: Request, username: str) -> str:
    """Resolve the effective account filter and prevent cross-user access."""
    user = _auth_user(request)
    requested = username.strip()
    if user.role != "admin":
        if requested and requested != user.username:
            raise ApiError(
                status_code=403,
                code="admin_required",
                message="普通用户只能查看自己的 API 用量",
            )
        return user.username
    return requested


@router.get("/usage/summary", response_model=UsageSummaryResponse)
async def usage_summary(
    request: Request,
    window: UsageWindow = Query(default="24h"),
    username: str = Query(default="", max_length=100),
) -> UsageSummaryResponse:
    records = await run_in_threadpool(read_usage_records)
    user = _auth_user(request)
    scope = _usage_scope(request, username)
    summary = summarize_window(
        filter_username(records, scope),
        window=window,
    )
    summary["available_users"] = (
        available_usernames(records)
        if user.role == "admin"
        else [user.username]
    )
    return UsageSummaryResponse.model_validate(summary)


@router.get("/usage/timeseries", response_model=UsageTimeseriesResponse)
async def usage_timeseries(
    request: Request,
    window: UsageWindow = Query(default="24h"),
    username: str = Query(default="", max_length=100),
) -> UsageTimeseriesResponse:
    records = await run_in_threadpool(read_usage_records)
    scope = _usage_scope(request, username)
    return UsageTimeseriesResponse.model_validate(
        build_timeseries(filter_username(records, scope), window=window)
    )


@router.get("/usage/records", response_model=UsageRecordsResponse)
async def usage_records(
    request: Request,
    window: UsageWindow = Query(default="24h"),
    username: str = Query(default="", max_length=100),
    page: int = Query(default=1, ge=1),
    size: int = Query(default=20, ge=1, le=100),
    status: Literal["", "success", "error"] = Query(default=""),
    model: str = Query(default="", max_length=200),
    actor: str = Query(default="", max_length=100),
    kind: str = Query(default="", max_length=100),
    sort: Literal["timestamp", "total_tokens", "latency_ms"] = Query(
        default="timestamp"
    ),
    order: Literal["asc", "desc"] = Query(default="desc"),
) -> UsageRecordsResponse:
    records = await run_in_threadpool(read_usage_records)
    scope = _usage_scope(request, username)
    return UsageRecordsResponse.model_validate(
        query_records(
            filter_username(records, scope),
            window=window,
            page=page,
            size=size,
            status=status,
            model=model,
            actor=actor,
            kind=kind,
            sort=sort,
            order=order,
        )
    )


__all__ = ["router"]
