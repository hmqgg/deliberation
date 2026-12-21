"""Tests for the local read-only Live Progress Web UI viewer and SSE streaming."""

from __future__ import annotations

import json
import os
import re
import shutil
import signal
import subprocess
import sys
import urllib.request
from collections.abc import Callable
from contextlib import suppress
from importlib.resources import files
from pathlib import Path
from unittest.mock import Mock
from urllib.parse import urljoin

import pytest
from starlette.testclient import TestClient

from deliberation_mcp import __version__, server, viewer
from deliberation_mcp.board import DiscussionBoard, ParticipantInput, PostItem
from deliberation_mcp.stats import _BLIND_OVERLAP_TAGS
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
        assert health["managed"] is False
        assert health["mcp_path"] == "/mcp"
        for page in ("/", "/stats", f"/rooms/{rid}"):
            html = client.get(page).text
            assert "黑板讨论室" in html
            assert "<select" not in html and 'id="roomMenu"' in html
            asset_urls = re.findall(r'(?:href|src)="([^"]+)"', html)
            assert len(asset_urls) == 2
            css, js = (client.get(urljoin(page, asset)) for asset in asset_urls)
            assert all(url.endswith(f"?v={__version__}") for url in asset_urls)
            assert css.status_code == js.status_code == 200
            assert "text/css" in css.headers["content-type"] and ".radar-sweep" in css.text
            assert "javascript" in js.headers["content-type"] and "new EventSource" in js.text
            assert json.dumps(sorted(_BLIND_OVERLAP_TAGS)) in html
        assert client.get("/static/missing").status_code == 404
        assert client.post("/static/app.js").status_code == 405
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
        assert by_id["carbon"]["last_action"] == "reading_topic"
        assert "state_label" not in by_id["carbon"]

        # Both commit -> open, then close -> SSE settles cleanly
        board.post(room_id=rid, participant_id="carbon", items=[PostItem(body="Keep it tiny.")])
        board.post(room_id=rid, participant_id="astra", items=[])
        board.reply(room_id=rid, participant_id="astra", replies=[
            {"target_id": "P1", "stance": "refine", "body": "Drop the extra step."},
        ])
        board.close_room(room_id=rid, decision="Keep it tiny.", point_tags={
            "P1": ["adopted", "corrected_by:R1"],
        })

        activity = client.get(f"/api/rooms/{rid}").json()["recent_activity"]
        assert activity and all("verb" not in event for event in activity)

        stats_after = client.get("/api/stats").json()
        assert stats_after["rooms_scanned"] == 1
        assert {m["model"] for m in stats_after["models"]} == {"gemini-4-carbon", "gpt-6.2-astra"}
        models = {m["model"]: m for m in stats_after["models"]}
        assert stats_after["comparable_rooms"] == 0
        assert models["gemini-4-carbon"]["relative_support_pp"] is None
        assert models["gemini-4-carbon"]["adoption_rate"] == 100
        assert models["gpt-6.2-astra"]["effective_correction_rate"] == 100
        assert client.get(f"/api/rooms/{rid}").json()["points"][0]["corrected_by"] == ["R1"]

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
            assert data["managed"] is True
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


