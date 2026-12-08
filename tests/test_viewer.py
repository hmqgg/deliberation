"""Tests for the local read-only Live Progress Web UI viewer and SSE streaming."""

from __future__ import annotations

import json
import os
import signal
import urllib.request
from pathlib import Path

import pytest
from starlette.testclient import TestClient

from deliberation_mcp.board import DiscussionBoard, ParticipantInput, PostItem
from deliberation_mcp.viewer import create_viewer_app, ensure_viewer_running


def test_viewer_readonly_api_and_live_presence_snapshot(tmp_path: Path) -> None:
    board = DiscussionBoard(tmp_path / "viewer.db")
    rid = board.open_room(
        title="Live Progress Test",
        topic="Verify real-time reviewer status.",
        participants=[
            ParticipantInput(id="carbon", model="gemini-4-carbon", effort="high"),
            ParticipantInput(id="astra", model="gpt-6.2-astra", effort="max"),
        ],
    )["room_id"]

    app = create_viewer_app(board, idle_seconds=0, poll_interval=0.05, settled_grace_seconds=0.1)
    with TestClient(app) as client:
        health = client.get("/healthz").json()
        assert health["ok"] is True
        assert health["mcp_path"] == "/mcp"
        home_html = client.get("/").text
        assert "黑板讨论室" in home_html
        assert "radar-svg" in home_html
        assert "战绩排行" in home_html
        assert "黑板讨论室" in client.get("/stats").text
        assert "黑板讨论室" in client.get(f"/rooms/{rid}").text
        assert client.get("/api/rooms/missing").status_code == 404
        # Strictly read-only: no sign-off write endpoint
        assert client.post(f"/api/rooms/{rid}/signoff", json={}).status_code == 404

        stats_before = client.get("/api/stats").json()
        assert stats_before["rooms_scanned"] == 0

        rooms = client.get("/api/rooms").json()
        assert len(rooms) == 1 and rooms[0]["room_id"] == rid

        # Reviewer enters room -> presence_seq advances and viewer shows "researching"
        board.read_room(room_id=rid, participant_id="carbon")
        snap = client.get(f"/api/rooms/{rid}").json()
        assert snap["presence_seq"] >= 1
        by_id = {p["participant_id"]: p for p in snap["participants"]}
        assert by_id["carbon"]["state"] == "researching"
        assert by_id["astra"]["state"] == "waiting"

        # Both commit -> open, then close -> SSE settles cleanly
        board.post(room_id=rid, participant_id="carbon", items=[PostItem(body="Keep it tiny.")])
        board.post(room_id=rid, participant_id="astra", items=[])
        board.close_room(room_id=rid, decision="Keep it tiny.")

        stats_after = client.get("/api/stats").json()
        assert stats_after["rooms_scanned"] == 1
        assert {m["model"] for m in stats_after["models"]} == {"gemini-4-carbon", "gpt-6.2-astra"}

        events: list[str] = []
        with client.stream("GET", f"/api/rooms/{rid}/stream") as resp:
            assert resp.status_code == 200
            for line in resp.iter_lines():
                if line.startswith("event: "):
                    events.append(line.removeprefix("event: "))
        assert "snapshot" in events
        assert "settled" in events


def test_ensure_viewer_running_spawns_and_reuses_single_instance(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    db_path = tmp_path / "spawn.db"
    DiscussionBoard(db_path)
    monkeypatch.delenv("DELIBERATION_DISABLE_VIEWER", raising=False)

    url1 = ensure_viewer_running(db_path)
    assert url1 is not None
    try:
        url2 = ensure_viewer_running(db_path)
        assert url2 == url1
        with urllib.request.urlopen(f"{url1}/healthz", timeout=2.0) as resp:
            data = json.loads(resp.read().decode("utf-8"))
            assert data["ok"] is True
            assert data["db_path"] == str(db_path.resolve())
            pid = int(data["pid"])
    finally:
        sf = tmp_path / "viewer.json"
        if sf.exists():
            pid = int(json.loads(sf.read_text())["pid"])
            try:
                os.kill(pid, signal.SIGTERM)
            except OSError:
                pass


@pytest.mark.asyncio
async def test_mcp_requests_refresh_idle_watchdog_and_count_as_active(tmp_path: Path) -> None:
    import asyncio
    import socket
    import time

    import uvicorn
    from mcp.client.session import ClientSession
    from mcp.client.streamable_http import streamable_http_client

    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as s:
        s.bind(("127.0.0.1", 0))
        port = int(s.getsockname()[1])

    board = DiscussionBoard(tmp_path / "idle.db")
    app = create_viewer_app(board, host="127.0.0.1", port=port, idle_seconds=0)
    runtime = app.state.viewer_runtime
    seen_active: list[int] = []
    original_list_rooms = board.list_rooms

    def _spy_list_rooms(**kwargs: object) -> list[dict[str, object]]:
        seen_active.append(int(runtime["active_streams"]))
        return original_list_rooms(**kwargs)  # type: ignore[arg-type]

    board.list_rooms = _spy_list_rooms  # type: ignore[method-assign]
    server = uvicorn.Server(
        uvicorn.Config(app, host="127.0.0.1", port=port, log_level="error", access_log=False)
    )
    task = asyncio.create_task(server.serve())
    while not server.started:
        await asyncio.sleep(0.02)
    try:
        runtime["last_activity"] = 0.0
        async with streamable_http_client(f"http://127.0.0.1:{port}/mcp") as (read_s, write_s):
            async with ClientSession(read_s, write_s) as session:
                await session.initialize()
                assert runtime["last_activity"] > time.monotonic() - 5
                await session.call_tool("room_list", {})
        assert seen_active and seen_active[0] >= 1
        assert runtime["active_streams"] == 0
    finally:
        server.should_exit = True
        await task
