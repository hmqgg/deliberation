"""Unit and multi-process concurrency tests for deliberation_mcp.store."""

from __future__ import annotations

import multiprocessing
from pathlib import Path

import pytest

from deliberation_mcp.models import (
    ClaimInput,
    DecisionOption,
    DeliberationError,
    Grounding,
    ParticipantSpec,
)
from deliberation_mcp.store import DeliberationStore


def _anchor(ref: str = "src/app.py:42", detail: str = "verified in source") -> list[Grounding]:
    return [Grounding(type="code_ref", ref=ref, detail=detail)]


def _claim(
    *,
    title: str = "Migration imports live code",
    statement: str = "Migration invokes current compiler instead of frozen snapshot.",
    kind: str = "RISK",
    severity: str = "P0",
    track: str = "correctness",
    effort: str = "s",
    mitigation: str = "",
) -> ClaimInput:
    return ClaimInput(
        kind=kind,  # type: ignore[arg-type]
        severity=severity,  # type: ignore[arg-type]
        track=track,  # type: ignore[arg-type]
        effort=effort,  # type: ignore[arg-type]
        title=title,
        statement=statement,
        grounding=_anchor(),
        mitigation=mitigation,
    )


def _participants() -> list[ParticipantSpec]:
    return [
        ParticipantSpec(id="opus", role="correctness skeptic", model="claude-opus-5-5"),
        ParticipantSpec(id="astra", role="runtime & DB auditor", model="gpt-6.2-astra"),
        ParticipantSpec(id="neon", role="architecture & DX", model="gemini-4-neon"),
    ]


def test_blind_commit_lock_and_atomic_unlock(tmp_path: Path) -> None:
    store = DeliberationStore(tmp_path / "rooms.db")
    created = store.create_room(
        title="Async Bus RFC",
        topic="Evaluate proposed SQLite WAL event bus for cross-agent review.",
        participants=_participants(),
        mode="design_signoff",
        context_paths=["src/deliberation_mcp/store.py"],
    )
    room_id = created["room_id"]
    assert created["phase"] == "blind"

    # Seat 1 commits -> board stays locked
    r1 = store.commit_blind_review(
        room_id=room_id,
        participant_id="opus",
        summary="Found one P0 failure mode.",
        claims=[_claim(title="Lock timeout under write burst")],
        score=6.5,
    )
    assert r1["unlocked"] is False
    assert r1["phase"] == "blind"
    assert r1["committed_claims"] == ["C1"]

    board_locked = store.get_board(room_id=room_id, participant_id="astra")
    assert board_locked["locked"] is True
    assert "claims" not in board_locked

    detail_locked = store.get_claim_details(
        room_id=room_id, claim_ids=["C1"], participant_id="astra"
    )
    assert detail_locked["locked"] is True

    # Cannot act or finalize during blind phase
    with pytest.raises(DeliberationError, match="PHASE_MISMATCH"):
        store.act_on_claim(
            room_id=room_id,
            participant_id="astra",
            claim_id="C1",
            action="CHALLENGE",
            note="Trying to act early",
            grounding=_anchor(),
        )
    with pytest.raises(DeliberationError, match="BLIND_PHASE_NOT_UNLOCKED"):
        store.finalize_room(room_id=room_id)

    # Duplicate blind commit blocked
    with pytest.raises(DeliberationError, match="ALREADY_COMMITTED"):
        store.commit_blind_review(
            room_id=room_id,
            participant_id="opus",
            summary="Duplicate attempt",
            claims=[_claim()],
        )

    # Seat 2 commits -> still locked
    r2 = store.commit_blind_review(
        room_id=room_id,
        participant_id="astra",
        summary="Found schema fork.",
        claims=[
            ClaimInput(
                kind="DECISION",
                severity="P1",
                track="architecture",
                effort="m",
                title="Stdio WAL vs HTTP daemon",
                statement="Prefer stdio + SQLite WAL for v1 zero-config ergonomics.",
                grounding=[
                    Grounding(
                        type="constraint_ref",
                        ref="zero-config requirement",
                        detail="Avoids managing background daemon lifecycle.",
                    )
                ],
                options=[
                    DecisionOption(
                        option="Stdio + WAL",
                        pros="Zero config",
                        cons="Local only",
                        recommended=True,
                    ),
                    DecisionOption(
                        option="HTTP daemon", pros="Cross-host", cons="Port/lifecycle ops"
                    ),
                ],
            )
        ],
        score=7.0,
    )
    assert r2["unlocked"] is False

    # Seat 3 commits -> atomically unlocks
    r3 = store.commit_blind_review(
        room_id=room_id,
        participant_id="neon",
        summary="Found quick win.",
        claims=[
            _claim(
                title="Add quick ruff/mypy pre-commit check",
                statement="Catch type drift immediately in local dev.",
                severity="P2",
                track="quick_win",
                effort="xs",
                mitigation="Add 1-line check command",
            )
        ],
        score=7.5,
    )
    assert r3["unlocked"] is True
    assert r3["phase"] == "cross_exam"

    # Anonymization during cross-exam: peer IDs & models must NOT leak
    board = store.get_board(room_id=room_id, participant_id="astra")
    assert board["locked"] is False
    assert board["anonymous_active"] is True
    for item in board["claims"]:
        assert "participant_id" not in item["author"]
        assert "model" not in item["author"]
        if item["claim_id"] == "C2":
            assert item["author"]["is_self"] is True
        else:
            assert item["author"]["is_self"] is False
    assert set(board["peer_claims_unexamined_by_you"]) == {"C1", "C3"}