@pytest.mark.parametrize("managed", [False, None, True], ids=["manual", "legacy", "managed"])
def test_version_mismatch_retires_only_managed_viewers(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, managed: bool | None
) -> None:
    db = tmp_path / "rooms.db"
    health = {"ok": True, "pid": 42, "db_path": str(db), "version": "older"}
    if managed is not None:
        health["managed"] = managed
    monkeypatch.setattr(viewer, "_fetch_health", lambda port: health)
    terminate = Mock()
    monkeypatch.setattr(viewer, "_terminate_pid", terminate)
    assert viewer._try_reuse_or_retire(1234, resolved_db=db, state_file=tmp_path / "viewer.json") is None
    assert terminate.call_count == int(managed is True)
    if managed:
        assert terminate.call_args.args == (42,)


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
    script = files("deliberation_mcp").joinpath("static/app.js").read_text(encoding="utf-8")
    browser = """
        import assert from 'node:assert/strict';
        const elements = {}, listeners = {}, classList = {add() {}, remove() {}, toggle() {}};
        const document = {
          getElementById: id => elements[id] ??= {classList},
          querySelector: () => null, querySelectorAll: selector => elements[selector] || [],
          addEventListener: (type, fn) => { listeners[type] = fn; },
        };
        elements.blindOverlapTags = {textContent: JSON.stringify(__TAGS__)};
        const location = {pathname: '/'}, history = {replaceState() {}};
        const fetch = () => new Promise(() => {}), setInterval = () => {}, setTimeout = () => {};
    """
    browser = browser.replace("__TAGS__", json.dumps(sorted(_BLIND_OVERLAP_TAGS)))
    result = subprocess.run(
        [node, "--input-type=module"], input="\n".join((browser, script, checks)),
        text=True, capture_output=True, timeout=5,
    )
    assert result.returncode == 0, result.stderr


def test_viewer_blind_overlap_is_uncrowned_and_only_in_model_details() -> None:
    _check_viewer_js("""
        for (const t of [' BLIND_OVERLAP ', 'blind-overlap', 'Duplicate', '盲审命中', '盲审重叠', '独立盲审'])
          assert.ok(isBlindHit({tags: [t]}), t);
        for (const t of ['not_blind', 'duplication', '非盲审', ''])
          assert.equal(isBlindHit({tags: [t], independent_blind_hits: 1}), false, t);
        assert.ok(isBlindHit({independent_blind_hits: 2}));

        state.stats = {models: []};
        renderStatsView();
        assert.ok($('root').innerHTML.split('<tbody>')[1].includes('已结案房间'));
        const hit = {blind_points: 3, blind_overlap_assessed_points: 2, blind_overlap_points: 1,
          blind_overlap_rate: 50, blind_hit_rate: 33.3};
        const none = {blind_points: 1, blind_overlap_assessed_points: 0, blind_overlap_rate: null,
          blind_hit_rate: 0};
        const zero = {blind_points: 1, blind_overlap_assessed_points: 1, blind_overlap_rate: 0, blind_overlap_points: 0};
        const a = {model: 'A', relative_support_pp: 0, ...hit, reasoning_efforts: [
          {reasoning_effort: 'high', ...hit}, {reasoning_effort: 'low', ...none},
        ]};
        state.stats.models = [a, {model: 'B', relative_support_pp: 0, ...zero,
          reasoning_efforts: [{reasoning_effort: 'max', ...zero}]}];
        renderStatsView();
        assert.doesNotMatch($('root').innerHTML, /盲审命中率|质疑命中率|独立观点重合率/);
        $('toggleAllExpBtn').onclick();
        const html = $('root').innerHTML;
        assert.equal((html.match(/独立观点重合率/g) || []).length, 2);
        assert.ok(html.includes('已核对 2 / 3 · 其中 1 条重合（<b>50%</b>）'));
        assert.ok(html.includes('已核对 1 / 1 · 其中 0 条重合（<b>0%</b>）'));
        assert.ok(html.includes('— · 1 条盲审观点未核对'));
        assert.ok(!html.includes('33.3%'));
        assert.ok(!html.includes('class="crown"'));
        assert.ok(!('blind' in crownSets(state.stats.models)));
        assert.ok(!('upheld' in crownSets(state.stats.models)));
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
        assert.equal(
          renderMd('### 一、事实表 `llm_usage_records`\n1. **首项**\n   - 子项 A\n   - 子项 B\n\n2. **次项**\n\n### 二、后续\n3. 延续编号'),
          '<h3>一、事实表 <code>llm_usage_records</code></h3>'
          + '<ol><li><b>首项</b><ul><li>子项 A</li><li>子项 B</li></ul></li><li><b>次项</b></li></ol>'
          + '<h3>二、后续</h3><ol start="3"><li>延续编号</li></ol>'
        );
        assert.equal(
          renderMd('- 外层\n  1. 内一\n  2. 内二\n---\n> 引用\n> - 列表'),
          '<ul><li>外层<ol><li>内一</li><li>内二</li></ol></li></ul><hr><blockquote><p>引用</p><ul><li>列表</li></ul></blockquote>'
        );
        assert.equal(
          renderMd('| Field | Type | Count |\n|---|:---:|---:|\n| `x` | `int | None` | 3 |'),
          '<div class="md-table-wrap"><table><thead><tr><th>Field</th><th style="text-align:center">Type</th><th style="text-align:right">Count</th></tr></thead>'
          + '<tbody><tr><td><code>x</code></td><td style="text-align:center"><code>int | None</code></td><td style="text-align:right">3</td></tr></tbody></table></div>'
        );
        assert.equal(
          renderMd('***强斜*** *斜体* ~~删除~~ foo_bar_baz 2 * 3 * 4 [规范](https://example.com/a_b) [坏](javascript:alert(1))'),
          '<p><b><em>强斜</em></b> <em>斜体</em> <del>删除</del> foo_bar_baz 2 * 3 * 4 '
          + '<a href="https://example.com/a_b" target="_blank" rel="noopener noreferrer">规范</a> [坏](javascript:alert(1))</p>'
        );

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
        state.snap.decision = '### 结论\n1. 采纳 P1';
        state.snap.summary = '简短摘要';
        await $('copyBtn').onclick();
        assert.ok(copied.includes('reviewer') && copied.includes('model-A'));
        assert.ok(copied.includes('## 决定\n\n### 结论\n1. 采纳 P1'));
        assert.ok(copied.includes('## 总结\n\n简短摘要'));
    """)


