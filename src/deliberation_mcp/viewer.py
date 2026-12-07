"""Zero-config, single-instance lazy local HTTP + SSE Live Blackboard Web UI viewer.

Shares the exact same SQLite WAL ledger as all stdio MCP processes. Uses only `starlette`
and `uvicorn` already installed as transitive dependencies of `mcp` (zero extra packages).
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
from contextlib import asynccontextmanager, contextmanager
from pathlib import Path
from types import ModuleType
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

_fcntl: ModuleType | None
try:
    import fcntl as _fcntl
except ImportError:  # pragma: no cover - Windows / non-POSIX fallback
    _fcntl = None

DEFAULT_VIEWER_PORT = 43821
DEFAULT_IDLE_SECONDS = 1800  # Exit cleanly after 30m idle with zero SSE clients.
DEFAULT_STARTUP_TIMEOUT_SECONDS = 3.0
DEFAULT_SETTLED_GRACE_SECONDS = 15.0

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


def _terminate_pid(pid: int, *, grace_seconds: float = 0.5) -> None:
    """Best-effort SIGTERM -> wait -> SIGKILL cleanup for a viewer child process."""
    if pid <= 0:
        return
    try:
        os.kill(pid, signal.SIGTERM)
    except OSError:
        return
    deadline = time.monotonic() + max(0.05, grace_seconds)
    while time.monotonic() < deadline:
        try:
            os.kill(pid, 0)
        except (ProcessLookupError, PermissionError):
            return
        time.sleep(0.04)
    kill_sig = getattr(signal, "SIGKILL", signal.SIGTERM)
    try:
        os.kill(pid, kill_sig)
    except OSError:
        pass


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


def _write_viewer_state(state_file: Path, *, pid: int, port: int, db_path: Path) -> None:
    state_file.write_text(
        json.dumps(
            {
                "pid": pid,
                "port": port,
                "db_path": str(db_path),
                "started_at": time.time(),
            }
        ),
        encoding="utf-8",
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


def _try_reuse_or_retire_port(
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

    health_pid = int(health.get("pid", 0) or 0)
    if str(health.get("version")) == __version__:
        if health_pid > 0:
            try:
                _write_viewer_state(state_file, pid=health_pid, port=port, db_path=resolved_db)
            except OSError:
                pass
        return f"http://127.0.0.1:{port}"

    # Cleanly retire an older-version viewer bound to the same DB.
    if health_pid > 0 and (expected_pid is None or health_pid == expected_pid):
        _terminate_pid(health_pid, grace_seconds=1.5)
    return None


def ensure_viewer_running(
    db_path: Path | str | None = None,
    *,
    startup_timeout: float = DEFAULT_STARTUP_TIMEOUT_SECONDS,
) -> str | None:
    """Lazily ensure a single local viewer serves `db_path`; return base URL or None."""
    if _viewer_disabled():
        return None
    resolved_db = (
        Path(db_path).expanduser() if db_path is not None else default_db_path()
    ).resolve()
    resolved_db.parent.mkdir(parents=True, exist_ok=True)
    state_file = _viewer_state_path(resolved_db)
    lock_file = _viewer_lock_path(resolved_db)

    try:
        with _viewer_lock(lock_file):
            probed_ports: set[int] = set()
            if state_file.exists():
                try:
                    saved = json.loads(state_file.read_text(encoding="utf-8"))
                    port = int(saved.get("port", 0))
                    saved_pid = int(saved.get("pid", 0))
                    if port > 0:
                        probed_ports.add(port)
                        reused = _try_reuse_or_retire_port(
                            port,
                            resolved_db=resolved_db,
                            state_file=state_file,
                            expected_pid=saved_pid if saved_pid > 0 else None,
                        )
                        if reused is not None:
                            return reused
                except (OSError, ValueError):
                    pass

            # Probe default port 43821 before spawning on an ephemeral fallback port.
            if DEFAULT_VIEWER_PORT not in probed_ports:
                reused_default = _try_reuse_or_retire_port(
                    DEFAULT_VIEWER_PORT,
                    resolved_db=resolved_db,
                    state_file=state_file,
                )
                if reused_default is not None:
                    return reused_default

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

            deadline = time.monotonic() + max(0.05, float(startup_timeout))
            while time.monotonic() < deadline:
                if _probe_health(port, str(resolved_db)):
                    _write_viewer_state(
                        state_file, pid=viewer_pid, port=port, db_path=resolved_db
                    )
                    return f"http://127.0.0.1:{port}"
                try:
                    os.kill(viewer_pid, 0)
                except ProcessLookupError:
                    return None
                except PermissionError:
                    pass
                time.sleep(0.08)

            # Prevent orphan viewer leak on startup timeout.
            _terminate_pid(viewer_pid, grace_seconds=0.5)
            return None
    except (OSError, subprocess.SubprocessError):
        return None


def create_viewer_app(
    store: DeliberationStore,
    *,
    idle_seconds: int = DEFAULT_IDLE_SECONDS,
    poll_interval: float = 0.75,
    settled_grace_seconds: float = DEFAULT_SETTLED_GRACE_SECONDS,
    settled_poll_interval: float | None = None,
) -> Starlette:
    """Create the Starlette app serving the Blackboard Web UI, SSE streams, and Sign-off API."""
    state: dict[str, Any] = {
        "last_activity": time.monotonic(),
        "active_streams": 0,
        "server": None,
    }
    effective_settled_poll = (
        settled_poll_interval
        if settled_poll_interval is not None
        else max(poll_interval * 3.0, 2.0)
    )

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
        rooms = await asyncio.to_thread(store.list_rooms, limit=limit)
        return JSONResponse(rooms)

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
            snapshot = await asyncio.to_thread(
                store.get_viewer_snapshot, room_id=room_id, god_mode=god_mode
            )
        except DeliberationError as err:
            return JSONResponse({"error": err.code, "message": err.message}, status_code=404)
        return JSONResponse(snapshot)

    async def api_room_signoff_get(request: Request) -> JSONResponse:
        _touch()
        room_id = request.path_params["room_id"]
        try:
            data = await asyncio.to_thread(store.get_human_signoff, room_id)
        except DeliberationError as err:
            status = 404 if err.code == "ROOM_NOT_FOUND" else 400
            return JSONResponse({"error": err.code, "message": err.message}, status_code=status)
        return JSONResponse(data)

    async def api_room_signoff_post(request: Request) -> JSONResponse:
        _touch()
        room_id = request.path_params["room_id"]
        try:
            body = await request.json()
        except ValueError:
            return JSONResponse(
                {"error": "INVALID_JSON", "message": "Request body must be valid JSON."},
                status_code=400,
            )
        if not isinstance(body, dict):
            return JSONResponse(
                {"error": "INVALID_INPUT", "message": "JSON payload must be an object."},
                status_code=400,
            )
        if "decisions" not in body and "summary" not in body:
            return JSONResponse(
                {
                    "error": "INVALID_INPUT",
                    "message": "Provide 'decisions' and/or 'summary' in request body.",
                },
                status_code=400,
            )
        decisions = body.get("decisions")
        summary = body.get("summary")
        if summary is not None and not isinstance(summary, str):
            return JSONResponse(
                {"error": "INVALID_INPUT", "message": "'summary' must be a string."},
                status_code=400,
            )
        try:
            saved = await asyncio.to_thread(
                store.save_human_signoff,
                room_id,
                decisions=decisions,
                summary=summary,
                updated_by="web_ui",
            )
        except DeliberationError as err:
            status = 404 if err.code == "ROOM_NOT_FOUND" else 400
            return JSONResponse({"error": err.code, "message": err.message}, status_code=status)
        return JSONResponse(saved)

    async def api_room_stream(request: Request) -> StreamingResponse:
        _touch()
        room_id = request.path_params["room_id"]
        god_mode = _parse_god_mode(request)

        async def _events() -> AsyncIterator[bytes]:
            state["active_streams"] += 1
            last_marker: tuple[int, str, int] | None = None
            last_ping = time.monotonic()
            last_pending_count = 0
            settled_since: float | None = None
            try:
                while True:
                    srv = state.get("server")
                    if srv is not None and getattr(srv, "should_exit", False):
                        break
                    if await request.is_disconnected():
                        break
                    marker = await asyncio.to_thread(store.get_room_seq, room_id)
                    if marker is None:
                        yield b'event: error\ndata: {"error":"ROOM_NOT_FOUND"}\n\n'
                        break
                    if marker != last_marker:
                        snapshot = await asyncio.to_thread(
                            store.get_viewer_snapshot, room_id=room_id, god_mode=god_mode
                        )
                        payload = json.dumps(snapshot, ensure_ascii=False)
                        yield f"event: snapshot\ndata: {payload}\n\n".encode()
                        last_marker = marker
                        tr_status = snapshot.get("translation_status") or {}
                        last_pending_count = int(tr_status.get("pending_count", 0) or 0)
                        settled_since = None
                        _touch()
                        last_ping = time.monotonic()
                    elif time.monotonic() - last_ping >= 15.0:
                        yield b": keepalive\n\n"
                        last_ping = time.monotonic()

                    # Once finalized and all pending translations are complete, back off polling
                    # and cleanly emit `event: settled` after the grace period so idle tabs do not
                    # spin forever, while still delivering live updates if rooms.seq advances.
                    if marker[1] == "finalized" and last_pending_count == 0:
                        now_mono = time.monotonic()
                        if settled_since is None:
                            settled_since = now_mono
                        if settled_grace_seconds > 0:
                            elapsed = now_mono - settled_since
                            if elapsed >= settled_grace_seconds:
                                settled_payload = json.dumps(
                                    {
                                        "room_id": room_id,
                                        "phase": "finalized",
                                        "seq": marker[0],
                                    },
                                    ensure_ascii=False,
                                )
                                yield f"event: settled\ndata: {settled_payload}\n\n".encode()
                                break
                            sleep_for = min(
                                effective_settled_poll,
                                max(0.05, settled_grace_seconds - elapsed),
                            )
                        else:
                            sleep_for = effective_settled_poll
                        await asyncio.sleep(sleep_for)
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
        limit_rooms = int(raw_limit) if raw_limit.isdigit() else 200
        stats = await asyncio.to_thread(store.get_model_stats, limit_rooms=limit_rooms)
        return JSONResponse(stats)

    app = Starlette(
        routes=[
            Route("/healthz", healthz),
            Route("/", index),
            Route("/rooms/{room_id:str}", index),
            Route("/api/rooms", api_rooms),
            Route("/api/rooms/{room_id:str}", api_room_detail),
            Route("/api/rooms/{room_id:str}/signoff", api_room_signoff_get, methods=["GET"]),
            Route("/api/rooms/{room_id:str}/signoff", api_room_signoff_post, methods=["POST"]),
            Route("/api/rooms/{room_id:str}/stream", api_room_stream),
            Route("/api/stats", api_stats),
        ],
        lifespan=lifespan,
    )
    app.state.viewer_runtime = state
    return app


def main() -> None:
    parser = argparse.ArgumentParser(description="Deliberation Room local Web UI viewer.")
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
