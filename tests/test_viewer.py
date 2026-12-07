"""Tests for the lazy single-instance Live Blackboard Web UI and SSE stream."""

from __future__ import annotations

import json
import os
import re
import shutil
import signal
import subprocess
import tempfile
import time
import urllib.request
from pathlib import Path

from starlette.testclient import TestClient

from deliberation_mcp.models import (
    ClaimInput,
    Grounding,
    ParticipantSpec,
    TranslationItemInput,
)
from deliberation_mcp.store import DeliberationStore
from deliberation_mcp.viewer import (
    _viewer_state_path,
    create_viewer_app,
    ensure_viewer_running,
)


def _setup_room(store: DeliberationStore) -> str:
    created = store.create_room(
        title="Viewer Test Room",
        topic="Verify read-only Web UI, god-mode toggle, and SSE live push.",
        participants=[
            ParticipantSpec(id="opus", role="skeptic", stance="skeptic", model="claude-opus-5-5"),
            ParticipantSpec(id="astra", role="red team", stance="red_team", model="gpt-6.2-astra"),
        ],
        threat_model="Internal trusted environment.",
        non_goals=["Public internet abuse"],
    )
    return str(created["room_id"])


def test_viewer_rest_endpoints_and_blind_god_mode_isolation(tmp_path: Path) -> None:
    store = DeliberationStore(tmp_path / "rooms.db")
    room_id = _setup_room(store)
    store.commit_blind_review(
        room_id=room_id,
        participant_id="opus",
        summary="Committed blind finding.",
        claims=[
            ClaimInput(
                kind="RISK",
                severity="P0",
                track="correctness",
                title="Live PG migration bug",
                statement="Reproduced divergence.",
                grounding=[
                    Grounding(
                        type="cmd_output",
                        ref="replay.py",
                        detail="RUNTIME_UNAVAILABLE",
                        tier="live_repro",
                    )
                ],
                mitigation="Forward migration",
            )
        ],
        score=6.5,
    )

    app = create_viewer_app(store, idle_seconds=0)
    with TestClient(app) as client:
        assert client.get("/healthz").json()["ok"] is True
        html = client.get(f"/rooms/{room_id}").text
        assert "Deliberation Room" in html
        assert "_godModeParam == null ? true" in html
        assert "toggleAllStatsBtn" in html
        assert "reasoning_efforts" in html
        if shutil.which("node"):
            match = re.search(r"<script>(.*)</script>", html, re.S)
            assert match is not None
            with tempfile.NamedTemporaryFile("w", suffix=".js", encoding="utf-8") as js_file:
                js_file.write(match.group(1))
                js_file.flush()
                subprocess.run(["node", "--check", js_file.name], check=True)
        assert len(client.get("/api/rooms").json()) == 1

        # Default human Web UI view: god mode ON (live peek & real identities) without affecting agent-side lock!
        snap_default = client.get(f"/api/rooms/{room_id}").json()
        assert snap_default["god_mode"] is True
        assert snap_default["claims_visible"] is True
        assert snap_default["identities_revealed"] is True
        assert len(snap_default["claims"]) == 1
        assert snap_default["claims"][0]["highest_verification_tier"] == "live_repro"
        assert any(s["model"] == "claude-opus-5-5" for s in snap_default["seats"])

        # Direct store default also matches Web UI default god_mode=True
        store_default = store.get_viewer_snapshot(room_id=room_id)
        assert store_default["god_mode"] is True
        assert store_default["claims_visible"] is True

        # Opt-out to anonymized / blind-sealed view via god_mode=0 or god_mode=false
        for off_val in ("0", "false"):
            snap_anon = client.get(f"/api/rooms/{room_id}?god_mode={off_val}").json()
            assert snap_anon["god_mode"] is False
            assert snap_anon["claims_visible"] is False
            assert snap_anon["claims"] == []
            assert all(s["model"] is None for s in snap_anon["seats"])

        # Explicit god_mode=1 continues to work identically
        snap_god = client.get(f"/api/rooms/{room_id}?god_mode=1").json()
        assert snap_god["god_mode"] is True
        assert snap_god["claims_visible"] is True
        assert len(snap_god["claims"]) == 1
        assert any(s["model"] == "claude-opus-5-5" for s in snap_god["seats"])

        # Agent-side MCP board MUST still be hard-LOCKED!
        assert store.get_board(room_id=room_id, participant_id="astra")["locked"] is True

        # C20: Blind-phase rooms MUST be excluded from stats so blind counts never leak!
        stats_blind = client.get("/api/stats").json()
        assert stats_blind["rooms_scanned"] == 0

        # C20: room_translation_pull defaults to include_blind=False (only room metadata while blind)
        pulled_default = store.pull_pending_translations(room_id=room_id)
        assert {p["entity_type"] for p in pulled_default["pending"]} == {"room"}
        pulled_live = store.pull_pending_translations(room_id=room_id, include_blind=True)
        assert {p["entity_type"] for p in pulled_live["pending"]} == {"room", "claim"}

        # Once second participant commits (unlocking room), stats endpoint includes the room!
        store.commit_blind_review(
            room_id=room_id,
            participant_id="astra",
            summary="Second blind review unlocks room.",
            claims=[
                ClaimInput(
                    kind="RISK",
                    severity="P1",
                    track="architecture",
                    title="Follow-up audit note",
                    statement="Unlocked room becomes visible to stats.",
                    grounding=[
                        Grounding(type="code_ref", ref="store.py:1", detail="unlock trigger")
                    ],
                )
            ],
            score=7.0,
        )
        stats = client.get("/api/stats").json()
        assert stats["rooms_scanned"] == 1
        by_model = {m["model"]: m for m in stats["models"]}
        assert "claude-opus-5-5" in by_model
        assert by_model["claude-opus-5-5"]["reasoning_efforts"][0]["reasoning_effort"] == "default"