def test_viewer_decision_markdown_and_toggle() -> None:
    _check_viewer_js(r"""
        const base = {room_id: 'r', title: 'Room', phase: 'closed', participants: [{seat: 'Seat-A'}], points: []};

        // Short inline decision renders inline Markdown cleanly without collapse button.
        state.outcomeOpen = false;
        state.snap = {...base, decision: '采用 `llm_usage_records` 与 **双阶段提交** <ok>', summary: ''};
        render();
        let html = $('root').innerHTML;
        assert.ok(html.includes('<span class="outcome-kicker">DECISION</span>'));
        assert.ok(html.includes('采用 <code>llm_usage_records</code> 与 <b>双阶段提交</b> &lt;ok&gt;'));
        assert.ok(!html.includes('id="toggleOutcomeBtn"'));

        // Short block Markdown decision renders structured list without clamping.
        state.snap = {...base, decision: '- 采纳 `A`\n- 放弃 **B**', summary: ''};
        render();
        html = $('root').innerHTML;
        assert.ok(html.includes('<div class="outcome-decision md-body"><ul><li>采纳 <code>A</code></li><li>放弃 <b>B</b></li></ul></div>'));
        assert.ok(!html.includes('outcome-clamped'));
        assert.ok(!html.includes('id="toggleOutcomeBtn"'));

        // Long multi-line Markdown decision renders Markdown even while collapsed, and expands cleanly with summary.
        state.outcomeOpen = false;
        state.snap = {
          ...base,
          decision: '总览 **3/3 收敛**：\n\n### 一、核心方案\n1. **物理请求单行**（`usage.py`）\n   - 防双计\n   - 防漏计\n2. **两阶段事务**',
          summary: '简短结案摘要',
        };
        render();
        html = $('root').innerHTML;
        assert.ok(html.includes('outcome-decision md-body outcome-clamped'));
        assert.ok(html.includes('<h3>一、核心方案</h3><ol><li><b>物理请求单行</b>（<code>usage.py</code>）<ul><li>防双计</li><li>防漏计</li></ul></li><li><b>两阶段事务</b></li></ol>'));
        assert.ok(html.includes('id="toggleOutcomeBtn"'));
        assert.ok(!html.includes('简短结案摘要'));
        assert.ok(!html.includes('id="collapseOutcomeBtn"'));

        $('toggleOutcomeBtn').onclick();
        html = $('root').innerHTML;
        assert.ok(!html.includes('outcome-clamped'));
        assert.ok(html.includes('<div class="outcome-sub-kicker">SUMMARY</div><div class="md-body"><p>简短结案摘要</p></div>'));
        assert.ok(html.includes('id="collapseOutcomeBtn"'));

        $('collapseOutcomeBtn').onclick();
        assert.ok($('root').innerHTML.includes('outcome-clamped'));
    """)


