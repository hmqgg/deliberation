"""Zero-config local HTTP daemon serving the read-only Live Blackboard Web UI, SSE, and `/mcp`.

Uses only `starlette` and `uvicorn` (already installed via `mcp`) with zero extra dependencies.
"""

from __future__ import annotations

import argparse
import asyncio
import json
import os
import signal
import socket
import subprocess
import sys
import time
import urllib.error
import urllib.request
from collections.abc import AsyncIterator, Iterator
from contextlib import AsyncExitStack, ExitStack, asynccontextmanager, contextmanager, suppress
from importlib.resources import files
from pathlib import Path
from types import ModuleType
from typing import Any

import uvicorn
from starlette.applications import Starlette
from starlette.requests import Request
from starlette.responses import HTMLResponse, JSONResponse, Response, StreamingResponse
from starlette.routing import BaseRoute, Route
from starlette.types import ASGIApp, Receive, Scope, Send

from deliberation_mcp import __version__
from deliberation_mcp.board import BoardError, DiscussionBoard
from deliberation_mcp.db import default_db_path
from deliberation_mcp.stats import _BLIND_OVERLAP_TAGS

_fcntl: ModuleType | None
try:
    import fcntl as _fcntl
except ImportError:  # pragma: no cover
    _fcntl = None

DEFAULT_HOST = "127.0.0.1"
DEFAULT_VIEWER_PORT = 43821
DEFAULT_IDLE_SECONDS = 1800
DEFAULT_STARTUP_TIMEOUT_SECONDS = 3.0
DEFAULT_SETTLED_GRACE_SECONDS = 15.0

_DETACH_LAUNCHER = (
    "import os, subprocess, sys; "
    "p = subprocess.Popen("
    "sys.argv[1:], stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, "
    "stderr=subprocess.DEVNULL, start_new_session=True, close_fds=True); "
    "sys.stdout.write(str(p.pid)); sys.stdout.flush(); os._exit(0)"
)


def _viewer_disabled() -> bool:
    return os.environ.get("DELIBERATION_DISABLE_VIEWER", "").strip().lower() in {"1", "true", "yes"}


def viewer_host_from_env() -> str:
    return os.environ.get("DELIBERATION_HOST", "").strip() or DEFAULT_HOST


def viewer_port_from_env() -> int:
    port = int(os.environ.get("DELIBERATION_PORT", "").strip() or DEFAULT_VIEWER_PORT)
    if not 0 <= port <= 65535:
        raise ValueError("DELIBERATION_PORT must be between 0 and 65535")
    return port


def _state_path(db_path: Path) -> Path:
    return db_path.parent / "viewer.json"


@contextmanager
def _publish_viewer(db_path: Path, port: int) -> Iterator[None]:
    path = _state_path(db_path)
    record = json.dumps({"pid": os.getpid(), "port": port, "db_path": str(db_path)}).encode()
    written = False
    with suppress(OSError):
        path.write_bytes(record)
        written = True
    try:
        yield
    finally:
        with suppress(OSError):
            if written and path.read_bytes() == record:
                path.unlink()


def _lock_path(db_path: Path) -> Path:
    return db_path.parent / "viewer.lock"


@contextmanager
def _viewer_lock(lock_file: Path) -> Iterator[None]:
    if _fcntl is None:
        yield
        return
    with lock_file.open("a+") as lf:
        _fcntl.flock(lf.fileno(), _fcntl.LOCK_EX)
        try:
            yield
        finally:
            _fcntl.flock(lf.fileno(), _fcntl.LOCK_UN)


def _terminate_pid(pid: int, *, grace: float = 0.5) -> None:
    if pid <= 0:
        return
    try:
        os.kill(pid, signal.SIGTERM)
    except OSError:
        return
    deadline = time.monotonic() + max(0.05, grace)
    while time.monotonic() < deadline:
        try:
            os.kill(pid, 0)
        except (ProcessLookupError, PermissionError):
            return
        time.sleep(0.04)
    try:
        os.kill(pid, getattr(signal, "SIGKILL", signal.SIGTERM))
    except OSError:
        pass


