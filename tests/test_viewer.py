"""Tests for the local read-only Live Progress Web UI viewer and SSE streaming."""

from __future__ import annotations

import json
import os
import shutil
import signal
import subprocess
import sys
import urllib.request
from collections.abc import Callable
from contextlib import suppress
from pathlib import Path
from unittest.mock import Mock

import pytest
from starlette.testclient import TestClient

from deliberation_mcp import server, viewer
from deliberation_mcp.board import DiscussionBoard, ParticipantInput, PostItem
from deliberation_mcp.ui_page import UI_HTML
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


@pytest.mark.parametrize(
    ("entrypoint", "args", "raw_port"),
    [(viewer.main, [], ""), (server.main, ["--http"], " \t ")],
    ids=["deliberation-ui", "deliberation-mcp"],
)
@pytest.mark.parametrize(
    ("raw_host", "expected_host"),
    [(None, "127.0.0.1"), ("", "127.0.0.1"), (" \t ", "127.0.0.1"), ("0.0.0.0", "0.0.0.0")],
    ids=["unset", "empty", "whitespace", "explicit"],
)
def test_cli_host_and_default_viewer_port(
    monkeypatch: pytest.MonkeyPatch,
    entrypoint: Callable[[], None],
    args: list[str],
    raw_port: str,
    raw_host: str | None,
    expected_host: str,
) -> None:
    run = Mock()
    monkeypatch.setattr(viewer, "run_http_server", run)
    monkeypatch.setattr(sys, "argv", ["deliberation", *args])
    if raw_host is None:
        monkeypatch.delenv("DELIBERATION_HOST", raising=False)
    else:
        monkeypatch.setenv("DELIBERATION_HOST", raw_host)
    monkeypatch.setenv("DELIBERATION_PORT", raw_port)
    entrypoint()
    assert run.call_args.kwargs["host"] == expected_host
    assert run.call_args.kwargs["port"] == viewer.DEFAULT_VIEWER_PORT