def test_viewer_custom_room_dropdown() -> None:
    _check_viewer_js(r"""
        class EventSource {
          handlers = {};
          addEventListener(type, fn) { this.handlers[type] = fn; }
          close() { this.closed = true; }
        }
        const attrs = {}, classes = {};
        const track = id => {
          const el = $(id);
          classes[id] = new Set();
          el.classList = {
            add: c => classes[id].add(c),
            remove: c => classes[id].delete(c),
            toggle: (c, force) => {
              const on = force === undefined ? !classes[id].has(c) : Boolean(force);
              if (on) classes[id].add(c); else classes[id].delete(c);
            },
          };
          el.setAttribute = (k, v) => { attrs[`${id}:${k}`] = v; };
          return el;
        };
        for (const id of ['roomSel', 'roomBtn', 'roomMenu', 'roomFilter', 'roomList', 'roomCount', 'roomBtnTxt']) track(id);
        let btnFocused = false;
        $('roomBtn').focus = () => { btnFocused = true; };
        $('roomSel').contains = target => target === 'inside';

        state.rooms = [
          {room_id: 'rm_alpha', title: 'Token 费用计量方案', phase: 'closed', participants_total: 3, point_count: 20, reply_count: 64, created_at: 100},
          {room_id: 'rm_beta', title: '飞书群聊权限审阅', phase: 'open', participants_total: 3, point_count: 8, reply_count: 15, created_at: 200},
        ];
        connect('rm_alpha');
        assert.ok($('roomBtnTxt').innerHTML.includes('Token 费用计量方案'));
        assert.ok($('roomBtnTxt').innerHTML.includes('结案'));
        assert.ok(classes.roomMenu.has('hidden'));
        assert.equal(attrs['roomBtn:aria-expanded'], 'false');

        // Open menu -> lists all rooms and sets ARIA expanded
        $('roomBtn').onclick({});
        assert.equal(state.roomMenuOpen, true);
        assert.ok(classes.roomSel.has('open'));
        assert.ok(!classes.roomMenu.has('hidden'));
        assert.equal(attrs['roomBtn:aria-expanded'], 'true');
        assert.equal($('roomCount').textContent, '2 ROOMS');
        assert.ok($('roomList').innerHTML.includes('rm_alpha') && $('roomList').innerHTML.includes('rm_beta'));

        // Filter narrows visible rooms and updates count
        $('roomFilter').oninput({target: {value: '飞书'}});
        assert.equal($('roomCount').textContent, '1 / 2 ROOMS');
        assert.ok($('roomList').innerHTML.includes('rm_beta'));
        assert.ok(!$('roomList').innerHTML.includes('rm_alpha'));

        // Enter selects filtered room and closes menu
        listeners.keydown({key: 'Enter', preventDefault() {}});
        assert.equal(state.roomId, 'rm_beta');
        assert.equal(state.roomMenuOpen, false);
        assert.ok(classes.roomMenu.has('hidden'));
        assert.ok($('roomBtnTxt').innerHTML.includes('飞书群聊权限审阅'));

        // Keyboard ArrowDown + Escape closes menu and restores button focus
        $('roomBtn').onclick({});
        listeners.keydown({key: 'ArrowDown', preventDefault() {}});
        assert.equal(state.roomActiveIdx, 0);
        listeners.keydown({key: 'Escape', preventDefault() {}});
        assert.equal(state.roomMenuOpen, false);
        assert.equal(btnFocused, true);

        // Clicking an option switches room; outside click closes menu
        $('roomBtn').onclick({});
        listeners.click({target: 'inside'});
        assert.equal(state.roomMenuOpen, true);
        listeners.click({target: 'outside'});
        assert.equal(state.roomMenuOpen, false);

        $('roomBtn').onclick({});
        $('roomList').onclick({target: {closest: () => ({dataset: {rid: 'rm_alpha'}})}});
        assert.equal(state.roomId, 'rm_alpha');
        assert.equal(state.roomMenuOpen, false);
    """)