def test_anti_over_concession_and_grounding_guards(tmp_path: Path) -> None:
    store = DeliberationStore(tmp_path / "rooms.db")
    room_id = store.create_room(
        title="Guard Test",
        topic="Test anti-sycophancy guards",
        participants=_participants()[:2],
        mode="code_audit",
    )["room_id"]
    store.commit_blind_review(
        room_id=room_id,
        participant_id="opus",
        summary="Opus blind",
        claims=[_claim(title="SQLite lock is a complete no-op", severity="P1")],
    )
    store.commit_blind_review(
        room_id=room_id,
        participant_id="astra",
        summary="Astra blind",
        claims=[
            _claim(
                title="Chat CSS has 107 !important rules",
                severity="P1",
                track="quick_win",
                effort="s",
            )
        ],
    )

    # CHALLENGE without grounding -> blocked
    with pytest.raises(DeliberationError, match="GROUNDING_REQUIRED"):
        store.act_on_claim(
            room_id=room_id,
            participant_id="astra",
            claim_id="C1",
            action="CHALLENGE",
            note="I disagree with this claim.",
            grounding=[],
        )

    # Self-verify -> blocked
    with pytest.raises(DeliberationError, match="SELF_VERIFY_FORBIDDEN"):
        store.act_on_claim(
            room_id=room_id,
            participant_id="opus",
            claim_id="C1",
            action="VERIFY",
            note="I double-checked my own claim.",
            grounding=_anchor(),
        )

    # Polite ungrounded self-concession -> BLOCKED!
    with pytest.raises(DeliberationError, match="OVER_CONCESSION_BLOCKED"):
        store.act_on_claim(
            room_id=room_id,
            participant_id="astra",
            claim_id="C2",
            action="CONCEDE",
            note="Sure, let me drop this to avoid clutter.",
        )

    # Instead, REFINE keeps the fact alive while adjusting severity/track and preserving original_severity
    refined = store.act_on_claim(
        room_id=room_id,
        participant_id="astra",
        claim_id="C2",
        action="REFINE",
        note="Fact still stands, keeping as P2 quick_win rather than P1 blocker.",
        proposed_severity="P2",
        proposed_track="quick_win",
        updated_mitigation="Adopt CSS Modules for new components.",
    )
    assert refined["new_status"] == "open"
    assert refined["severity"] == "P2"
    assert refined["track"] == "quick_win"

    # Peer CHALLENGE with grounding -> contested
    store.act_on_claim(
        room_id=room_id,
        participant_id="astra",
        claim_id="C1",
        action="CHALLENGE",
        note="held_locks() still enforces shared-to-exclusive upgrade checks on SQLite.",
        grounding=_anchor("src/persistence/operations.py:40", "Raises RuntimeError on upgrade"),
    )
    detail = store.get_claim_details(room_id=room_id, claim_ids=["C1"])
    challenge_action_id = detail["claims"][0]["actions"][0]["id"]
    assert detail["claims"][0]["status"] == "contested"

    # Author CONCEDE referencing peer CHALLENGE action id -> allowed -> retracted
    conceded = store.act_on_claim(
        room_id=room_id,
        participant_id="opus",
        claim_id="C1",
        action="CONCEDE",
        note="Overstated in blind review: upgrade checks do run, only cross-tx contention is invisible.",
        refuted_by_action_id=challenge_action_id,
    )
    assert conceded["new_status"] == "retracted"