def test_ensure_reuses_viewer_and_failed_bind_preserves_discovery(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    db_path = tmp_path / "spawn.db"
    DiscussionBoard(db_path)
    monkeypatch.delenv("DELIBERATION_DISABLE_VIEWER", raising=False)
    monkeypatch.setenv("DELIBERATION_HOST", " \t ")
    monkeypatch.setenv("DELIBERATION_PORT", " ")

    url1 = ensure_viewer_running(db_path)
    assert url1 is not None
    sf = tmp_path / "viewer.json"
    saved = sf.read_bytes()
    pid = json.loads(saved)["pid"]
    try:
        url2 = ensure_viewer_running(db_path)
        assert url2 == url1
        with urllib.request.urlopen(f"{url1}/healthz", timeout=2.0) as resp:
            data = json.loads(resp.read().decode("utf-8"))
            assert data["ok"] is True
            assert data["db_path"] == str(db_path.resolve())
            assert data["pid"] == pid
            assert data["host"] == "127.0.0.1"
        with pytest.raises((OSError, SystemExit)):
            viewer.run_http_server(db_path=db_path, port=data["port"], idle_seconds=1)
        assert sf.read_bytes() == saved
    finally:
        with suppress(ProcessLookupError):
            os.kill(pid, signal.SIGTERM)


def test_shutdown_leaves_replacement_discovery(tmp_path: Path) -> None:
    discovery = tmp_path / "viewer.json"
    replacement = b'{"pid":42,"port":43822}'
    with viewer._publish_viewer(tmp_path / "rooms.db", 43821):
        discovery.write_bytes(replacement)
    assert discovery.read_bytes() == replacement


@pytest.mark.asyncio
async def test_health_probes_reuse_and_mcp_activity(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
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
        monkeypatch.delenv("DELIBERATION_DISABLE_VIEWER", raising=False)
        monkeypatch.setenv("DELIBERATION_PORT", str(port))
        runtime["last_activity"] = 0.0
        assert await asyncio.to_thread(viewer._fetch_health, port)
        mismatch = await asyncio.to_thread(
            viewer._try_reuse_or_retire, port,
            resolved_db=tmp_path / "other.db", state_file=tmp_path / "viewer.json",
        )
        assert mismatch is None
        assert runtime["last_activity"] == 0.0
        url = await asyncio.to_thread(ensure_viewer_running, board.db_path)
        assert url == f"http://127.0.0.1:{port}"
        assert runtime["last_activity"] > 0.0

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


def _check_viewer_js(checks: str) -> None:
    """Run the shipped page script with local stand-ins for the DOM and network."""
    node = shutil.which("node")
    if node is None:
        pytest.skip("Node.js is needed to exercise the viewer JavaScript")
    script = UI_HTML.split("<script>", 1)[1].split("</script>", 1)[0]
    browser = """
        import assert from 'node:assert/strict';
        const elements = {}, listeners = {}, classList = {add() {}, remove() {}, toggle() {}};
        const document = {
          getElementById: id => elements[id] ??= {classList},
          querySelector: () => null, querySelectorAll: selector => elements[selector] || [],
          addEventListener: (type, fn) => { listeners[type] = fn; },
        };
        const location = {pathname: '/'}, history = {replaceState() {}};
        const fetch = () => new Promise(() => {}), setInterval = () => {}, setTimeout = () => {};
    """
    result = subprocess.run(
        [node, "--input-type=module"], input="\n".join((browser, script, checks)),
        text=True, capture_output=True, timeout=5,
    )
    assert result.returncode == 0, result.stderr


def test_viewer_blind_metrics_and_crowns() -> None:
    _check_viewer_js("""
        for (const t of [' BLIND_OVERLAP ', 'blind-overlap', 'Duplicate', '盲审命中', '盲审重叠', '独立盲审'])
          assert.ok(isBlindHit({tags: [t]}), t);
        for (const t of ['not_blind', 'duplication', '非盲审', ''])
          assert.equal(isBlindHit({tags: [t], independent_blind_hits: 1}), false, t);
        assert.ok(isBlindHit({independent_blind_hits: 2}));

        state.stats = {models: []};
        renderStatsView();
        assert.ok($('root').innerHTML.split('<tbody>')[1].includes('已结案房间'));
        const hit = {blind_points: 1, blind_hits: 2, blind_matched_points: 1, blind_hit_rate: 100};
        const none = {blind_points: 0, blind_hits: 0, blind_matched_points: 0, blind_hit_rate: null};
        const a = {model: 'A', ...hit, reasoning_efforts: [
          {reasoning_effort: 'high', ...hit}, {reasoning_effort: 'low', ...none},
        ]};
        state.stats.models = [a, {model: 'B', ...none}];
        state.statsExpanded.add('A');
        renderStatsView();
        const html = $('root').innerHTML;
        assert.ok(html.includes('>100%</b><span class="ci-txt">1 / 1 盲审</span>'));
        assert.ok(html.includes('>100%<span class="ci-txt">1 / 1</span>'));
        assert.ok(html.includes('>—</b><span>盲审命中率</span>'));
        assert.ok(!html.includes('class="crown"'));
        assert.deepEqual([...crownSets([a]).blind], []);
        assert.deepEqual([...crownSets([a, {...a, model: 'B'}]).blind], []);
        assert.deepEqual([...crownSets([a, {...a, model: 'B', blind_hit_rate: 0}]).blind], ['A']);
    """)


def test_viewer_filtered_navigation_progress_and_room_switch() -> None:
    _check_viewer_js("""
        class EventSource {
          handlers = {};
          addEventListener(type, fn) { this.handlers[type] = fn; }
          close() { this.closed = true; }
        }
        connect('first');
        const first = state.es;
        const snapshot = {room_id: 'first', title: 'First room title', phase: 'closed', participants: [
          {seat: 'A', state: 'closed', last_active_at: 1, blind_done: true, done: true},
          {seat: 'B', state: 'closed', first_read_at: 1, blind_done: true},
          {seat: 'C', state: 'closed'}, {seat: 'D', excluded: true, done: true},
        ], points: ['open', 'contested', 'agreed', 'contested'].map((status, i) => ({id: 'P' + i, status}))};
        first.handlers.snapshot({data: JSON.stringify({...snapshot, phase: 'blind', points: []})});
        assert.ok($('root').innerHTML.includes('BLIND LOCKED IN</span><b>2 / 3</b>'));
        const contested = {dataset: {f: 'contested'}};
        elements['.fbtn'] = [contested];
        first.handlers.snapshot({data: JSON.stringify(snapshot)});
        assert.ok($('root').innerHTML.includes('2 / 3 ENGAGED'));
        assert.ok($('root').innerHTML.includes('REVIEWERS DONE</span><b>1 / 3</b>'));
        contested.onclick();
        assert.equal(state.selId, 'P1');
        for (const [key, id] of [[']', 'P3'], ['ArrowRight', 'P1'], ['[', 'P3'], ['ArrowLeft', 'P1']]) {
          listeners.keydown({key, preventDefault() {}});
          assert.equal(state.selId, id, key);
        }
        connect('second');
        assert.ok(first.closed);
        assert.equal(state.snap, null);
        assert.ok(!$('root').innerHTML.includes(snapshot.title));
        first.handlers.snapshot({data: JSON.stringify(snapshot)});
        assert.equal(state.snap, null);
        state.es.handlers.snapshot({data: JSON.stringify({...snapshot, room_id: 'second', title: 'Next room', points: []})});
        assert.ok($('root').innerHTML.includes('Next room'));
        assert.equal(state.selId, null);
    """)


def test_viewer_markdown_rendering_and_copy() -> None:
    _check_viewer_js(r"""
        assert.equal(renderMd('`src/**/a.py` 和 `tests/**/b.py`'),
          '<p><code>src/**/a.py</code> 和 <code>tests/**/b.py</code></p>');
        assert.equal(renderMd('**前 `a**b` 后** <b>'), '<p><b>前 <code>a**b</code> 后</b> &lt;b&gt;</p>');
        assert.equal(renderMd('```c++\n#include <vector>\n```'), '<pre><code>#include &lt;vector&gt;</code></pre>');

        let copied;
        const navigator = {clipboard: {writeText: text => { copied = text; }}};
        state.snap = {phase: 'open', room_id: 'first', title: 'Review', points: [{
          id: 'P1', status: 'open', title: 'Claim', body: 'First line\r\nSecond line', refs: ['a.py:7', 'b.py'],
          author: {seat: 'Seat-A', participant_id: 'reviewer', model: 'model-A'},
          replies: [{body: 'Reply text'}],
        }]};
        $('revealBtn').onclick();
        await $('copyBtn').onclick();
        for (const text of ['Seat-A', '  First line\n  Second line', 'a.py:7', 'b.py']) assert.ok(copied.includes(text), text);
        for (const text of ['reviewer', 'model-A', 'Reply text']) assert.ok(!copied.includes(text), text);
        state.snap.phase = 'closed';
        await $('copyBtn').onclick();
        assert.ok(copied.includes('reviewer') && copied.includes('model-A'));
    """)