def test_presence_refresh_only_writes_the_seat_panel_and_sequence() -> None:
    _check_viewer_js("""
        class EventSource {
          handlers = {};
          addEventListener(type, fn) { this.handlers[type] = fn; }
        }
        connect('r');
        const emit = snap => state.es.handlers.snapshot({data: JSON.stringify(snap)});
        const snap = {room_id: 'r', phase: 'open', seq: 7, presence_seq: 1, points: [],
          participants: [{seat: 'Seat-A', state: 'waiting'}]};
        emit(snap);

        // Reject writes to any other subtree, including the reading area and radar.
        const seatPanel = $('operators');
        const get = document.getElementById;
        document.getElementById = id => {
          const element = get(id);
          if (element === seatPanel) return element;
          return new Proxy(element, {set(target, prop, value) {
            assert.notEqual(prop, 'innerHTML', id);
            target[prop] = value;
            return true;
          }});
        };
        const next = {...snap, presence_seq: 2, participants: [{seat: 'Seat-A', state: 'discussing',
          last_action: 'reading_board', first_read_at: 2, last_active_at: 2}]};
        emit(next);
        assert.ok(seatPanel.innerHTML.includes('1 / 1 ENGAGED'));
        assert.ok(seatPanel.innerHTML.includes('正在阅读讨论板'));
        assert.ok(seatPanel.innerHTML.includes('ENGAGING · 讨论中'));
        assert.equal($('presenceSeq').textContent, 2);
        assert.equal(typeof seatPanel.onclick, 'function');

        emit({...next, presence_seq: 3, participants: [{...next.participants[0], last_action: '已交盲审（旧库 <1>）'}]});
        assert.ok(seatPanel.innerHTML.includes('已交盲审（旧库 &lt;1&gt;）'));
        assert.equal(actionLabel('replied:P12'), '回复了 P12');
        document.getElementById = get;
        emit({...next, seq: 8, title: 'New content'});
        assert.ok($('root').innerHTML.includes('New content'));
    """)


def test_convergence_requires_all_active_votes_and_no_questions() -> None:
    _check_viewer_js("""
        state.snap = {room_id: 'r', phase: 'open', participants: [
          {seat: 'A'}, {seat: 'B'}, {seat: 'C'}, {seat: 'D', excluded: true},
        ], points: [{id: 'P1', status: 'agreed',
          stances: {agree: ['A', 'B'], challenge: [], question: ['C'], pending: []}}]};
        const st = state.snap.points[0].stances;
        const html = () => { render(); return $('root').innerHTML; };
        let board = html();
        assert.ok(board.includes('赞同 2 / 3 · 质疑 0 · 提问立场 1'));
        assert.ok(board.includes('赞同 2 / 3 票 · 提问立场 1'));
        assert.ok(board.includes('CONVERGENCE</span><b>0%</b>'));
        st.question = []; st.pending = ['C'];
        assert.ok(html().includes('CONVERGENCE</span><b>0%</b>'));
        st.pending = []; st.agree.push('C');
        assert.ok(html().includes('CONVERGENCE</span><b>100%</b>'));
    """)


