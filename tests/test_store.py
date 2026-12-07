"""Unit and multi-process concurrency tests for deliberation_mcp.store (v0.2)."""

from __future__ import annotations

import multiprocessing
import sqlite3
from pathlib import Path

import pytest

from deliberation_mcp.models import (
    BatchActionInput,
    ClaimInput,
    DecisionOption,
    DeliberationError,
    Grounding,
    ParticipantSpec,
    TranslationItemInput,
)
from deliberation_mcp.store import (
    DeliberationStore,
    normalize_reasoning_effort,
    split_model_reasoning_effort,
)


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
    confidence: float = 0.85,
    mitigation: str = "",
) -> ClaimInput:
    return ClaimInput(
        kind=kind,  # type: ignore[arg-type]
        severity=severity,  # type: ignore[arg-type]
        track=track,  # type: ignore[arg-type]
        effort=effort,  # type: ignore[arg-type]
        confidence=confidence,
        title=title,
        statement=statement,
        grounding=_anchor(),
        mitigation=mitigation,
    )


def _participants() -> list[ParticipantSpec]:
    return [
        ParticipantSpec(
            id="opus", role="correctness skeptic", stance="skeptic", model="claude-opus-5-5"
        ),
        ParticipantSpec(
            id="astra", role="runtime & DB auditor", stance="red_team", model="gpt-6.2-astra"
        ),
        ParticipantSpec(
            id="neon", role="architecture & DX", stance="advocate", model="gemini-4-neon"
        ),
    ]