def test_claim_conservation_gate_and_signoff_verdicts(tmp_path: Path) -> None:
    store = DeliberationStore(tmp_path / "rooms.db")
    room_id = store.create_room(
        title="Sign-off Gate Test",
        topic="Verify zero-dropping gate and GO/CONDITIONAL_GO/NO_GO logic.",
        participants=_participants()[:2],
        mode="design_signoff",
    )["room_id"]
    store.commit_blind_review(
        room_id=room_id,
        participant_id="opus",
        summary="Opus blind",
        claims=[
            _claim(title="Unmitigated P0 data corruption", severity="P0", mitigation=""),
            _claim(title="High-churn runtime loop", severity="P1", track="architecture"),
        ],
        score=5.5,
    )
    store.commit_blind_review(
        room_id=room_id,
        participant_id="astra",
        summary="Astra blind",
        claims=[
            _claim(
                title="Add prettier check to CI",
                severity="P2",
                track="quick_win",
                effort="xs",
                mitigation="Add pnpm prettier --check to check.sh",
            )
        ],
        score=6.5,
    )

    # Cannot complete cross-exam without examining any peer claim
    with pytest.raises(DeliberationError, match="NO_PEER_EXAMINATION"):
        store.complete_cross_exam(
            room_id=room_id,
            participant_id="astra",
            summary="Done without checking anyone.",
        )

    # Astra verifies C1 (P0) ONLY; leaves C2 (P1) completely unexamined
    store.act_on_claim(
        room_id=room_id,
        participant_id="astra",
        claim_id="C1",
        action="VERIFY",
        note="Reproduced corruption in temp PG17.",
        grounding=[
            Grounding(type="cmd_output", ref="replay_migration.py", detail="RUNTIME_UNAVAILABLE")
        ],
    )
    # Opus adds second-order claim in cross-exam and verifies C3
    added = store.add_claim(
        room_id=room_id,
        participant_id="opus",
        claim=_claim(
            title="MCP integration tests also skipped with Temporal fixture",
            severity="P1",
            track="correctness",
            mitigation="Move fixture to conftest and require services in CI",
        ),
    )
    assert added["claim_id"] == "C4"
    store.act_on_claim(
        room_id=room_id,
        participant_id="opus",
        claim_id="C3",
        action="VERIFY",
        note="Confirmed prettier is installed but missing from check.sh.",
        grounding=_anchor("scripts/check.sh:88", "No prettier invocation"),
    )

    # Finalize MUST reject because C2 and C4 (both P1) have zero peer examination!
    with pytest.raises(DeliberationError, match="UNEXAMINED_HIGH_SEVERITY_CLAIMS"):
        store.finalize_room(room_id=room_id)

    # Explicit override preserves them in minority section & full disposition ledger, and flags NO_GO
    # due to unmitigated P0 C1.
    verdict = store.finalize_room(
        room_id=room_id,
        chair_notes="Keep C2 and C4 explicitly tracked.",
        allow_unexamined=True,
    )
    assert verdict["signoff_status"] == "NO_GO"
    assert verdict["blocking_claim_ids"] == ["C1"]
    assert verdict["quick_win_claim_ids"] == ["C3"]
    assert set(verdict["preserved_minority_claim_ids"]) == {"C2", "C4"}

    report = verdict["markdown_report"]
    assert "Full Claim Disposition Ledger" in report
    assert "Quick Wins Track" in report
    assert "Preserved Unilateral / Minority Findings" in report
    assert "claude-opus-5-5" in report
    assert "gpt-6.2-astra" in report
    assert "C1" in report and "C2" in report and "C3" in report and "C4" in report