def test_viewer_distinguishes_review_candidates_from_decisions_and_unresolved_issues() -> None:
    _check_viewer_js("""
        const missing = {dataset: {f: 'missing'}}, issues = {dataset: {f: 'issues'}};
        elements['.fbtn'] = [missing, issues];
        const html = () => $('root').innerHTML;
        const p1 = {id: 'P1', status: 'agreed', replies: [
          {id: 'R1', stance: 'question', body: 'Offline?'},
          {id: 'R2', stance: 'comment', body: 'Trace is available.'},
          {id: 'R3', stance: 'refine', body: 'The cache works offline.'},
          {id: 'R4', stance: 'comment', body: 'Unknown on mobile.'},
        ]};
        state.snap = {room_id: 'r', phase: 'open', points: [
          p1, {id: 'P2', status: 'open'}, {id: 'P3', status: 'merged', replies: [p1.replies[0]]}
        ], coverage: {missing: ['P2'], candidates: {P1: ['R2']}, objections: {R1: 'P1'}}};
        render();
        assert.ok(html().includes('缺同伴核验 (1)') && html().includes('异议待核对 (1)'));
        assert.ok(html().includes('核验候选 R2') && !html().includes('核验依据'));
        missing.onclick();
        assert.equal(state.selId, 'P2');
        assert.ok(html().includes('缺少同伴核验'));
        state.snap.coverage.missing = [];
        state.snap.coverage.candidates.P2 = ['R2'];
        render();
        assert.equal(state.filter, 'all');
        issues.onclick();
        assert.equal(state.selId, 'P1');
        state.snap.phase = 'closed';
        state.snap.review = {seq: 8, evidence: {P1: 'R2', P2: 'R2', R1: 'R3'},
                             unresolved: {R4: 'Missing <trace> & device'}};
        render();
        assert.ok(html().includes('有保留异议 (1)') && !html().includes('异议待核对'));
        assert.ok(html().includes('核验依据 R2') && html().includes('回应 R3'));
        assert.ok(html().includes('保留异议 · Missing &lt;trace&gt; &amp; device'));
        let copied;
        const navigator = {clipboard: {writeText: text => { copied = text; }}};
        await $('copyBtn').onclick();
        assert.ok(copied.includes('R1 → R3') && copied.includes('R4 保留异议'));
        state.snap.review.unresolved = {};
        render();
        assert.ok(!html().includes('有保留异议'));
        assert.equal(state.filter, 'all');
        // R2 also checked P2. The link must leave the current filter and focus R2 on P1.
        state.filter = 'open';
        let focused, scrolled;
        const link = {dataset: {reply: 'R2'}};
        elements['.review-link'] = [link];
        elements['reply-R2'] = {focus() { focused = true; }, scrollIntoView() { scrolled = true; }};
        render();
        assert.equal(state.selId, 'P2');
        assert.ok(html().includes('data-reply="R2"'));
        link.onclick();
        assert.ok(focused && scrolled);
        assert.equal(state.selId, 'P1');
        assert.equal(state.filter, 'all');
        assert.ok(html().includes('id="reply-R2"'));
    """)


def test_viewer_marks_only_the_credited_reply_on_a_merged_thread() -> None:
    _check_viewer_js("""
        state.snap = {room_id: 'r', phase: 'closed', participants: [{seat: 'A'}, {seat: 'B'}],
          points: [
            {id: 'P1', status: 'contested', replies: [
              {id: 'R1', stance: 'challenge', body: 'General objection'},
              {id: 'R2', stance: 'refine', body: 'Correction', from_point_id: 'P2'}
            ]},
            {id: 'P2', status: 'merged', merged_into: 'P1', corrected_by: ['R2']},
          ]};
        render();
        const html = $('root').innerHTML;
        assert.equal((html.match(/有效纠错/g) || []).length, 1);
        assert.ok(html.includes('>R1</span>') && html.includes('>R2</span>'));
        assert.ok(html.indexOf('有效纠错') > html.indexOf('>R2</span>'));
    """)


