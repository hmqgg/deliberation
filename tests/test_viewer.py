"""Tests for the lazy single-instance Live Blackboard Web UI and SSE stream."""

from __future__ import annotations

import json
import os
import re
import shutil
import signal
import subprocess
import sys
import tempfile
import time
import urllib.request
from pathlib import Path
from types import SimpleNamespace

from starlette.testclient import TestClient

from deliberation_mcp import __version__
from deliberation_mcp import viewer as viewer_mod
from deliberation_mcp.models import (
    ClaimInput,
    DecisionOption,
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
        assert "rejection_rate_ci" in html
        assert "challenge_upheld_rate_ci" in html
        assert "sufficient_sample" in html
        assert "isEditingInside" in html
        assert "pendingDrawerRender" in html
        assert "pendingTrayRender" in html
        assert "act-evi-list" in html
        assert "decision_vote_notes" in html
        assert "adrPreviewToggle" in html
        assert 'addEventListener("error"' in html
        assert 'addEventListener("settled"' in html
        assert "es.close()" in html
        assert 'if (STATE.view !== "board") setView("board")' in html
        assert "/signoff" in html
        for expected_filter in ('"unanimous"', '"majority"', '"minority"', '"tradeoff"'):
            assert expected_filter in html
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


def test_human_signoff_api_persistence_pruning_and_seq_bump(tmp_path: Path) -> None:
    """C28: Writable SQLite sign-off API persists decisions, prunes retracted/merged, bumps seq."""
    store = DeliberationStore(tmp_path / "signoff.db")
    room_id = _setup_room(store)

    store.commit_blind_review(
        room_id=room_id,
        participant_id="opus",
        summary="Found active risk, false positive, and decision.",
        claims=[
            ClaimInput(
                kind="RISK",
                severity="P0",
                title="Active P0 race",
                statement="Concrete concurrent race.",
                grounding=[Grounding(type="code_ref", ref="src/a.py:10", detail="race site")],
                mitigation="Add lock.",
            ),
            ClaimInput(
                kind="RISK",
                severity="P1",
                title="False positive to retract",
                statement="Mistakenly thought null was unchecked.",
                grounding=[Grounding(type="code_ref", ref="src/b.py:20", detail="initial read")],
            ),
            ClaimInput(
                kind="DECISION",
                severity="P1",
                title="Storage layout choice",
                statement="Choose table layout.",
                grounding=[Grounding(type="constraint_ref", ref="sqlite", detail="WAL mode")],
                options=[
                    DecisionOption(option="Normalized", pros="Clean", cons="Extra join"),
                    DecisionOption(option="JSON blob", pros="Fast", cons="Hard to query"),
                ],
            ),
        ],
    )
    store.commit_blind_review(
        room_id=room_id,
        participant_id="astra",
        summary="Found duplicate of C1.",
        claims=[
            ClaimInput(
                kind="RISK",
                severity="P0",
                title="Duplicate of active P0 race",
                statement="Same race from caller side.",
                grounding=[Grounding(type="code_ref", ref="src/a.py:42", detail="caller race")],
            ),
        ],
    )

    # Retract C2 and merge C4 into C1
    store.act_on_claim(
        room_id=room_id,
        participant_id="astra",
        claim_id="C2",
        action="CHALLENGE",
        note="Null check already exists at line 18.",
        grounding=[Grounding(type="code_ref", ref="src/b.py:18", detail="if x is None: return")],
    )
    chal_id = store.get_claim_details(room_id=room_id, claim_ids=["C2"])["claims"][0]["actions"][0][
        "id"
    ]
    store.act_on_claim(
        room_id=room_id,
        participant_id="opus",
        claim_id="C2",
        action="CONCEDE",
        note="Confirmed guard at line 18.",
        refuted_by_action_id=chal_id,
    )
    store.act_on_claim(
        room_id=room_id,
        participant_id="astra",
        claim_id="C4",
        action="MERGE_INTO",
        target_claim_id="C1",
        note="Same root cause as C1.",
    )
    store.act_on_claim(
        room_id=room_id,
        participant_id="astra",
        claim_id="C3",
        action="VERIFY",
        note="Confirmed layout trade-off.",
        grounding=[Grounding(type="constraint_ref", ref="sqlite", detail="verified")],
    )
    store.complete_cross_exam(
        room_id=room_id,
        participant_id="opus",
        summary="Done.",
        decision_votes={"C3": {"option": "Normalized", "note": "Easier indexing."}},
    )
    store.complete_cross_exam(
        room_id=room_id,
        participant_id="astra",
        summary="Done.",
        decision_votes={"C3": {"option": "Normalized", "note": "Clean schema upgrades."}},
    )
    store.finalize_room(room_id=room_id, chair_notes="Ready for human sign-off.")

    app = create_viewer_app(store, idle_seconds=0)
    with TestClient(app) as client:
        # 404 on unknown room
        assert client.get("/api/rooms/rm_missing/signoff").status_code == 404
        assert client.post("/api/rooms/rm_missing/signoff", json={"decisions": {}}).status_code == 404

        # 400 on invalid JSON / payload / decision
        assert client.post(
            f"/api/rooms/{room_id}/signoff",
            content="{not-json",
            headers={"Content-Type": "application/json"},
        ).status_code == 400
        assert client.post(f"/api/rooms/{room_id}/signoff", json={}).status_code == 400
        assert (
            client.post(
                f"/api/rooms/{room_id}/signoff",
                json={"decisions": {"C1": {"decision": "bogus"}}},
            ).status_code
            == 400
        )

        seq_before = store.get_room_seq(room_id)
        assert seq_before is not None

        # Save picks including stale retracted (C2) & merged (C4) -> both MUST be auto-pruned!
        resp = client.post(
            f"/api/rooms/{room_id}/signoff",
            json={
                "decisions": {
                    "C1": {"decision": "adopt", "note": "Ship lock fix first"},
                    "C2": {"decision": "adopt", "note": "Should be pruned (retracted)"},
                    "C3": {"decision": "modify", "note": "Use normalized table"},
                    "C4": {"decision": "defer", "note": "Should be pruned (merged)"},
                },
                "summary": "Fix C1 before release, proceed with normalized table.",
            },
        )
        assert resp.status_code == 200
        saved = resp.json()
        assert saved["signed_off"] is True
        assert set(saved["decisions"].keys()) == {"C1", "C3"}
        assert set(saved["pruned_claim_ids"]) == {"C2", "C4"}
        assert saved["counts"] == {"adopt": 1, "modify": 1, "defer": 0, "reject": 0}
        assert saved["summary"] == "Fix C1 before release, proceed with normalized table."
        assert "C2" not in saved["markdown_checklist"]
        assert "C4" not in saved["markdown_checklist"]
        assert "C1" in saved["markdown_checklist"]
        assert "C3" in saved["markdown_checklist"]

        # rooms.seq MUST advance so SSE tabs push the updated sign-off!
        seq_after = store.get_room_seq(room_id)
        assert seq_after is not None and seq_after[0] == seq_before[0] + 1

        # GET /signoff, snapshot hydration, list_rooms, and get_board all reflect persisted state
        got = client.get(f"/api/rooms/{room_id}/signoff").json()
        assert got["signed_off"] is True
        assert set(got["decisions"].keys()) == {"C1", "C3"}

        snap = client.get(f"/api/rooms/{room_id}").json()
        assert snap["human_signoff"]["signed_off"] is True
        assert set(snap["human_signoff"]["decisions"].keys()) == {"C1", "C3"}
        assert len(snap["verdict"]["decision_vote_notes"]["C3"]) == 2
        assert snap["verdict"]["chair_notes"] == "Ready for human sign-off."

        rooms_list = client.get("/api/rooms").json()
        assert rooms_list[0]["human_signed_off"] is True
        assert rooms_list[0]["human_signoff_count"] == 2

        board = store.get_board(room_id=room_id)
        assert board["human_signoff"]["signed_off"] is True
        assert board["human_signoff"]["decision_count"] == 2

        # Clearing all picks & summary marks signed_off=False
        cleared = client.post(
            f"/api/rooms/{room_id}/signoff",
            json={"decisions": {}, "summary": ""},
        ).json()
        assert cleared["signed_off"] is False
        assert cleared["decisions"] == {}


def test_viewer_lifecycle_default_port_probe_and_orphan_cleanup(
    tmp_path: Path, monkeypatch
) -> None:
    """C25: Probe default port before spawning, and terminate spawned child on startup timeout."""
    monkeypatch.delenv("DELIBERATION_DISABLE_VIEWER", raising=False)
    db_path = (tmp_path / "probe.db").resolve()
    DeliberationStore(db_path)

    # 1) When viewer.json is missing, ensure_viewer_running probes DEFAULT_VIEWER_PORT and reuses it
    spawn_called = False

    def _fail_if_spawned(*_args, **_kwargs):
        nonlocal spawn_called
        spawn_called = True
        raise AssertionError("Should not spawn when default port already serves the same DB!")

    monkeypatch.setattr(
        viewer_mod,
        "_fetch_health",
        lambda port: {
            "ok": True,
            "pid": os.getpid(),
            "version": __version__,
            "db_path": str(db_path),
        }
        if port == viewer_mod.DEFAULT_VIEWER_PORT
        else None,
    )
    monkeypatch.setattr(viewer_mod.subprocess, "run", _fail_if_spawned)

    reused_url = ensure_viewer_running(db_path)
    assert reused_url == f"http://127.0.0.1:{viewer_mod.DEFAULT_VIEWER_PORT}"
    assert spawn_called is False
    assert _viewer_state_path(db_path).exists()

    # 2) Startup timeout MUST terminate the spawned child process so no orphan leaks!
    timeout_db = (tmp_path / "timeout.db").resolve()
    DeliberationStore(timeout_db)

    sleeper = subprocess.Popen(
        [sys.executable, "-c", "import time; time.sleep(30)"],
        stdin=subprocess.DEVNULL,
        stdout=subprocess.DEVNULL,
        stderr=subprocess.DEVNULL,
    )
    try:
        monkeypatch.setattr(viewer_mod, "_fetch_health", lambda _port: None)
        monkeypatch.setattr(viewer_mod, "_probe_health", lambda _port, _db: False)
        monkeypatch.setattr(
            viewer_mod.subprocess,
            "run",
            lambda *_args, **_kwargs: SimpleNamespace(returncode=0, stdout=str(sleeper.pid)),
        )

        result = ensure_viewer_running(timeout_db, startup_timeout=0.15)
        assert result is None
        # Child process MUST have been terminated cleanly!
        exit_code = sleeper.wait(timeout=2.0)
        assert exit_code != 0
    finally:
        if sleeper.poll() is None:
            sleeper.kill()
            sleeper.wait(timeout=2.0)


def test_viewer_sse_finalized_settle_and_invalid_room_error(tmp_path: Path) -> None:
    """C25: Finalized SSE emits `event: settled` & closes cleanly; invalid room emits `event: error`."""
    store = DeliberationStore(tmp_path / "sse_settle.db")
    created = store.create_room(
        title="SSE Settle Room",
        topic="Verify clean SSE lifecycle for finalized and missing rooms.",
        participants=[
            ParticipantSpec(id="p1", model="m1"),
            ParticipantSpec(id="p2", model="m2"),
        ],
        translation_lang="",
    )
    room_id = str(created["room_id"])
    for pid in ("p1", "p2"):
        store.commit_blind_review(
            room_id=room_id,
            participant_id=pid,
            summary="No issues found.",
            claims=[],
            clean_attestation=[
                Grounding(type="code_ref", ref=f"{pid}.py:1", detail="checked invariant 1"),
                Grounding(type="code_ref", ref=f"{pid}.py:2", detail="checked invariant 2"),
            ],
        )
    for pid in ("p1", "p2"):
        store.complete_cross_exam(room_id=room_id, participant_id=pid, summary="Confirmed clean.")
    store.finalize_room(room_id=room_id)

    app = create_viewer_app(
        store,
        idle_seconds=0,
        poll_interval=0.05,
        settled_grace_seconds=0.18,
        settled_poll_interval=0.05,
    )
    with TestClient(app) as client:
        # Finalized room stream emits snapshot, then settled, and closes cleanly without hanging!
        with client.stream("GET", f"/api/rooms/{room_id}/stream") as resp:
            assert resp.status_code == 200
            body = "".join(resp.iter_text())
        assert "event: snapshot" in body
        assert "event: settled" in body

        # Missing room stream emits event: error and closes cleanly!
        with client.stream("GET", "/api/rooms/rm_does_not_exist/stream") as resp:
            assert resp.status_code == 200
            err_body = "".join(resp.iter_text())
        assert "event: error" in err_body
        assert "ROOM_NOT_FOUND" in err_body