def test_emergency_force_unlock_and_tradeoff_conditional_go(tmp_path: Path) -> None:
    store = DeliberationStore(tmp_path / "rooms.db")
    room_id = store.create_room(
        title="Partial Unlock",
        topic="One participant times out; remaining seats complete deliberation.",
        participants=_participants(),
        mode="design_signoff",
    )["room_id"]
    store.commit_blind_review(
        room_id=room_id,
        participant_id="opus",
        summary="Opus review",
        claims=[
            _claim(
                title="Prefer modular monolith vs microservices",
                kind="DECISION",
                severity="P1",
                track="architecture",
                mitigation="Human product/team choice",
            )
        ],
    )
    store.commit_blind_review(
        room_id=room_id,
        participant_id="astra",
        summary="Astra review",
        claims=[
            _claim(
                title="Freeze migrations",
                severity="P0",
                track="correctness",
                mitigation="Add AST guard test with baseline allowlist",
            )
        ],
    )
    unlocked = store.force_unlock(room_id=room_id, reason="neon timed out after 10m")
    assert unlocked["skipped_participants"] == ["neon"]

    store.act_on_claim(
        room_id=room_id,
        participant_id="astra",
        claim_id="C1",
        action="MARK_TRADEOFF",
        note="Depends on whether team grows beyond 3 engineers in 12 months.",
    )
    store.act_on_claim(
        room_id=room_id,
        participant_id="opus",
        claim_id="C2",
        action="VERIFY",
        note="Confirmed 12 migrations import live package code.",
        grounding=_anchor("migrations/versions/e2f8a4c1b7d3.py:21", "Imports compile_definition"),
    )
    verdict = store.finalize_room(room_id=room_id)
    assert verdict["signoff_status"] == "CONDITIONAL_GO"
    assert verdict["human_tradeoff_claim_ids"] == ["C1"]


def _worker_commit(
    db_path: str, room_id: str, participant_id: str, out_q: multiprocessing.Queue
) -> None:
    store = DeliberationStore(db_path)
    res = store.commit_blind_review(
        room_id=room_id,
        participant_id=participant_id,
        summary=f"Concurrent commit from {participant_id}",
        claims=[
            _claim(
                title=f"Finding from {participant_id}",
                severity="P1",
                mitigation="Fix it",
            )
        ],
        score=7.0,
    )
    out_q.put((participant_id, res["unlocked"], res["committed_claims"]))


def test_multiprocess_sqlite_wal_concurrency(tmp_path: Path) -> None:
    db_file = tmp_path / "concurrent.db"
    store = DeliberationStore(db_file)
    specs = [ParticipantSpec(id=f"agent-{i}", model=f"m-{i}") for i in range(4)]
    room_id = store.create_room(
        title="Concurrency Stress",
        topic="Ensure 4 independent processes safely share one WAL SQLite ledger.",
        participants=specs,
        mode="code_audit",
    )["room_id"]

    ctx = multiprocessing.get_context("spawn")
    queue: multiprocessing.Queue = ctx.Queue()
    procs = [
        ctx.Process(target=_worker_commit, args=(str(db_file), room_id, f"agent-{i}", queue))
        for i in range(4)
    ]
    for p in procs:
        p.start()
    for p in procs:
        p.join(timeout=20)
        assert p.exitcode == 0

    results = [queue.get(timeout=5) for _ in range(4)]
    unlocks = [r[1] for r in results]
    all_claim_ids = [cid for r in results for cid in r[2]]

    assert unlocks.count(True) == 1
    assert sorted(all_claim_ids) == ["C1", "C2", "C3", "C4"]
    board = store.get_board(room_id=room_id)
    assert board["locked"] is False
    assert len(board["claims"]) == 4