def test_stats_show_factual_error_and_withdrawal_rates() -> None:
    _check_viewer_js("""
        state.stats = {
          overall_factual_error_rate_pct: 10.0,
          overall_author_withdrawal_rate_pct: 20.0,
          models: [
            {
              model: 'Model A', total_points: 10,
              factual_error_tagged_points: 1, factual_error_rate: 10.0,
              author_withdrawn_points: 2, author_withdrawal_rate: 20.0,
              tags_received: {'blind_overlap': 5, 'factual_error': 1, '<custom>': 2},
            },
            {
              model: 'Model B', total_points: 10,
              factual_error_tagged_points: 0, factual_error_rate: 0.0,
              author_withdrawn_points: 0, author_withdrawal_rate: 0.0,
              tags_received: {},
            },
          ],
        };
        renderStatsView();
        const html = $('root').innerHTML;
        assert.ok(html.includes('>10%</b><span>FACTUAL ERROR'));
        assert.ok(html.includes('>20%</b><span>WITHDRAWN'));
        assert.ok(html.includes('>10%</b><span class="ci-txt">1 / 10 点</span>'));
        assert.ok(html.includes('>20%</b><span class="ci-txt">2 / 10 点</span>'));
        assert.ok(html.includes('结案标签：factual_error×1, &lt;custom&gt;×2'));
        assert.ok(!html.includes('blind_overlap×5'));
        assert.deepEqual([...crownSets(state.stats.models).factualError], ['Model B']);
        assert.doesNotMatch(html, /FALSIFIED|被证伪率|OVERREACT|过度反应率|结案标签 · 次数/i);
    """)


def test_stats_show_signed_same_room_differences_and_only_assessed_outcomes() -> None:
    _check_viewer_js("""
        const base = {
          rooms_participated: 2, comparable_rooms: 2, comparable_reviewed_points: 7,
          relative_support_pp: 25, matched_support_rate: 75, matched_peer_support_rate: 50,
          relative_contested_pp: -15, matched_contested_rate: 10, matched_peer_contested_rate: 25,
          contested_rate: 12, contested_rate_ci: [4, 21],
          adoption_rate: 100, adopted_points: 1, adoption_assessed_points: 1,
          effective_correction_rate: 0, effective_corrections: 0, correction_assessed_points: 6,
        };
        const negative = {...base, relative_support_pp: -25, matched_support_rate: 50,
          relative_contested_pp: -5, matched_contested_rate: 20,
          matched_peer_support_rate: 75, adoption_rate: 50, adoption_assessed_points: 6,
          adopted_points: 3, effective_correction_rate: 50, effective_corrections: 3};
        const models = [
          {model: 'A', ...base, reasoning_efforts: [
            {reasoning_effort: 'high', ...negative}, {reasoning_effort: 'max', ...base}]},
          {model: 'B', ...negative},
          {model: 'No peer', relative_support_pp: null, rooms_participated: 1, comparable_rooms: 0},
        ];
        state.stats = {rooms_scanned: 3, comparable_rooms: 2, models};
        state.statsExpanded.add('A');
        renderStatsView();
        const html = $('root').innerHTML, tbody = html.split('<tbody>')[1].split('</tbody>')[0];
        assert.doesNotMatch(html, /同行支持率|同行赞同率|PEER SUPPORT/);
        assert.ok(!html.includes('<th>争议率</th>'));
        for (const h of ['相对支持率', '相对争议率', '最终采纳率', '有效纠错率'])
          assert.ok(html.includes('<th>' + h + '</th>'));
        assert.ok(html.includes('本模型 75%') && html.includes('同场其他模型 50%'));
        assert.ok(tbody.includes('+25.0 pp') && tbody.includes('-25.0 pp'));
        assert.ok(tbody.includes('-15.0 pp') && tbody.includes('-5.0 pp'));
        assert.ok(tbody.includes('本模型 10% · 同场其他模型 25%'));
        assert.ok(tbody.includes('按全部已复核观点汇总 12%（95% CI 4%–21%）'));
        assert.ok(tbody.includes('1 / 1 小样本') && tbody.includes('0 / 6 标注'));
        assert.ok(tbody.includes('暂无可比场次') && tbody.includes('未标注'));
        assert.equal((html.match(/class="ace-name"/g) || []).length, 2);
        for (const row of tbody.split('<tr').slice(1)) {
          if (row.includes('class="overlap-row"')) assert.ok(row.includes('colspan="11"'));
          else assert.equal((row.match(/<td/g) || []).length, 12);
        }
        assert.deepEqual([...crownSets(models).support], ['A']);
        assert.deepEqual([...crownSets(models).contested], ['A']);
        assert.deepEqual([...crownSets(models).adoption], []);
        assert.deepEqual([...crownSets(models).correction], ['B']);
        const reviewer = {...models[2], correction_assessed_points: 10, effective_correction_rate: 80};
        assert.deepEqual([...crownSets([...models, reviewer]).correction], ['No peer']);
        assert.equal(formatPP(0), '0.0 pp');
        assert.equal(formatPP(null), '—');
        state.stats = {models: [models[2]]};
        renderStatsView();
        assert.ok(!$('root').innerHTML.includes('class="podium"'));
    """)