def _fetch_health(port: int, *, touch: bool = False) -> dict[str, Any] | None:
    url = f"http://127.0.0.1:{port}/healthz" + ("?touch=1" if touch else "")
    try:
        with urllib.request.urlopen(url, timeout=0.4) as resp:
            if resp.status != 200:
                return None
            data = json.loads(resp.read().decode("utf-8"))
            return data if isinstance(data, dict) else None
    except (OSError, ValueError, urllib.error.URLError):
        return None


def _pick_free_port(preferred: int = DEFAULT_VIEWER_PORT, host: str = DEFAULT_HOST) -> int:
    for candidate in (preferred, 0):
        # Probe without SO_REUSEADDR and check loopback separately so macOS doesn't alias 0.0.0.0 over 127.0.0.1.
        if candidate != 0 and _fetch_health(candidate) is not None:
            continue
        try:
            with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as sock:
                sock.bind((host, candidate))
                bound_port = int(sock.getsockname()[1])
            if host == "0.0.0.0":
                with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as lo:
                    lo.bind(("127.0.0.1", bound_port))
            return bound_port
        except OSError:
            continue
    raise RuntimeError("Could not bind a local port for the deliberation service")


def _try_reuse_or_retire(
    port: int,
    *,
    resolved_db: Path,
    state_file: Path,
    expected_pid: int | None = None,
) -> str | None:
    health = _fetch_health(port)
    if (
        health is None
        or not bool(health.get("ok"))
        or str(health.get("db_path")) != str(resolved_db)
    ):
        return None
    hpid = int(health.get("pid", 0) or 0)
    if str(health.get("version")) == __version__:
        renewed = _fetch_health(port, touch=True)
        if renewed is None or renewed.get("pid") != health.get("pid"):
            return None
        if hpid > 0 and hpid != expected_pid:
            try:
                state_file.write_text(
                    json.dumps({"pid": hpid, "port": port, "db_path": str(resolved_db)}),
                    encoding="utf-8",
                )
            except OSError:
                pass
        return f"http://127.0.0.1:{port}"
    if health.get("managed") is True and hpid > 0 and (expected_pid is None or hpid == expected_pid):
        _terminate_pid(hpid, grace=1.5)
    return None


def ensure_viewer_running(
    db_path: Path | str | None = None,
    *,
    startup_timeout: float = DEFAULT_STARTUP_TIMEOUT_SECONDS,
) -> str | None:
    """Discover or launch a viewer on IPv4 loopback. Return None if unavailable."""
    if _viewer_disabled():
        return None
    try:
        resolved_db = (
            Path(db_path).expanduser() if db_path is not None else default_db_path()
        ).resolve()
        resolved_db.parent.mkdir(parents=True, exist_ok=True)
        state_file = _state_path(resolved_db)
        preferred_port = viewer_port_from_env()
        bind_host = viewer_host_from_env()
        with _viewer_lock(_lock_path(resolved_db)):
            probed: set[int] = set()
            if state_file.exists():
                try:
                    saved = json.loads(state_file.read_text(encoding="utf-8"))
                    port = int(saved["port"])
                    spid = int(saved.get("pid", 0))
                    if 0 < port <= 65535:
                        probed.add(port)
                        url = _try_reuse_or_retire(
                            port,
                            resolved_db=resolved_db,
                            state_file=state_file,
                            expected_pid=spid if spid > 0 else None,
                        )
                        if url is not None:
                            return url
                except (OSError, KeyError, TypeError, ValueError):
                    pass

            if preferred_port > 0 and preferred_port not in probed:
                url = _try_reuse_or_retire(
                    preferred_port, resolved_db=resolved_db, state_file=state_file
                )
                if url is not None:
                    return url

            port = _pick_free_port(preferred=preferred_port, host=bind_host)
            launch = subprocess.run(
                [
                    sys.executable,
                    "-c",
                    _DETACH_LAUNCHER,
                    sys.executable,
                    "-m",
                    "deliberation_mcp.viewer",
                    "--managed",
                    "--db",
                    str(resolved_db),
                    "--host",
                    bind_host,
                    "--port",
                    str(port),
                ],
                stdin=subprocess.DEVNULL,
                capture_output=True,
                text=True,
                check=False,
                timeout=5.0,
            )
            raw_pid = launch.stdout.strip()
            if launch.returncode != 0 or not raw_pid.isdigit():
                return None
            vpid = int(raw_pid)

            deadline = time.monotonic() + max(0.05, float(startup_timeout))
            while time.monotonic() < deadline:
                health = _fetch_health(port)
                if (
                    health is not None
                    and bool(health.get("ok"))
                    and health.get("pid") == vpid
                    and str(health.get("db_path")) == str(resolved_db)
                    and str(health.get("version")) == __version__
                ):
                    return f"http://127.0.0.1:{port}"
                try:
                    os.kill(vpid, 0)
                except ProcessLookupError:
                    return None
                except PermissionError:
                    pass
                time.sleep(0.08)

            _terminate_pid(vpid, grace=0.5)
            return None
    except Exception:
        # The optional viewer can fail after room_open has already committed.
        return None


