"""本地一键启动：一个进程同时提供 API 与前端页面。

用法::

    python -m deepseek_app.server            # 启动并自动打开浏览器
    python -m deepseek_app.server --no-browser --port 8123
    python -m deepseek_app.server --reload   # 开发时热重载

设计取舍：单进程单体。前端由 Uvicorn 直接托管，因此不存在跨域配置，
也没有第二个端口需要记住；打包成 EXE 时只需要拉起这一个进程。
"""
import argparse
import os
import socket
import sys
import threading
import webbrowser
from typing import Optional, Sequence

import uvicorn

from .api.app import create_default_app
from .api.auth import AuthConfigError, load_auth_for_host
from .api.static import frontend_dist

DEFAULT_HOST = "127.0.0.1"
DEFAULT_PORT = 8000


def _port_available(host: str, port: int) -> bool:
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as sock:
        sock.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
        try:
            sock.bind((host, port))
        except OSError:
            return False
    return True


def _pick_port(host: str, preferred: int, *, span: int = 20) -> int:
    """优先使用 preferred，被占用时向后找一个可用端口。"""
    for candidate in range(preferred, preferred + span):
        if _port_available(host, candidate):
            return candidate
    raise SystemExit(f"端口 {preferred} 起连续 {span} 个端口都被占用了，请用 --port 指定其它端口。")


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="python -m deepseek_app.server",
        description="启动剧本杀主持人助手（API + 前端，单进程）",
    )
    parser.add_argument(
        "--host",
        default=os.environ.get("JUBEN_HOST", DEFAULT_HOST),
        help=f"监听地址，默认 {DEFAULT_HOST}（仅本机可访问）",
    )
    parser.add_argument(
        "--port",
        type=int,
        default=int(os.environ.get("JUBEN_PORT", DEFAULT_PORT)),
        help=f"监听端口，默认 {DEFAULT_PORT}；被占用时自动向后寻找",
    )
    parser.add_argument(
        "--project-root",
        default=os.getcwd(),
        help="项目根目录（剧本目录与 web/dist 都在这里），默认当前目录",
    )
    parser.add_argument(
        "--no-browser",
        action="store_true",
        help="启动后不要自动打开浏览器",
    )
    parser.add_argument(
        "--no-port-fallback",
        action="store_true",
        help="端口被占用时直接报错，而不是自动换端口",
    )
    parser.add_argument(
        "--reload",
        action="store_true",
        help="开发模式：改动 Python 代码自动重启（前端请用 npm run dev）",
    )
    parser.add_argument(
        "--log-level",
        default=os.environ.get("JUBEN_LOG_LEVEL", "info"),
        choices=["critical", "error", "warning", "info", "debug", "trace"],
        help="Uvicorn 日志级别，默认 info",
    )
    return parser


def main(argv: Optional[Sequence[str]] = None) -> int:
    args = build_parser().parse_args(argv)
    root = os.path.abspath(args.project_root)

    if args.no_port_fallback:
        port = args.port
    else:
        port = _pick_port(args.host, args.port)
        if port != args.port:
            print(f"[juben] 端口 {args.port} 被占用，改用 {port}")

    dist = frontend_dist(root)
    if not os.path.isfile(os.path.join(dist, "index.html")):
        print(
            "[juben] 警告：没有找到前端构建产物 web/dist。\n"
            "        现在只会提供 API。构建前端：\n"
            "          cd web && npm install && npm run build",
            file=sys.stderr,
        )

    url = f"http://{args.host}:{port}/"
    try:
        auth = load_auth_for_host(root, args.host)
    except AuthConfigError as exc:
        print(f"[juben] 无法启动：{exc}", file=sys.stderr)
        print(
            "[juben] auth.json 里是明文账号密码，不随仓库分发，需要自己生成一份：\n"
            "          pnpm init:auth\n"
            "        生成后请先改掉里面的默认密码，再重新启动。",
            file=sys.stderr,
        )
        return 2
    if auth is None:
        print("[juben] 本地模式：无需账号登录，打开网页即可使用。", flush=True)
    # reload 的应用工厂必须沿用实际监听地址，避免与环境中的旧地址不一致。
    os.environ["JUBEN_HOST"] = args.host
    if args.reload:
        # reload 模式必须用 import string，此时以 cwd 为项目根目录
        target = "deepseek_app.api.app:create_default_app"
        os.environ["JUBEN_PROJECT_ROOT"] = root
        # 只盯 Python 源码目录：否则 uvicorn 会去扫 web/node_modules 里的几万个
        # 文件，既慢又会被前端构建产物触发无谓重启。
        watch_dirs = [
            os.path.join(os.getcwd(), name)
            for name in ("deepseek_app", "juben_killer")
            if os.path.isdir(os.path.join(os.getcwd(), name))
        ] or None
        uvicorn.run(
            target,
            host=args.host,
            port=port,
            reload=True,
            factory=True,
            reload_dirs=watch_dirs,
            reload_includes=["*.py"],
            log_level=args.log_level,
        )
        return 0

    app = create_default_app(root, host=args.host)
    if not args.no_browser:
        threading.Timer(1.2, lambda: webbrowser.open(url)).start()

    print(f"[juben] 剧本杀主持人助手已启动：{url}")
    print("[juben] 按 Ctrl+C 停止服务")
    try:
        uvicorn.run(app, host=args.host, port=port, log_level=args.log_level)
    except KeyboardInterrupt:  # pragma: no cover - 交互式中断
        pass
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
