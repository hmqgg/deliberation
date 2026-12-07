"""Zero-config, single-instance lazy local HTTP + SSE read-only Web UI viewer.

Shares the exact same SQLite WAL ledger as all stdio MCP processes. Uses only `starlette`
and `uvicorn` already installed as transitive dependencies of `mcp` (zero extra packages).
"""

from __future__ import annotations

import argparse
import asyncio
import fcntl
import json
import os
import signal
import socket
import subprocess
import sys
import time
import urllib.error
import urllib.request
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from pathlib import Path
from typing import Any

import uvicorn
from starlette.applications import Starlette
from starlette.requests import Request
from starlette.responses import HTMLResponse, JSONResponse, StreamingResponse
from starlette.routing import Route

from deliberation_mcp import __version__
from deliberation_mcp.models import DeliberationError
from deliberation_mcp.store import DeliberationStore, default_db_path
from deliberation_mcp.ui_page import UI_HTML

DEFAULT_VIEWER_PORT = 43821
DEFAULT_IDLE_SECONDS = 1800  # Exit cleanly after 30m idle with zero SSE clients.

# Spawns the detached viewer in a short-lived child that exits immediately via os._exit(0)
# so the viewer is reparented to init/launchd (zero zombies and zero Popen ResourceWarnings).
_DETACH_LAUNCHER = (
    "import os, subprocess, sys; "
    "p = subprocess.Popen("
    "sys.argv[1:], stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, "
    "stderr=subprocess.DEVNULL, start_new_session=True, close_fds=True); "
    "sys.stdout.write(str(p.pid)); sys.stdout.flush(); os._exit(0)"
)


def _viewer_disabled() -> bool:
    return os.environ.get("DELIBERATION_DISABLE_VIEWER", "").strip().lower() in {
        "1",
        "true",
        "yes",
    }


def _viewer_state_path(db_path: Path) -> Path:
    return db_path.parent / "viewer.json"


def _viewer_lock_path(db_path: Path) -> Path:
    return db_path.parent / "viewer.lock"


def _fetch_health(port: int) -> dict[str, Any] | None:
    url = f"http://127.0.0.1:{port}/healthz"
    try:
        with urllib.request.urlopen(url, timeout=0.4) as resp:
            if resp.status != 200:
                return None
            data = json.loads(resp.read().decode("utf-8"))
            return data if isinstance(data, dict) else None
    except (OSError, ValueError, urllib.error.URLError):
        return None


def _probe_health(port: int, expected_db: str) -> bool:
    data = _fetch_health(port)
    return (
        data is not None
        and bool(data.get("ok"))
        and str(data.get("db_path")) == expected_db
        and str(data.get("version")) == __version__
    )


def _pick_free_port(preferred: int = DEFAULT_VIEWER_PORT) -> int:
    for candidate in (preferred, 0):
        with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as sock:
            sock.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
            try:
                sock.bind(("127.0.0.1", candidate))
                return int(sock.getsockname()[1])
            except OSError:
                continue
    raise RuntimeError("Could not bind a local loopback port for the deliberation viewer")


