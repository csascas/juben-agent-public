"""把 Vite 构建产物挂在同一个进程上（前端与 API 同源，无需 CORS）。"""
import os
from typing import Optional

from fastapi import FastAPI, HTTPException
from fastapi.responses import FileResponse
from fastapi.staticfiles import StaticFiles

#: 前端构建产物相对项目根目录的位置
FRONTEND_DIR_PARTS = ("web", "dist")

#: 这些前缀永远不该被 SPA 的 catch-all 接管
_RESERVED_PREFIXES = ("api/",)
_RESERVED_EXACT = frozenset(
    {
        "login",
        "logout",
        "openapi.json",
        "docs",
        "redoc",
        "docs/oauth2-redirect",
    }
)


def frontend_dist(project_root: str) -> str:
    """返回前端构建产物目录的绝对路径（可能不存在）。"""
    return os.path.join(os.path.abspath(project_root), *FRONTEND_DIR_PARTS)


def attach_frontend(api: FastAPI, project_root: str) -> Optional[str]:
    """若存在前端构建产物，则挂载 /assets 与 SPA 回退路由。

    返回实际挂载的目录；没有构建产物时返回 ``None``，此时应用保持纯 API 行为
    （测试与容器场景都不需要前端文件）。
    """
    dist = frontend_dist(project_root)
    index = os.path.join(dist, "index.html")
    if not os.path.isfile(index):
        return None

    assets = os.path.join(dist, "assets")
    if os.path.isdir(assets):
        api.mount("/assets", StaticFiles(directory=assets), name="frontend-assets")

    root = os.path.realpath(dist)

    @api.get("/{full_path:path}", include_in_schema=False)
    async def spa_fallback(full_path: str) -> FileResponse:
        """命中真实文件就返回文件，否则回退到 index.html 交给前端路由。"""
        if full_path.startswith(_RESERVED_PREFIXES) or full_path in _RESERVED_EXACT:
            raise HTTPException(status_code=404, detail="Not Found")

        if full_path:
            candidate = os.path.realpath(os.path.join(root, full_path))
            if candidate == root or candidate.startswith(root + os.sep):
                if os.path.isfile(candidate):
                    return FileResponse(candidate)

        return FileResponse(index, headers={"Cache-Control": "no-cache"})

    return dist