def create_viewer_app(
    board: DiscussionBoard,
    *,
    host: str = DEFAULT_HOST,
    port: int = DEFAULT_VIEWER_PORT,
    base_url: str | None = None,
    mount_mcp: bool = True,
    publish_discovery: bool = False,
    managed: bool = False,
    idle_seconds: int = DEFAULT_IDLE_SECONDS,
    poll_interval: float = 0.6,
    settled_grace_seconds: float = DEFAULT_SETTLED_GRACE_SECONDS,
) -> Starlette:
    """Create the Starlette app serving the read-only Blackboard Web UI, SSE, and `/mcp`."""
    state: dict[str, Any] = {
        "last_activity": time.monotonic(),
        "active_streams": 0,
        "server": None,
    }
    effective_base_url = base_url or f"http://127.0.0.1:{port}"

    def _touch() -> None:
        state["last_activity"] = time.monotonic()

    def _track_activity(inner: ASGIApp) -> ASGIApp:
        """Count in-flight `/mcp` requests as activity so the idle watchdog never reaps them."""

        async def _app(scope: Scope, receive: Receive, send: Send) -> None:
            _touch()
            state["active_streams"] += 1
            try:
                await inner(scope, receive, send)
            finally:
                state["active_streams"] = max(0, state["active_streams"] - 1)
                _touch()

        return _app

    mcp_routes: list[BaseRoute] = []
    mcp_session_mgr: Any = None
    if mount_mcp:
        from deliberation_mcp.server import create_server

        mcp_srv = create_server(board, base_url=effective_base_url)
        mcp_starlette = mcp_srv.streamable_http_app(
            streamable_http_path="/mcp",
            stateless_http=True,
            host=host,
        )
        mcp_routes = list(mcp_starlette.routes)
        for mcp_route in mcp_routes:
            if isinstance(mcp_route, Route):
                mcp_route.app = _track_activity(mcp_route.app)
        mcp_session_mgr = mcp_srv.session_manager

    @asynccontextmanager
    async def lifespan(_app: Starlette) -> AsyncIterator[None]:
        watchdog: asyncio.Task[None] | None = None
        async with AsyncExitStack() as stack:
            if mcp_session_mgr is not None:
                await stack.enter_async_context(mcp_session_mgr.run())
            if publish_discovery:
                stack.enter_context(_publish_viewer(board.db_path.resolve(), port))
            if idle_seconds > 0:

                async def _idle_loop() -> None:
                    while True:
                        await asyncio.sleep(min(30.0, max(1.0, idle_seconds / 4)))
                        if (
                            state["active_streams"] == 0
                            and (time.monotonic() - state["last_activity"]) >= idle_seconds
                        ):
                            srv = state.get("server")
                            if srv is not None:
                                srv.should_exit = True
                            return

                watchdog = asyncio.create_task(_idle_loop())
            try:
                yield
            finally:
                if watchdog is not None:
                    watchdog.cancel()

    async def healthz(request: Request) -> JSONResponse:
        if request.query_params.get("touch") == "1":
            _touch()
        return JSONResponse(
            {
                "ok": True,
                "pid": os.getpid(),
                "version": __version__,
                "managed": managed,
                "host": host,
                "port": port,
                "mcp_path": "/mcp" if mount_mcp else None,
                "db_path": str(board.db_path.resolve()),
            }
        )

    static = files("deliberation_mcp").joinpath("static")
    html = (
        static.joinpath("index.html").read_text(encoding="utf-8")
        .replace("__VERSION__", __version__)
        .replace("__BLIND_OVERLAP_TAGS__", json.dumps(sorted(_BLIND_OVERLAP_TAGS)))
    )
    assets = {
        name: Response(static.joinpath(name).read_bytes(), media_type=media_type)
        for name, media_type in (("style.css", "text/css"), ("app.js", "text/javascript"))
    }

    async def asset(request: Request) -> Response:
        return assets.get(request.path_params["name"]) or Response(status_code=404)

    async def index(request: Request) -> HTMLResponse:
        _touch()
        prefix = "../static" if "room_id" in request.path_params else "./static"
        return HTMLResponse(html.replace("__STATIC__", prefix))

    async def api_rooms(request: Request) -> JSONResponse:
        _touch()
        raw_limit = request.query_params.get("limit", "50")
        limit = int(raw_limit) if raw_limit.isdigit() else 50
        rooms = await asyncio.to_thread(board.list_rooms, limit=limit)
        return JSONResponse(rooms)

    async def api_room_detail(request: Request) -> JSONResponse:
        _touch()
        room_id = request.path_params["room_id"]
        try:
            snapshot = await asyncio.to_thread(board.get_viewer_snapshot, room_id=room_id)
        except BoardError as err:
            return JSONResponse({"error": err.code, "message": err.message}, status_code=404)
        return JSONResponse(snapshot)

    async def api_room_stream(request: Request) -> StreamingResponse:
        _touch()
        room_id = request.path_params["room_id"]

        async def _events() -> AsyncIterator[bytes]:
            state["active_streams"] += 1
            last_marker: tuple[int, str, int] | None = None
            last_ping = time.monotonic()
            settled_since: float | None = None
            try:
                while True:
                    srv = state.get("server")
                    if srv is not None and getattr(srv, "should_exit", False):
                        break
                    if await request.is_disconnected():
                        break
                    marker = await asyncio.to_thread(board.get_room_marker, room_id)
                    if marker is None:
                        yield b'event: error\ndata: {"error":"ROOM_NOT_FOUND"}\n\n'
                        break
                    if marker != last_marker:
                        snapshot = await asyncio.to_thread(
                            board.get_viewer_snapshot, room_id=room_id
                        )
                        payload = json.dumps(snapshot, ensure_ascii=False)
                        yield f"event: snapshot\ndata: {payload}\n\n".encode()
                        last_marker = marker
                        settled_since = None
                        _touch()
                        last_ping = time.monotonic()
                    elif time.monotonic() - last_ping >= 15.0:
                        yield b": keepalive\n\n"
                        last_ping = time.monotonic()

                    if marker[1] == "closed":
                        now_m = time.monotonic()
                        if settled_since is None:
                            settled_since = now_m
                        if settled_grace_seconds > 0 and (now_m - settled_since) >= settled_grace_seconds:
                            done_payload = json.dumps(
                                {"room_id": room_id, "phase": "closed", "seq": marker[0]},
                                ensure_ascii=False,
                            )
                            yield f"event: settled\ndata: {done_payload}\n\n".encode()
                            break
                        await asyncio.sleep(min(2.0, poll_interval * 2))
                    else:
                        settled_since = None
                        await asyncio.sleep(poll_interval)
            finally:
                state["active_streams"] = max(0, state["active_streams"] - 1)
                _touch()

        return StreamingResponse(
            _events(),
            media_type="text/event-stream",
            headers={
                "Cache-Control": "no-cache",
                "Connection": "keep-alive",
                "X-Accel-Buffering": "no",
            },
        )

    async def api_stats(request: Request) -> JSONResponse:
        _touch()
        raw_limit = request.query_params.get("limit_rooms", "200")
        raw_min = request.query_params.get("min_sample_threshold", "5")
        limit_rooms = int(raw_limit) if raw_limit.isdigit() else 200
        min_sample = int(raw_min) if raw_min.isdigit() else 5
        stats = await asyncio.to_thread(
            board.get_model_stats,
            limit_rooms=limit_rooms,
            min_sample_threshold=min_sample,
        )
        return JSONResponse(stats)

    routes: list[BaseRoute] = [
        Route("/healthz", healthz),
        Route("/", index),
        Route("/stats", index),
        Route("/static/{name}", asset),
        Route("/rooms/{room_id:str}", index),
        Route("/api/rooms", api_rooms),
        Route("/api/rooms/{room_id:str}", api_room_detail),
        Route("/api/rooms/{room_id:str}/stream", api_room_stream),
        Route("/api/stats", api_stats),
        *mcp_routes,
    ]
    app = Starlette(routes=routes, lifespan=lifespan)
    app.state.viewer_runtime = state
    return app