def ensure_viewer_running(db_path: Path | str | None = None) -> str | None:
    """Lazily ensure a single local read-only viewer serves `db_path`; return base URL or None."""
    if _viewer_disabled():
        return None
    resolved_db = (
        Path(db_path).expanduser() if db_path is not None else default_db_path()
    ).resolve()
    resolved_db.parent.mkdir(parents=True, exist_ok=True)
    state_file = _viewer_state_path(resolved_db)
    lock_file = _viewer_lock_path(resolved_db)

    try:
        with lock_file.open("a+") as lf:
            fcntl.flock(lf.fileno(), fcntl.LOCK_EX)
            try:
                if state_file.exists():
                    try:
                        saved = json.loads(state_file.read_text(encoding="utf-8"))
                        port = int(saved.get("port", 0))
                        saved_pid = int(saved.get("pid", 0))
                        if port > 0:
                            health = _fetch_health(port)
                            if (
                                health is not None
                                and bool(health.get("ok"))
                                and str(health.get("db_path")) == str(resolved_db)
                            ):
                                if str(health.get("version")) == __version__:
                                    return f"http://127.0.0.1:{port}"
                                # Cleanly restart an older-version viewer bound to the same DB.
                                if saved_pid > 0 and int(health.get("pid", -1)) == saved_pid:
                                    try:
                                        os.kill(saved_pid, signal.SIGTERM)
                                    except OSError:
                                        pass
                                    stop_deadline = time.monotonic() + 1.5
                                    while time.monotonic() < stop_deadline:
                                        try:
                                            os.kill(saved_pid, 0)
                                        except (ProcessLookupError, PermissionError):
                                            break
                                        time.sleep(0.05)
                    except (OSError, ValueError):
                        pass

                port = _pick_free_port()
                launch = subprocess.run(
                    [
                        sys.executable,
                        "-c",
                        _DETACH_LAUNCHER,
                        sys.executable,
                        "-m",
                        "deliberation_mcp.viewer",
                        "--db",
                        str(resolved_db),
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
                viewer_pid = int(raw_pid)

                deadline = time.monotonic() + 3.0
                while time.monotonic() < deadline:
                    if _probe_health(port, str(resolved_db)):
                        state_file.write_text(
                            json.dumps(
                                {
                                    "pid": viewer_pid,
                                    "port": port,
                                    "db_path": str(resolved_db),
                                    "started_at": time.time(),
                                }
                            ),
                            encoding="utf-8",
                        )
                        return f"http://127.0.0.1:{port}"
                    try:
                        os.kill(viewer_pid, 0)
                    except ProcessLookupError:
                        return None
                    except PermissionError:
                        pass
                    time.sleep(0.08)
                return None
            finally:
                fcntl.flock(lf.fileno(), fcntl.LOCK_UN)
    except (OSError, subprocess.SubprocessError):
        return None


def create_viewer_app(
    store: DeliberationStore,
    *,
    idle_seconds: int = DEFAULT_IDLE_SECONDS,
    poll_interval: float = 0.75,
) -> Starlette:
    """Create the read-only Starlette app serving the Blackboard Web UI and SSE streams."""
    state: dict[str, Any] = {
        "last_activity": time.monotonic(),
        "active_streams": 0,
        "server": None,
    }

    def _touch() -> None:
        state["last_activity"] = time.monotonic()

    @asynccontextmanager
    async def lifespan(_app: Starlette) -> AsyncIterator[None]:
        watchdog: asyncio.Task[None] | None = None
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

    async def healthz(_request: Request) -> JSONResponse:
        return JSONResponse(
            {
                "ok": True,
                "pid": os.getpid(),
                "version": __version__,
                "db_path": str(store.db_path.resolve()),
            }
        )

    async def index(_request: Request) -> HTMLResponse:
        _touch()
        return HTMLResponse(UI_HTML)

    async def api_rooms(request: Request) -> JSONResponse:
        _touch()
        raw_limit = request.query_params.get("limit", "50")
        limit = int(raw_limit) if raw_limit.isdigit() else 50
        return JSONResponse(store.list_rooms(limit=limit))

    def _parse_god_mode(request: Request) -> bool:
        raw = request.query_params.get("god_mode")
        if raw is None:
            return True
        return raw.strip().lower() in {"1", "true", "yes"}

    async def api_room_detail(request: Request) -> JSONResponse:
        _touch()
        room_id = request.path_params["room_id"]
        god_mode = _parse_god_mode(request)
        try:
            snapshot = store.get_viewer_snapshot(room_id=room_id, god_mode=god_mode)
        except DeliberationError as err:
            return JSONResponse({"error": err.code, "message": err.message}, status_code=404)
        return JSONResponse(snapshot)

    async def api_room_stream(request: Request) -> StreamingResponse:
        _touch()
        room_id = request.path_params["room_id"]
        god_mode = _parse_god_mode(request)

        async def _events() -> AsyncIterator[bytes]:
            state["active_streams"] += 1
            last_marker: tuple[int, str, int] | None = None
            last_ping = time.monotonic()
            try:
                while True:
                    srv = state.get("server")
                    if srv is not None and getattr(srv, "should_exit", False):
                        break
                    if await request.is_disconnected():
                        break
                    marker = store.get_room_seq(room_id)
                    if marker is None:
                        yield b'event: error\ndata: {"error":"ROOM_NOT_FOUND"}\n\n'
                        break
                    if marker != last_marker:
                        snapshot = store.get_viewer_snapshot(room_id=room_id, god_mode=god_mode)
                        payload = json.dumps(snapshot, ensure_ascii=False)
                        yield f"event: snapshot\ndata: {payload}\n\n".encode()
                        last_marker = marker
                        _touch()
                        last_ping = time.monotonic()
                    elif time.monotonic() - last_ping >= 15.0:
                        yield b": keepalive\n\n"
                        last_ping = time.monotonic()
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
        limit_rooms = int(raw_limit) if raw_limit.isdigit() else 200
        return JSONResponse(store.get_model_stats(limit_rooms=limit_rooms))

    app = Starlette(
        routes=[
            Route("/healthz", healthz),
            Route("/", index),
            Route("/rooms/{room_id:str}", index),
            Route("/api/rooms", api_rooms),
            Route("/api/rooms/{room_id:str}", api_room_detail),
            Route("/api/rooms/{room_id:str}/stream", api_room_stream),
            Route("/api/stats", api_stats),
        ],
        lifespan=lifespan,
    )
    app.state.viewer_runtime = state
    return app


def main() -> None:
    parser = argparse.ArgumentParser(description="Deliberation Room local read-only Web UI viewer.")
    parser.add_argument("--db", default="", help="Path to SQLite rooms.db")
    parser.add_argument("--port", type=int, default=DEFAULT_VIEWER_PORT)
    parser.add_argument(
        "--idle-seconds",
        type=int,
        default=int(os.environ.get("DELIBERATION_VIEWER_IDLE_SECONDS", str(DEFAULT_IDLE_SECONDS))),
    )
    args = parser.parse_args()

    store = DeliberationStore(args.db or None)
    app = create_viewer_app(store, idle_seconds=args.idle_seconds)
    config = uvicorn.Config(
        app,
        host="127.0.0.1",
        port=args.port,
        log_level="warning",
        access_log=False,
        timeout_graceful_shutdown=2,
    )
    server = uvicorn.Server(config)
    app.state.viewer_runtime["server"] = server
    try:
        server.run()
    finally:
        state_file = _viewer_state_path(store.db_path.resolve())
        try:
            if state_file.exists():
                saved = json.loads(state_file.read_text(encoding="utf-8"))
                if int(saved.get("pid", -1)) == os.getpid():
                    state_file.unlink(missing_ok=True)
        except OSError:
            pass


if __name__ == "__main__":
    main()