def test_lazy_single_instance_viewer_and_live_sse_push(tmp_path: Path, monkeypatch) -> None:
    monkeypatch.delenv("DELIBERATION_DISABLE_VIEWER", raising=False)
    db_path = tmp_path / "live.db"
    store = DeliberationStore(db_path)
    room_id = _setup_room(store)

    url1 = ensure_viewer_running(db_path)
    assert url1 is not None and url1.startswith("http://127.0.0.1:")
    url2 = ensure_viewer_running(db_path)
    # Single-instance reuse: second call returns the exact same live server!
    assert url2 == url1

    state_file = _viewer_state_path(db_path.resolve())
    saved = json.loads(state_file.read_text(encoding="utf-8"))
    pid = int(saved["pid"])

    try:
        # Open real SSE stream with default query params -> defaults to god_mode=True!
        stream_url = f"{url1}/api/rooms/{room_id}/stream"
        with urllib.request.urlopen(stream_url, timeout=5) as resp:
            first_data = ""
            for raw in resp:
                line = raw.decode("utf-8").strip()
                if line.startswith("data: "):
                    first_data = line[6:]
                    break
            snap1 = json.loads(first_data)
            assert snap1["phase"] == "blind"
            assert snap1["seq"] == 0
            assert snap1["god_mode"] is True
            assert snap1["identities_revealed"] is True
            assert snap1["claims_visible"] is True

            # Commit blind review from a separate SQLite connection -> SSE should push seq > 0 with live claim!
            store.commit_blind_review(
                room_id=room_id,
                participant_id="opus",
                summary="Pushed via WAL",
                claims=[
                    ClaimInput(
                        kind="RISK",
                        severity="P1",
                        title="SSE live test claim",
                        statement="Ensure SSE viewer sees cross-process SQLite WAL commit.",
                        grounding=[
                            Grounding(type="code_ref", ref="viewer.py:1", detail="sse test")
                        ],
                    )
                ],
            )
            second_data = ""
            for raw in resp:
                line = raw.decode("utf-8").strip()
                if line.startswith("data: "):
                    second_data = line[6:]
                    break
            snap2 = json.loads(second_data)
            assert snap2["seq"] >= 1
            assert snap2["progress"]["blind_committed"] == 1
            assert len(snap2["claims"]) == 1

            # Side-channel translation push must ALSO trigger live SSE push without changing seq!
            seq_before_tr = snap2["seq"]
            pulled = store.pull_pending_translations(room_id=room_id)
            room_item = next(p for p in pulled["pending"] if p["entity_type"] == "room")
            store.save_translations(
                room_id=room_id,
                translator_model="gemini-4-neon",
                items=[
                    TranslationItemInput(
                        entity_type="room",
                        entity_id=room_id,
                        source_hash=room_item["source_hash"],
                        fields={
                            "title": "看板测试房间",
                            "topic": "验证只读 Web UI、上帝视角与实时 SSE 推送。",
                        },
                    )
                ],
            )
            third_data = ""
            for raw in resp:
                line = raw.decode("utf-8").strip()
                if line.startswith("data: "):
                    third_data = line[6:]
                    break
            snap3 = json.loads(third_data)
            assert snap3["seq"] == seq_before_tr
            assert snap3["translation_seq"] >= 1
            assert snap3["room_translation"]["title"] == "看板测试房间"
    finally:
        try:
            os.kill(pid, signal.SIGTERM)
        except OSError:
            pass
        deadline = time.monotonic() + 2.5
        while time.monotonic() < deadline:
            try:
                os.kill(pid, 0)
            except ProcessLookupError:
                break
            except PermissionError:
                break
            time.sleep(0.05)