def test_blind_commit_lock_anonymization_and_latin_square_order(tmp_path: Path) -> None:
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

    brief = store.get_brief(room_id=room_id, participant_id="opus")
    assert brief["your_stance"] == "skeptic"
    assert "SKEPTIC" in brief["instruction"]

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
    with pytest.raises(DeliberationError, match="ALREADY_COMMITTED"):
        store.commit_blind_review(
            room_id=room_id,
            participant_id="opus",
            summary="Duplicate attempt",
            claims=[_claim()],
        )

    # Seat 2 & Seat 3 commit -> atomically unlocks
    store.commit_blind_review(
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

    # Anonymization + Latin-square per-reviewer counterbalancing (all 3 seats see distinct orders!)
    board_opus = store.get_board(room_id=room_id, participant_id="opus")
    board_astra = store.get_board(room_id=room_id, participant_id="astra")
    board_neon = store.get_board(room_id=room_id, participant_id="neon")
    board_astra_again = store.get_board(room_id=room_id, participant_id="astra")

    assert board_astra["order_counterbalanced_for_seat"] is True
    order_opus = [c["claim_id"] for c in board_opus["claims"]]
    order_astra = [c["claim_id"] for c in board_astra["claims"]]
    order_neon = [c["claim_id"] for c in board_neon["claims"]]
    assert order_astra == [c["claim_id"] for c in board_astra_again["claims"]]
    assert len({tuple(order_opus), tuple(order_astra), tuple(order_neon)}) == 3

    for item in board_astra["claims"]:
        assert "participant_id" not in item["author"]
        assert "model" not in item["author"]
        assert item["author"]["is_self"] is (item["claim_id"] == "C2")
    assert set(board_astra["peer_claims_unexamined_by_you"]) == {"C1", "C3"}


def test_certified_clean_override_blocks_lazy_lgtm_and_allows_attested_clean(
    tmp_path: Path,
) -> None:
    store = DeliberationStore(tmp_path / "rooms.db")
    room_id = store.create_room(
        title="Small Pure Helper PR",
        topic="Review 40-line pure helper utility.",
        participants=_participants()[:2],
        mode="code_audit",
    )["room_id"]

    # Empty claims with < 2 clean attestations -> rejected (no lazy LGTM)
    with pytest.raises(DeliberationError, match="EMPTY_CLAIMS_OR_ATTESTATION"):
        store.commit_blind_review(
            room_id=room_id,
            participant_id="opus",
            summary="Looks good to me.",
            claims=[],
            clean_attestation=_anchor("src/util.py:1-20", "checked bounds"),
        )

    # Empty claims with >= 2 concrete clean attestations -> accepted
    clean_res = store.commit_blind_review(
        room_id=room_id,
        participant_id="opus",
        summary="Verified bounds, error handling, and pure determinism — no material issues.",
        claims=[],
        score=9.5,
        clean_attestation=[
            Grounding(
                type="code_ref", ref="src/util.py:1-20", detail="Checked empty/Unicode edge cases"
            ),
            Grounding(type="cmd_output", ref="pytest tests/test_util.py", detail="14/14 passed"),
        ],
    )
    assert clean_res["certified_clean"] is True
    assert clean_res["committed_claims"] == []

    store.commit_blind_review(
        room_id=room_id,
        participant_id="astra",
        summary="Verified helper cleanly as well.",
        claims=[],
        score=9.5,
        clean_attestation=[
            Grounding(type="code_ref", ref="src/util.py:21-40", detail="Zero side effects or I/O"),
            Grounding(type="constraint_ref", ref="mypy strict", detail="Fully typed signatures"),
        ],
    )
    verdict = store.finalize_room(room_id=room_id)
    assert verdict["signoff_status"] == "GO"
    assert len(verdict["telemetry"]["certified_clean_seats"]) == 2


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

    with pytest.raises(DeliberationError, match="GROUNDING_REQUIRED"):
        store.act_on_claim(
            room_id=room_id,
            participant_id="astra",
            claim_id="C1",
            action="CHALLENGE",
            note="I disagree with this claim.",
            grounding=[],
        )

    with pytest.raises(DeliberationError, match="SELF_VERIFY_FORBIDDEN"):
        store.act_on_claim(
            room_id=room_id,
            participant_id="opus",
            claim_id="C1",
            action="VERIFY",
            note="I double-checked my own claim.",
            grounding=_anchor(),
        )

    with pytest.raises(DeliberationError, match="OVER_CONCESSION_BLOCKED"):
        store.act_on_claim(
            room_id=room_id,
            participant_id="astra",
            claim_id="C2",
            action="CONCEDE",
            note="Sure, let me drop this to avoid clutter.",
        )

    refined = store.act_on_claim(
        room_id=room_id,
        participant_id="astra",
        claim_id="C2",
        action="REFINE",
        note="Fact still stands, keeping as P2 quick_win rather than P1 blocker.",
        proposed_severity="P2",
        proposed_track="quick_win",
        updated_mitigation="Adopt CSS Modules for new components.",
        confidence=0.95,
    )
    assert refined["new_status"] == "open"
    assert refined["severity"] == "P2"
    assert refined["track"] == "quick_win"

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

    conceded = store.act_on_claim(
        room_id=room_id,
        participant_id="opus",
        claim_id="C1",
        action="CONCEDE",
        note="Overstated in blind review: upgrade checks do run, only cross-tx contention is invisible.",
        refuted_by_action_id=challenge_action_id,
    )
    assert conceded["new_status"] == "retracted"


def test_merge_into_borda_peer_only_decision_votes_and_atomic_batch(tmp_path: Path) -> None:
    store = DeliberationStore(tmp_path / "rooms.db")
    room_id = store.create_room(
        title="Merge & Borda Test",
        topic="Test independent blind convergence, atomic batching, and peer-only Borda.",
        participants=_participants(),
        mode="design_signoff",
    )["room_id"]

    # Both opus (C1) and astra (C2) independently catch the same migration bug in blind review!
    store.commit_blind_review(
        room_id=room_id,
        participant_id="opus",
        summary="Migration imports live compiler",
        claims=[
            _claim(
                title="Migrations import live compiler",
                severity="P0",
                track="correctness",
                mitigation="Inline frozen compiler snapshot and add AST guard",
            )
        ],
        score=6.0,
    )
    store.commit_blind_review(
        room_id=room_id,
        participant_id="astra",
        summary="Reproduced migration divergence on PG17",
        claims=[
            ClaimInput(
                kind="RISK",
                severity="P0",
                track="correctness",
                effort="s",
                confidence=0.98,
                title="e2f8a4c1b7d3 upgrade divergence",
                statement="Same workflow yields RUNTIME_UNAVAILABLE when upgraded with current HEAD.",
                grounding=[
                    Grounding(
                        type="cmd_output",
                        ref="replay_migration.py",
                        detail="PG17 path B returned RUNTIME_UNAVAILABLE",
                    )
                ],
                mitigation="Forward migration + freeze snapshot",
            )
        ],
        score=6.0,
    )
    store.commit_blind_review(
        room_id=room_id,
        participant_id="neon",
        summary="Architecture fork and quick win",
        claims=[
            ClaimInput(
                kind="DECISION",
                severity="P1",
                track="architecture",
                effort="m",
                title="Split create_app vs graph_fields first",
                statement="Choose which refactor delivers higher defect reduction first.",
                grounding=_anchor("src/workflows/compiler.py:1360", "CC=136 cohesive graph state"),
                options=[
                    DecisionOption(
                        option="graph_fields first", pros="High defect risk", cons="Harder"
                    ),
                    DecisionOption(
                        option="create_app first", pros="High churn", cons="Low coupling"
                    ),
                ],
            ),
            _claim(
                title="Self-promoted pet nit",
                severity="P2",
                track="quick_win",
                effort="xs",
                mitigation="Nice to have",
            ),
        ],
        score=7.0,
    )

    # Non-author cannot MERGE_INTO someone else's claim (prevents swallowing peer views!)
    with pytest.raises(DeliberationError, match="MERGE_AUTHOR_ONLY"):
        store.act_on_claim(
            room_id=room_id,
            participant_id="opus",
            claim_id="C2",
            action="MERGE_INTO",
            target_claim_id="C1",
            note="Trying to merge someone else's claim into mine.",
        )

    # Atomic batch rollback: second item missing grounding rolls back item 0 too!
    with pytest.raises(DeliberationError, match="Batch item #1"):
        store.act_batch(
            room_id=room_id,
            participant_id="astra",
            actions=[
                BatchActionInput(
                    claim_id="C2",
                    action="MERGE_INTO",
                    target_claim_id="C1",
                    note="Same root cause as C1; merging my PG17 repro into C1.",
                ),
                BatchActionInput(
                    claim_id="C3",
                    action="VERIFY",
                    note="Missing grounding should roll back entire batch!",
                    grounding=[],
                ),
            ],
        )
    # Confirm C2 was NOT merged after rollback
    assert (
        store.get_claim_details(room_id=room_id, claim_ids=["C2"])["claims"][0]["status"] == "open"
    )

    # Valid atomic batch succeeds
    batch_res = store.act_batch(
        room_id=room_id,
        participant_id="astra",
        actions=[
            BatchActionInput(
                claim_id="C2",
                action="MERGE_INTO",
                target_claim_id="C1",
                note="Same root cause as C1; pooling my PG17 repro evidence.",
            ),
            BatchActionInput(
                claim_id="C3",
                action="VERIFY",
                note="Confirmed graph_fields has much denser state coupling than create_app.",
                grounding=_anchor("src/workflows/compiler.py:1360", "Cohesive state variables"),
            ),
        ],
    )
    assert batch_res["applied_count"] == 2

    # C1 now automatically has status=verified, merged_from_claims=["C2"], and corroborated_grounding!
    c1_detail = store.get_claim_details(room_id=room_id, claim_ids=["C1"])["claims"][0]
    assert c1_detail["status"] == "verified"
    assert c1_detail["merged_from_claims"] == ["C2"]
    assert len(c1_detail["corroborated_grounding"]) == 1

    # Opus and Neon examine peer claims and cast Borda priority + Decision votes
    store.act_on_claim(
        room_id=room_id,
        participant_id="opus",
        claim_id="C3",
        action="VERIFY",
        note="Agreed: graph_fields should go before create_app.",
        grounding=_anchor("src/api/app.py:349", "Independent route closures"),
    )
    store.act_on_claim(
        room_id=room_id,
        participant_id="neon",
        claim_id="C1",
        action="VERIFY",
        note="Confirmed live compiler import in migration.",
        grounding=_anchor("migrations/versions/e2f8a4c1b7d3.py:21", "compile_definition import"),
    )

    store.complete_cross_exam(
        room_id=room_id,
        participant_id="opus",
        summary="Aligned on P0 migration and graph_fields first.",
        revised_score=6.3,
        priority_claim_ids=["C1", "C3"],
        decision_votes={"C3": "graph_fields first"},
    )
    store.complete_cross_exam(
        room_id=room_id,
        participant_id="astra",
        summary="Aligned; merged C2 into C1.",
        revised_score=6.3,
        # Voting for merged C2 folds cleanly into C1!
        priority_claim_ids=["C2", "C3"],
        decision_votes={"C3": "graph_fields first"},
    )
    store.complete_cross_exam(
        room_id=room_id,
        participant_id="neon",
        summary="Aligned on C1 and C3; personally like my C4 too.",
        revised_score=6.5,
        # Neon puts its own C4 #1 to test Peer-Only Borda self-bias exposure!
        priority_claim_ids=["C4", "C1", "C3"],
        decision_votes={"C3": "graph_fields first"},
    )

    verdict = store.finalize_room(room_id=room_id)
    assert verdict["signoff_status"] == "CONDITIONAL_GO"
    assert verdict["telemetry"]["independent_blind_merges"] == 1

    # Peer-Only Borda puts C3 (voted by opus & astra = 1+1=2 peer pts) and C1 (voted by neon = 2 peer pts;
    # opus & astra are co-owners via merge so their votes don't inflate peer_only_borda!),
    # while C4 (only self-voted by neon) has peer_only_borda=0 and self_only=True!
    borda_by_id = {row["claim_id"]: row for row in verdict["borda_priority_ranking"]}
    assert borda_by_id["C4"]["all_seat_borda"] == 3
    assert borda_by_id["C4"]["peer_only_borda"] == 0
    assert borda_by_id["C4"]["self_only"] is True
    assert borda_by_id["C1"]["peer_only_borda"] == 2
    assert borda_by_id["C3"]["peer_only_borda"] == 2
    assert len(verdict["decision_votes"]["C3"]["graph_fields first"]) == 3

    report = verdict["markdown_report"]
    assert "Borda Count — Peer-Only vs All-Seat" in report
    assert "SELF-ONLY" in report
    assert "Decision Option Votes" in report
    assert "Anti-Conformity & Deliberation Telemetry" in report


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

    with pytest.raises(DeliberationError, match="NO_PEER_EXAMINATION"):
        store.complete_cross_exam(
            room_id=room_id,
            participant_id="astra",
            summary="Done without checking anyone.",
        )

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

    with pytest.raises(DeliberationError, match="UNEXAMINED_HIGH_SEVERITY_CLAIMS"):
        store.finalize_room(room_id=room_id)

    verdict = store.finalize_room(
        room_id=room_id,
        chair_notes="Keep C2 and C4 explicitly tracked.",
        allow_unexamined=True,
    )
    assert verdict["signoff_status"] == "NO_GO"
    assert verdict["blocking_claim_ids"] == ["C1"]
    assert verdict["quick_win_claim_ids"] == ["C3"]
    assert set(verdict["preserved_minority_claim_ids"]) == {"C2", "C4"}


def test_emergency_force_unlock_and_schema_upgrade_from_v01(tmp_path: Path) -> None:
    db_file = tmp_path / "legacy_v01.db"
    # Simulate an existing v0.1 SQLite DB missing the v0.2 columns
    conn = sqlite3.connect(str(db_file))
    conn.executescript(
        """
        CREATE TABLE rooms (
            id TEXT PRIMARY KEY, title TEXT NOT NULL, topic TEXT NOT NULL, mode TEXT NOT NULL,
            context_paths_json TEXT NOT NULL, rubric_json TEXT NOT NULL, anonymous INTEGER NOT NULL,
            phase TEXT NOT NULL, max_rounds INTEGER NOT NULL, seq INTEGER NOT NULL DEFAULT 0,
            claim_counter INTEGER NOT NULL DEFAULT 0, created_at REAL NOT NULL,
            unlocked_at REAL, unlock_reason TEXT, finalized_at REAL, verdict_json TEXT
        );
        CREATE TABLE participants (
            room_id TEXT NOT NULL, participant_id TEXT NOT NULL, seat TEXT NOT NULL,
            role TEXT NOT NULL DEFAULT '', model TEXT NOT NULL DEFAULT '',
            blind_committed INTEGER NOT NULL DEFAULT 0, blind_score REAL, blind_summary TEXT,
            blind_committed_at REAL, cross_exam_done INTEGER NOT NULL DEFAULT 0,
            cross_exam_score REAL, cross_exam_summary TEXT, cross_exam_priorities_json TEXT,
            cross_exam_done_at REAL, PRIMARY KEY (room_id, participant_id)
        );
        CREATE TABLE claims (
            room_id TEXT NOT NULL, claim_id TEXT NOT NULL, author_participant_id TEXT NOT NULL,
            kind TEXT NOT NULL, severity TEXT NOT NULL, original_severity TEXT NOT NULL,
            track TEXT NOT NULL DEFAULT 'architecture', original_track TEXT NOT NULL DEFAULT 'architecture',
            effort TEXT NOT NULL DEFAULT 'm', title TEXT NOT NULL, statement TEXT NOT NULL,
            grounding_json TEXT NOT NULL, options_json TEXT NOT NULL, mitigation TEXT NOT NULL DEFAULT '',
            origin_phase TEXT NOT NULL, status TEXT NOT NULL, created_seq INTEGER NOT NULL,
            updated_seq INTEGER NOT NULL, created_at REAL NOT NULL, PRIMARY KEY (room_id, claim_id)
        );
        CREATE TABLE actions (
            id INTEGER PRIMARY KEY AUTOINCREMENT, room_id TEXT NOT NULL, claim_id TEXT NOT NULL,
            actor_participant_id TEXT NOT NULL, action TEXT NOT NULL, note TEXT NOT NULL,
            grounding_json TEXT NOT NULL, refuted_by_action_id INTEGER, proposed_severity TEXT,
            proposed_track TEXT, updated_mitigation TEXT, seq INTEGER NOT NULL, created_at REAL NOT NULL
        );
        """
    )
    conn.close()

    store = DeliberationStore(db_file)
    room_id = store.create_room(
        title="Upgraded DB Room",
        topic="Verify seamless forward migration and partial unlock.",
        participants=_participants(),
        mode="design_signoff",
    )["room_id"]
    store.commit_blind_review(
        room_id=room_id,
        participant_id="opus",
        summary="Opus review",
        claims=[_claim(title="Modular monolith vs microservices", kind="DECISION", severity="P1")],
    )
    store.commit_blind_review(
        room_id=room_id,
        participant_id="astra",
        summary="Astra review",
        claims=[_claim(title="Freeze migrations", severity="P0", mitigation="Add AST guard")],
    )
    unlocked = store.force_unlock(room_id=room_id, reason="neon timed out")
    assert unlocked["skipped_participants"] == ["neon"]

    store.act_on_claim(
        room_id=room_id,
        participant_id="astra",
        claim_id="C1",
        action="MARK_TRADEOFF",
        note="Depends on team growth horizon.",
    )
    store.act_on_claim(
        room_id=room_id,
        participant_id="opus",
        claim_id="C2",
        action="VERIFY",
        note="Confirmed 12 migrations import live code.",
        grounding=_anchor("migrations/versions/e2f8a4c1b7d3.py:21", "compile_definition import"),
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
        claims=[_claim(title=f"Finding from {participant_id}", severity="P1", mitigation="Fix it")],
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


def test_threat_model_stalemate_breaker_and_verification_tiers(tmp_path: Path) -> None:
    store = DeliberationStore(tmp_path / "rooms.db")
    created = store.create_room(
        title="Scope Fence & Stalemate Test",
        topic="Evaluate Feishu group reply rules.",
        participants=_participants(),
        mode="design_signoff",
        threat_model="Trusted internal Feishu tenant; single developer.",
        non_goals=["Public internet multi-tenant isolation", "Legacy V0 compatibility"],
        max_claim_rounds=2,
    )
    room_id = created["room_id"]
    brief = store.get_brief(room_id=room_id, participant_id="astra")
    assert brief["threat_model"] == "Trusted internal Feishu tenant; single developer."
    assert len(brief["non_goals"]) == 2
    assert "SCOPE FENCE" in brief["instruction"]

    store.commit_blind_review(
        room_id=room_id,
        participant_id="opus",
        summary="Static finding",
        claims=[
            ClaimInput(
                kind="RISK",
                severity="P1",
                track="correctness",
                title="Add custom WAF parser for internal group names",
                statement="Build full grammar sanitizer for group display names.",
                grounding=[
                    Grounding(
                        type="code_ref", ref="group.py:10", detail="reads name", tier="static"
                    )
                ],
            )
        ],
    )
    store.commit_blind_review(
        room_id=room_id,
        participant_id="astra",
        summary="Live repro finding",
        claims=[
            ClaimInput(
                kind="RISK",
                severity="P0",
                track="correctness",
                title="Migration diverges on PG17",
                statement="Verified migration failure on live PG17 instance.",
                grounding=[
                    Grounding(
                        type="cmd_output",
                        ref="replay_migration.py",
                        detail="RUNTIME_UNAVAILABLE on path B",
                        tier="live_repro",
                    )
                ],
                mitigation="Add forward migration",
            )
        ],
    )
    store.commit_blind_review(
        room_id=room_id,
        participant_id="neon",
        summary="Mock test finding",
        claims=[
            ClaimInput(
                kind="RISK",
                severity="P2",
                track="quick_win",
                title="Add prettier check",
                statement="Caught 127 unformatted files.",
                grounding=[
                    Grounding(
                        type="cmd_output",
                        ref="prettier --check",
                        detail="127 files",
                        tier="mock_test",
                    )
                ],
                mitigation="Add to check.sh",
            )
        ],
    )

    # Turn 1 on C1: over_engineering CHALLENGE
    r1 = store.act_on_claim(
        room_id=room_id,
        participant_id="neon",
        claim_id="C1",
        action="CHALLENGE",
        challenge_reason="over_engineering",
        note="Violates internal tenant threat model; simple JSON escaping suffices.",
        grounding=[
            Grounding(type="constraint_ref", ref="threat_model", detail="Trusted internal tenant")
        ],
    )
    assert r1["stalemate"] is False
    assert r1["challenge_reason"] == "over_engineering"

    # Turn 2 on C1: author REFINE while still contested -> hits max_claim_rounds=2 -> STALEMATE!
    r2 = store.act_on_claim(
        room_id=room_id,
        participant_id="opus",
        claim_id="C1",
        action="REFINE",
        note="Narrowed scope to control chars only, keeping P1.",
    )
    assert r2["stalemate"] is True

    # Further CHALLENGE is physically blocked by stalemate breaker!
    with pytest.raises(DeliberationError, match="CLAIM_STALEMATE_REACHED"):
        store.act_on_claim(
            room_id=room_id,
            participant_id="astra",
            claim_id="C1",
            action="CHALLENGE",
            challenge_reason="out_of_scope",
            note="Still arguing endlessly about this claim.",
            grounding=[Grounding(type="constraint_ref", ref="non_goals", detail="Out of scope")],
        )

    # Escalating to MARK_TRADEOFF cleanly resolves stalemate for human decision!
    esc = store.act_on_claim(
        room_id=room_id,
        participant_id="neon",
        claim_id="C1",
        action="MARK_TRADEOFF",
        note="Escalating sanitization strictness to human call.",
    )
    assert esc["new_status"] == "tradeoff"

    # Verify C2 by both opus & neon -> unanimous 3/3 and live_repro tier!
    store.act_on_claim(
        room_id=room_id,
        participant_id="opus",
        claim_id="C2",
        action="VERIFY",
        note="Confirmed migration import.",
        grounding=[
            Grounding(type="code_ref", ref="e2f8.py:21", detail="imports compiler", tier="static")
        ],
    )
    store.act_on_claim(
        room_id=room_id,
        participant_id="neon",
        claim_id="C2",
        action="VERIFY",
        note="Confirmed as well.",
        grounding=[
            Grounding(type="code_ref", ref="e2f8.py:195", detail="recomputes digest", tier="static")
        ],
    )

    board = store.get_board(room_id=room_id)
    by_id = {c["claim_id"]: c for c in board["claims"]}
    assert by_id["C2"]["consensus_ratio"] == "3/3"
    assert by_id["C2"]["consensus_tier"] == "unanimous"
    assert by_id["C2"]["highest_verification_tier"] == "live_repro"
    assert by_id["C3"]["consensus_ratio"] == "1/3"
    assert by_id["C3"]["consensus_tier"] == "minority"
    assert by_id["C3"]["highest_verification_tier"] == "mock_test"


def test_cross_room_model_stats_strict_denominator_and_metrics(tmp_path: Path) -> None:
    store = DeliberationStore(tmp_path / "rooms.db")
    specs = _participants()

    # Room 1:
    # - opus C1: challenged (factual_error) by astra -> opus concedes -> counts as reviewed + retracted!
    # - opus C2: refined severity only (P1->P2) after neon verifies -> reviewed, refined_only, NOT retracted!
    # - neon C3: never reviewed by any peer -> excluded from reviewed denominator!
    # - astra commits Certified Clean Override despite opus C2 being verified P1 -> clean_override_miss!
    r1 = store.create_room(title="Stats Room 1", topic="Topic 1", participants=specs)["room_id"]
    store.commit_blind_review(
        room_id=r1,
        participant_id="opus",
        summary="Opus blind",
        claims=[
            _claim(title="Wrong assumption about SQLite", severity="P1"),
            _claim(title="Real P1 issue later refined", severity="P1", mitigation="Fix it"),
        ],
    )
    store.commit_blind_review(
        room_id=r1,
        participant_id="astra",
        summary="Clean override that misses C2",
        claims=[],
        clean_attestation=[
            Grounding(type="code_ref", ref="a.py:1", detail="checked a", tier="static"),
            Grounding(type="code_ref", ref="b.py:2", detail="checked b", tier="static"),
        ],
    )
    store.commit_blind_review(
        room_id=r1,
        participant_id="neon",
        summary="Neon blind",
        claims=[_claim(title="Unreviewed P2 nit", severity="P2", track="quick_win")],
    )

    store.act_on_claim(
        room_id=r1,
        participant_id="astra",
        claim_id="C1",
        action="CHALLENGE",
        challenge_reason="factual_error",
        note="Disproved with live repro.",
        grounding=[Grounding(type="cmd_output", ref="test.py", detail="passes", tier="live_repro")],
    )
    act_id = store.get_claim_details(room_id=r1, claim_ids=["C1"])["claims"][0]["actions"][0]["id"]
    store.act_on_claim(
        room_id=r1,
        participant_id="opus",
        claim_id="C1",
        action="CONCEDE",
        note="Fact disproved.",
        refuted_by_action_id=act_id,
    )
    # Neon verifies C2 while still P1, then opus refines track to quick_win (NOT a rejection!)
    store.act_on_claim(
        room_id=r1,
        participant_id="neon",
        claim_id="C2",
        action="VERIFY",
        note="Confirmed real issue.",
        grounding=_anchor("real.py:12", "confirmed"),
    )
    store.act_on_claim(
        room_id=r1,
        participant_id="opus",
        claim_id="C2",
        action="REFINE",
        note="Keep fact as P1 quick_win.",
        proposed_track="quick_win",
    )

    stats = store.get_model_stats()
    by_model = {m["model"]: m for m in stats["models"]}

    opus = by_model["claude-opus-5-5"]
    assert opus["reviewed_claims"] == 2
    assert opus["retracted_claims"] == 1
    assert opus["rejection_rate"] == 50.0
    assert opus["refined_only_claims"] == 1

    astra = by_model["gpt-6.2-astra"]
    assert astra["challenges_issued"] == 1
    assert astra["challenges_upheld"] == 1
    assert astra["live_repro_groundings"] == 1
    assert astra["clean_overrides"] == 1
    assert astra["clean_override_misses"] == 1

    neon = by_model["gemini-4-neon"]
    assert neon["total_claims"] == 1
    assert neon["reviewed_claims"] == 0  # C3 had zero peer examination!


def test_split_model_reasoning_effort_parsing_and_preservation() -> None:
    assert normalize_reasoning_effort("  Extra High ") == "xhigh"
    assert normalize_reasoning_effort("MED") == "medium"

    assert split_model_reasoning_effort("gpt-6.2-astra-max") == ("gpt-6.2-astra", "max")
    assert split_model_reasoning_effort("gpt-6.2-astra") == ("gpt-6.2-astra", "default")
    assert split_model_reasoning_effort("claude-opus-5-5-max") == ("claude-opus-5-5", "max")
    assert split_model_reasoning_effort("gemini-4-neon-xhigh") == ("gemini-4-neon", "xhigh")
    assert split_model_reasoning_effort("gemini-4-neon-extra-high") == ("gemini-4-neon", "xhigh")
    assert split_model_reasoning_effort("o3-mini-high") == ("o3-mini", "high")
    assert split_model_reasoning_effort("claude-3-7-sonnet-thinking") == (
        "claude-3-7-sonnet",
        "thinking",
    )

    # Non-effort model tier names must NOT be stripped
    assert split_model_reasoning_effort("o3-mini") == ("o3-mini", "default")
    assert split_model_reasoning_effort("gpt-4o-mini") == ("gpt-4o-mini", "default")
    assert split_model_reasoning_effort("gemini-2.5-pro") == ("gemini-2.5-pro", "default")
    assert split_model_reasoning_effort("qwen-max") == ("qwen-max", "default")
    assert split_model_reasoning_effort("qwen3-max") == ("qwen3-max", "default")
    assert split_model_reasoning_effort("mistral-medium") == ("mistral-medium", "default")

    # Explicit effort or suffix on preserved tier names works cleanly
    assert split_model_reasoning_effort("qwen3-max-high") == ("qwen3-max", "high")
    assert split_model_reasoning_effort("qwen3-max", "high") == ("qwen3-max", "high")

    # Bracketed / delimited formats & explicit reasoning_effort deduplication
    assert split_model_reasoning_effort("Gemini 4 Neon (XHigh)") == ("Gemini 4 Neon", "xhigh")
    assert split_model_reasoning_effort("claude-opus-5-5 [effort: max]") == (
        "claude-opus-5-5",
        "max",
    )
    assert split_model_reasoning_effort("gpt-6.2-astra@xhigh") == ("gpt-6.2-astra", "xhigh")
    assert split_model_reasoning_effort("openai/gpt-5/high") == ("openai/gpt-5", "high")
    assert split_model_reasoning_effort("openai/gpt-5") == ("openai/gpt-5", "default")
    assert split_model_reasoning_effort("claude-opus-5-5-max", "max") == (
        "claude-opus-5-5",
        "max",
    )
    assert split_model_reasoning_effort("claude-opus-5-5", "Extra High") == (
        "claude-opus-5-5",
        "xhigh",
    )


def test_model_stats_consolidate_same_model_id_with_effort_breakdown(tmp_path: Path) -> None:
    store = DeliberationStore(tmp_path / "rooms.db")

    # Room 1: suffix-encoded thinking intensities (-max / -xhigh)
    r1 = store.create_room(
        title="Effort Stats Room 1",
        topic="Suffix-encoded efforts.",
        participants=[
            ParticipantSpec(id="astra-1", model="gpt-6.2-astra-max"),
            ParticipantSpec(id="neon-1", model="gemini-4-neon-xhigh"),
        ],
    )["room_id"]
    store.commit_blind_review(
        room_id=r1,
        participant_id="astra-1",
        summary="Astra max finding",
        claims=[
            _claim(title="Astra max verified claim", severity="P1"),
            _claim(title="Astra max retracted claim", severity="P1"),
        ],
    )
    store.commit_blind_review(
        room_id=r1,
        participant_id="neon-1",
        summary="Neon xhigh finding",
        claims=[
            ClaimInput(
                kind="RISK",
                severity="P0",
                track="correctness",
                title="Neon live repro claim",
                statement="Verified on live service.",
                grounding=[
                    Grounding(
                        type="cmd_output",
                        ref="repro.sh",
                        detail="reproduced live",
                        tier="live_repro",
                    )
                ],
            )
        ],
    )
    store.act_on_claim(
        room_id=r1,
        participant_id="neon-1",
        claim_id="C1",
        action="VERIFY",
        note="Verified.",
        grounding=_anchor("a.py:1", "verified"),
    )
    store.act_on_claim(
        room_id=r1,
        participant_id="neon-1",
        claim_id="C2",
        action="CHALLENGE",
        challenge_reason="factual_error",
        note="Refuted.",
        grounding=_anchor("a.py:2", "false"),
    )
    c2_challenge_id = store.get_claim_details(room_id=r1, claim_ids=["C2"])["claims"][0]["actions"][
        0
    ]["id"]
    store.act_on_claim(
        room_id=r1,
        participant_id="astra-1",
        claim_id="C2",
        action="CONCEDE",
        note="Retracting C2.",
        refuted_by_action_id=c2_challenge_id,
    )
    store.act_on_claim(
        room_id=r1,
        participant_id="astra-1",
        claim_id="C3",
        action="VERIFY",
        note="Confirmed live bug.",
        grounding=_anchor("b.py:5", "confirmed"),
    )

    # Room 2: same base model IDs (one default, one explicit reasoning_effort="low")
    # PLUS same base model appearing at TWO efforts inside ONE room (rooms_participated must count distinct rooms!)
    # PLUS a participant without `model` whose id ends with `-max` (must NOT be stripped!)
    r2 = store.create_room(
        title="Effort Stats Room 2",
        topic="Explicit effort + default + same-room multi-effort.",
        participants=[
            ParticipantSpec(id="astra-default", model="gpt-6.2-astra"),
            ParticipantSpec(id="astra-low", model="gpt-6.2-astra", reasoning_effort="low"),
            ParticipantSpec(id="mad-max"),
        ],
    )["room_id"]
    store.commit_blind_review(
        room_id=r2,
        participant_id="astra-default",
        summary="Astra default finding",
        claims=[_claim(title="Astra default claim 1", severity="P1")],
    )
    store.commit_blind_review(
        room_id=r2,
        participant_id="astra-low",
        summary="Astra low finding",
        claims=[_claim(title="Astra low claim 1", severity="P2")],
    )
    store.commit_blind_review(
        room_id=r2,
        participant_id="mad-max",
        summary="Unlabeled participant finding",
        claims=[_claim(title="Mad max claim", severity="P2")],
    )
    store.act_on_claim(
        room_id=r2,
        participant_id="mad-max",
        claim_id="C1",
        action="VERIFY",
        note="Verified default claim.",
        grounding=_anchor("c.py:1", "verified"),
    )
    store.act_on_claim(
        room_id=r2,
        participant_id="mad-max",
        claim_id="C2",
        action="VERIFY",
        note="Verified low claim.",
        grounding=_anchor("c.py:2", "verified"),
    )
    store.act_on_claim(
        room_id=r2,
        participant_id="astra-default",
        claim_id="C3",
        action="VERIFY",
        note="Verified mad-max claim.",
        grounding=_anchor("c.py:3", "verified"),
    )

    stats = store.get_model_stats()
    assert stats["rooms_scanned"] == 2
    by_model = {m["model"]: m for m in stats["models"]}
    assert set(by_model) == {"gpt-6.2-astra", "gemini-4-neon", "mad-max"}

    # gpt-6.2-astra consolidated across max (r1) + low (r2) + default (r2) -> 2 distinct rooms (NOT 3!)
    astra = by_model["gpt-6.2-astra"]
    assert astra["rooms_participated"] == 2
    assert astra["reviewed_claims"] == 4  # 2 (max) + 1 (low) + 1 (default)
    assert astra["retracted_claims"] == 1
    assert astra["rejection_rate"] == 25.0  # 1/4 = 25% (properly weighted, NOT average of 50/0/0!)
    assert [e["reasoning_effort"] for e in astra["reasoning_efforts"]] == ["max", "low", "default"]

    efforts = {e["reasoning_effort"]: e for e in astra["reasoning_efforts"]}
    assert efforts["max"]["rooms_participated"] == 1
    assert efforts["max"]["reviewed_claims"] == 2
    assert efforts["max"]["retracted_claims"] == 1
    assert efforts["max"]["rejection_rate"] == 50.0
    assert efforts["max"]["raw_models"] == ["gpt-6.2-astra-max"]

    assert efforts["low"]["rooms_participated"] == 1
    assert efforts["low"]["reviewed_claims"] == 1
    assert efforts["low"]["rejection_rate"] == 0.0

    assert efforts["default"]["rooms_participated"] == 1
    assert efforts["default"]["reviewed_claims"] == 1
    assert efforts["default"]["raw_models"] == ["gpt-6.2-astra"]

    # gemini-4-neon has single effort "xhigh"
    neon = by_model["gemini-4-neon"]
    assert neon["rooms_participated"] == 1
    assert neon["live_repro_groundings"] == 1
    assert len(neon["reasoning_efforts"]) == 1
    assert neon["reasoning_efforts"][0]["reasoning_effort"] == "xhigh"

    # Participant without `model` keeps raw participant_id ("mad-max") untouched
    mad_max = by_model["mad-max"]
    assert mad_max["reviewed_claims"] == 1
    assert mad_max["reasoning_efforts"][0]["reasoning_effort"] == "default"


def test_free_exploration_brief_and_side_channel_translation_overlay(tmp_path: Path) -> None:
    store = DeliberationStore(tmp_path / "rooms.db")
    specs = _participants()[:2]

    # 1) Room with starting hints & default zh-CN side-channel translation enabled
    created = store.create_room(
        title="Cache Invalidation Audit",
        topic="Evaluate write-through invalidation vs versioned keys.",
        participants=specs,
        context_paths=["src/cache.py"],
    )
    room_id = created["room_id"]
    assert created["translation_lang"] == "zh-CN"
    assert created["translator_brief"] is not None
    assert "room_translation_pull" in created["translator_brief"]
    assert "room_translation_push" in created["translator_brief"]
    assert "尽量说人话" in created["translator_brief"]
    assert "translationese" in created["translator_brief"]

    brief_with_hints = store.get_brief(room_id=room_id, participant_id="opus")
    assert "NEVER an exploration boundary" in brief_with_hints["context_paths_note"]
    assert "starting hints ONLY" in brief_with_hints["instruction"]

    # Room without context_paths & translation disabled
    no_tr = store.create_room(
        title="全仓架构审阅",
        topic="评估系统可维护性与演进边界。",
        participants=specs,
        translation_lang="",
    )
    assert no_tr["translator_brief"] is None
    brief_open = store.get_brief(room_id=no_tr["room_id"], participant_id="opus")
    assert "No file paths are restricted" in brief_open["instruction"]

    # 2) Blind commit: opus writes English claim, astra writes native Chinese claim
    store.commit_blind_review(
        room_id=room_id,
        participant_id="opus",
        summary="Race condition found.",
        claims=[
            ClaimInput(
                kind="RISK",
                severity="P0",
                track="correctness",
                title="Stale read repopulates deleted key",
                statement="Concurrent read misses during DB commit can repopulate stale data.",
                grounding=[
                    Grounding(
                        type="code_ref",
                        ref="src/cache.py:42",
                        detail="Unversioned delete followed by concurrent set",
                        tier="static",
                    )
                ],
                mitigation="Use immutable versioned cache keys.",
            )
        ],
    )

    # During blind lock, non-god-mode snapshot must NOT leak hidden blind claim counts
    snap_locked = store.get_viewer_snapshot(room_id=room_id, god_mode=False)
    assert snap_locked["claims_visible"] is False
    assert snap_locked["translation_status"]["pending_count"] == 1  # only room metadata!

    # Native Chinese claim by astra auto-unlocks room and should be skipped as native zh-CN
    store.commit_blind_review(
        room_id=room_id,
        participant_id="astra",
        summary="缓存命中与监控建议",
        claims=[
            ClaimInput(
                kind="RISK",
                severity="P2",
                track="quick_win",
                title="补充 `cache_miss` 指标监控",
                statement="当前 `src/cache.py:10` 未统计缓存穿透率，建议增加计数埋点。",
                grounding=[
                    Grounding(
                        type="code_ref",
                        ref="src/cache.py:10",
                        detail="缺少计数埋点",
                        tier="static",
                    )
                ],
                mitigation="补充 Prometheus 计数指标。",
            )
        ],
    )

    pulled = store.pull_pending_translations(room_id=room_id)
    assert pulled["target_lang"] == "zh-CN"
    assert pulled["status"]["skipped_native_count"] == 1  # C2 already Chinese!
    pending_keys = {(p["entity_type"], p["entity_id"]) for p in pulled["pending"]}
    assert pending_keys == {("room", room_id), ("claim", "C1")}

    seq_before = store.get_room_seq(room_id)
    assert seq_before is not None

    c1_item = next(p for p in pulled["pending"] if p["entity_id"] == "C1")
    room_item = next(p for p in pulled["pending"] if p["entity_type"] == "room")
    saved = store.save_translations(
        room_id=room_id,
        translator_model="gemini-4-neon",
        items=[
            TranslationItemInput(
                entity_type="room",
                entity_id=room_id,
                source_hash=room_item["source_hash"],
                fields={
                    "title": "缓存失效方案审阅",
                    "topic": "评估直写失效与版本化键的取舍。",
                },
            ),
            TranslationItemInput(
                entity_type="claim",
                entity_id="C1",
                source_hash=c1_item["source_hash"],
                fields={
                    "title": "并发读回填已删除的旧缓存键",
                    "statement": "数据库提交期间的并发读未命中可能把旧数据回填进缓存。",
                    "mitigation": "改用不可变的版本化缓存键。",
                    "grounding_details": ["无版本删除后遭遇并发写入"],
                },
            ),
        ],
    )
    assert saved["saved"] == 2
    assert saved["stale_skipped"] == 0

    # rooms.seq MUST NOT change (peer incremental reads unaffected), ONLY translation_seq bumps!
    seq_after = store.get_room_seq(room_id)
    assert seq_after is not None
    assert seq_after[0] == seq_before[0]
    assert seq_after[2] == seq_before[2] + 1

    # Peer agent board MUST still receive unmodified original English text!
    board = store.get_board(room_id=room_id, participant_id="astra")
    c1_board = next(c for c in board["claims"] if c["claim_id"] == "C1")
    assert c1_board["title"] == "Stale read repopulates deleted key"

    # Human viewer snapshot receives matched Chinese overlay!
    snap = store.get_viewer_snapshot(room_id=room_id, god_mode=False)
    assert snap["room_translation"]["title"] == "缓存失效方案审阅"
    c1_snap = next(c for c in snap["claims"] if c["claim_id"] == "C1")
    assert c1_snap["translation"]["title"] == "并发读回填已删除的旧缓存键"
    assert c1_snap["translation"]["translator_model"] == "gemini-4-neon"
    assert snap["translation_status"]["pending_count"] == 0
    assert snap["translation_status"]["translated_count"] == 2

    # 3) REFINE updates C1 mitigation -> source_hash changes -> re-queued & stale push skipped!
    store.act_on_claim(
        room_id=room_id,
        participant_id="opus",
        claim_id="C1",
        action="REFINE",
        note="Clarified TTL bound alongside versioned keys.",
        updated_mitigation="Use immutable versioned cache keys with 15m TTL.",
    )
    stale_res = store.save_translations(
        room_id=room_id,
        translator_model="gemini-4-neon",
        items=[
            TranslationItemInput(
                entity_type="claim",
                entity_id="C1",
                source_hash=c1_item["source_hash"],  # old hash!
                fields={"title": "旧译文不应覆盖"},
            )
        ],
    )
    assert stale_res["saved"] == 0
    assert stale_res["stale_skipped"] == 1

    pulled_after_refine = store.pull_pending_translations(room_id=room_id)
    pending_keys2 = {(p["entity_type"], p["entity_id"]) for p in pulled_after_refine["pending"]}
    assert ("claim", "C1") in pending_keys2
    assert any(et == "action" for et, _ in pending_keys2)