def test_stats_show_normalized_duration_and_crown() -> None:
    _check_viewer_js("""
        state.stats = {
          rooms_scanned: 3,
          timed_rooms: 3,
          models: [
            {
              model: 'FastModel', rooms_participated: 3, relative_support_pp: 0,
              duration_samples: 3, relative_duration: 0.62, avg_duration_seconds: 151.0,
              reasoning_efforts: [
                {reasoning_effort: 'high', rooms_participated: 2, duration_samples: 2, relative_duration: 0.55, avg_duration_seconds: 120.0},
                {reasoning_effort: 'max', rooms_participated: 1, duration_samples: 1, relative_duration: 0.78, avg_duration_seconds: 213.0},
              ],
            },
            {
              model: 'SlowModel', rooms_participated: 3,
              duration_samples: 3, relative_duration: 1.61, avg_duration_seconds: 405.0,
              reasoning_efforts: [
                {reasoning_effort: 'high', rooms_participated: 3, duration_samples: 3, relative_duration: 1.61, avg_duration_seconds: 405.0},
              ],
            },
            {
              model: 'UntimedModel', rooms_participated: 1,
              duration_samples: 0, relative_duration: null, avg_duration_seconds: null,
              reasoning_efforts: [],
            },
          ],
        };
        state.statsExpanded.add('FastModel');
        renderStatsView();
        const html = $('root').innerHTML;
        assert.ok(html.includes('<th>相对耗时</th>'));
        assert.ok(html.includes('耗时 0.62×'));
        assert.ok(html.includes('class="crown"><b>0.62×</b></span><span class="ci-txt">3 场</span>'));
        assert.ok(html.includes('<b>1.61×</b><span class="ci-txt">3 场</span>'));
        assert.ok(html.includes('<b>—</b><span class="ci-txt">0 场</span>'));
        assert.ok(html.includes('原始均耗 2m 31s'));
        assert.ok(html.includes('>0.55×<span class="ci-txt">2 场</span>'));
        assert.ok(html.includes('>0.78×<span class="ci-txt">1 场</span>'));
        assert.deepEqual([...crownSets(state.stats.models).duration], ['FastModel']);
        assert.deepEqual([...crownSets([
          {model: 'A', duration_samples: 2, relative_duration: 1.0},
          {model: 'B', duration_samples: 2, relative_duration: 1.0},
        ]).duration], []);
    """)