@contextmanager
def _listen_sockets(host: str, port: int) -> Iterator[list[socket.socket]]:
    """Listen on the resolved addresses at one port, adding the other family for wildcard hosts."""
    addresses = socket.getaddrinfo(host or "0.0.0.0", port, type=socket.SOCK_STREAM)
    with ExitStack() as stack:
        sockets = []
        for family, _, _, _, address in addresses:
            numeric_host, _ = socket.getnameinfo(address, socket.NI_NUMERICHOST)
            sock = stack.enter_context(socket.create_server((numeric_host, port), family=family))
            sockets.append(sock)
            port = sock.getsockname()[1]
        if host in ("0.0.0.0", "::", ""):
            other, family = ("0.0.0.0", socket.AF_INET) if host == "::" else ("::", socket.AF_INET6)
            with suppress(OSError):
                sock = stack.enter_context(socket.create_server((other, port), family=family))
                sockets.append(sock)
        yield sockets


def run_http_server(
    *,
    db_path: Path | str | None = None,
    host: str = DEFAULT_HOST,
    port: int = DEFAULT_VIEWER_PORT,
    idle_seconds: int = DEFAULT_IDLE_SECONDS,
    managed: bool = False,
) -> None:
    """Run the unified HTTP server (Web UI + SSE + Streamable HTTP `/mcp`)."""
    board = DiscussionBoard(db_path)
    with _listen_sockets(host, port) as listen_socks:
        port = listen_socks[0].getsockname()[1]
        app = create_viewer_app(
            board, host=host, port=port, idle_seconds=idle_seconds,
            publish_discovery=True, managed=managed,
        )
        config = uvicorn.Config(
            app,
            host=host,
            port=port,
            log_level="info",
            access_log=True,
            proxy_headers=True,
            forwarded_allow_ips="127.0.0.1",
            timeout_graceful_shutdown=2,
        )
        server = uvicorn.Server(config)
        app.state.viewer_runtime["server"] = server
        server.run(sockets=listen_socks)


def main() -> None:
    parser = argparse.ArgumentParser(
        description="Deliberation Blackboard HTTP service (read-only Web UI + Streamable HTTP /mcp)."
    )
    parser.add_argument("--db", default="", help="Path to SQLite rooms.db")
    parser.add_argument("--managed", action="store_true", help=argparse.SUPPRESS)
    parser.add_argument("--host", default=viewer_host_from_env())
    parser.add_argument("--port", type=int, default=viewer_port_from_env())
    parser.add_argument(
        "--idle-seconds",
        type=int,
        default=int(os.environ.get("DELIBERATION_VIEWER_IDLE_SECONDS", str(DEFAULT_IDLE_SECONDS))),
    )
    args = parser.parse_args()
    run_http_server(
        db_path=args.db or None,
        host=args.host,
        port=args.port,
        idle_seconds=args.idle_seconds,
        managed=args.managed,
    )


if __name__ == "__main__":
    main()
