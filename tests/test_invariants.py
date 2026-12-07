"""Seeded randomized state-machine invariant tests for DeliberationStore & derive_claim_view."""

from __future__ import annotations

import random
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


def _make_claim(rng: random.Random, idx: int) -> ClaimInput:
    kind = rng.choice(["RISK", "ASSUMPTION", "DECISION"])
    severity = rng.choice(["P0", "P1", "P2", "INFO"])
    track = rng.choice(["correctness", "architecture", "quick_win"])
    tier = rng.choice(["static", "mock_test", "live_repro"])
    ref_type = "code_ref" if tier == "static" else rng.choice(["cmd_output", "test_output", "repro"])
    options = (
        [
            DecisionOption(option="Option A", pros="Simple", cons="Limited"),
            DecisionOption(option="Option B", pros="Flexible", cons="Complex"),
        ]
        if kind == "DECISION"
        else []
    )
    return ClaimInput(
        kind=kind,  # type: ignore[arg-type]
        severity=severity,  # type: ignore[arg-type]
        track=track,  # type: ignore[arg-type]
        title=f"Random claim {idx}",
        statement=f"Falsifiable statement for random claim {idx}.",
        grounding=[Grounding(type=ref_type, ref=f"mod_{idx}.py:{idx + 1}", detail=f"proof {idx}", tier=tier)],  # type: ignore[arg-type]
        options=options,
        mitigation=f"Mitigation {idx}" if rng.random() > 0.3 else "",
    )


def _assert_room_invariants(store: DeliberationStore, room_id: str, participant_ids: list[str]) -> None:
    board = store.get_board(room_id=room_id, detail_level="full")
    snap = store.get_viewer_snapshot(room_id=room_id, god_mode=True)
    assert board["locked"] is False
    active_total = board["progress"]["participants_total"]

    all_cids = [c["claim_id"] for c in board["claims"]]
    details_by_id = {
        c["claim_id"]: c
        for c in store.get_claim_details(room_id=room_id, claim_ids=all_cids)["claims"]
    }
    snap_by_id = {c["claim_id"]: c for c in snap["claims"]}

    merge_targets: dict[str, str] = {}

    for b_claim in board["claims"]:
        cid = b_claim["claim_id"]
        d_claim = details_by_id[cid]
        s_claim = snap_by_id[cid]

        # Single source of truth: board, detail, and viewer snapshot agree on derived state.
        assert b_claim["status"] == d_claim["status"] == s_claim["status"]
        assert b_claim["stalemate"] == d_claim["stalemate"] == s_claim["stalemate"]
        assert (
            b_claim["highest_verification_tier"]
            == d_claim["highest_verification_tier"]
            == s_claim["highest_verification_tier"]
        )
        assert b_claim["consensus_ratio"] == d_claim["consensus_ratio"] == s_claim["consensus_ratio"]
        assert b_claim["consensus_tier"] == d_claim["consensus_tier"] == s_claim["consensus_tier"]
        assert b_claim["consensus_support"] == d_claim["consensus_support"] == s_claim["consensus_support"]

        # Consensus bounds: 0 <= support <= N
        assert 0 <= b_claim["consensus_support"] <= active_total
        num_str, den_str = b_claim["consensus_ratio"].split("/")
        assert int(num_str) == b_claim["consensus_support"]
        assert int(den_str) == active_total
        assert int(num_str) <= int(den_str)

        # Author NEVER appears in verifiers or active_challengers
        author_seat = b_claim["author"]["seat"]
        assert not any(v.startswith(author_seat) for v in b_claim["verifiers"])
        assert not any(ch.startswith(author_seat) for ch in b_claim["active_challengers"])

        # Merged and retracted claims never have positive consensus support
        if b_claim["status"] == "merged":
            assert b_claim["merged_into_claim_id"] is not None
            assert b_claim["consensus_support"] == 0
            merge_targets[cid] = b_claim["merged_into_claim_id"]
        else:
            assert b_claim["merged_into_claim_id"] is None

        if b_claim["status"] == "retracted":
            assert b_claim["consensus_support"] == 0

    # Merge graph must be acyclic and target non-merged claims
    for src, dst in merge_targets.items():
        seen = {src}
        cur = dst
        while cur in merge_targets:
            assert cur not in seen, f"Merge cycle detected involving {cur}"
            seen.add(cur)
            cur = merge_targets[cur]


@pytest.mark.parametrize("seed", range(15))
def test_randomized_state_machine_invariants(tmp_path: Path, seed: int) -> None:
    """Exercise random blind/cross-exam/merge/refine/concede/stalemate sequences across 15 seeds."""
    rng = random.Random(seed)
    store = DeliberationStore(tmp_path / f"inv_{seed}.db")
    num_seats = rng.randint(2, 4)
    pids = [f"p{i}" for i in range(num_seats)]
    max_rounds = rng.randint(2, 4)

    created = store.create_room(
        title=f"Invariant Room {seed}",
        topic="Seeded randomized state machine invariant verification.",
        participants=[ParticipantSpec(id=pid, model=f"model-{pid}") for pid in pids],
        max_claim_rounds=max_rounds,
        translation_lang="",
    )
    room_id = created["room_id"]

    # Blind phase: verify hard lock stays sealed until final participant commits.
    claim_seq = 0
    for idx, pid in enumerate(pids):
        n_claims = rng.randint(1, 3)
        claims = []
        for _ in range(n_claims):
            claim_seq += 1
            claims.append(_make_claim(rng, claim_seq))
        res = store.commit_blind_review(
            room_id=room_id,
            participant_id=pid,
            summary=f"Blind summary by {pid}",
            claims=claims,
            score=round(rng.uniform(4.0, 9.0), 1),
        )
        if idx < len(pids) - 1:
            assert res["unlocked"] is False
            for viewer in pids:
                locked_board = store.get_board(room_id=room_id, participant_id=viewer)
                assert locked_board["locked"] is True
                assert "claims" not in locked_board
        else:
            assert res["unlocked"] is True

    _assert_room_invariants(store, room_id, pids)

    # Track claims that become retracted or merged to verify mutation rejection invariants
    terminal_retracted: set[str] = set()
    terminal_merged: set[str] = set()

    for step in range(35):
        board = store.get_board(room_id=room_id, detail_level="full")
        all_claims = board["claims"]
        target_claim = rng.choice(all_claims)
        cid = target_claim["claim_id"]
        actor = rng.choice(pids)
        action = rng.choice(["VERIFY", "CHALLENGE", "REFINE", "CONCEDE", "MARK_TRADEOFF", "MERGE_INTO"])

        kwargs: dict[str, object] = {
            "room_id": room_id,
            "participant_id": actor,
            "claim_id": cid,
            "action": action,
            "note": f"Random step {step} action {action} on {cid}.",
        }
        if action in ("VERIFY", "CHALLENGE"):
            tier = rng.choice(["static", "mock_test", "live_repro"])
            rtype = "code_ref" if tier == "static" else "test_output"
            kwargs["grounding"] = [
                Grounding(type=rtype, ref=f"check_{step}.py:1", detail=f"evidence {step}", tier=tier)  # type: ignore[arg-type]
            ]
            if action == "CHALLENGE":
                kwargs["challenge_reason"] = rng.choice(
                    ["factual_error", "over_engineering", "out_of_scope"]
                )
        elif action == "REFINE":
            kwargs["proposed_severity"] = rng.choice(["P0", "P1", "P2"])
            kwargs["proposed_track"] = rng.choice(["correctness", "architecture", "quick_win"])
        elif action == "CONCEDE":
            detail = store.get_claim_details(room_id=room_id, claim_ids=[cid])["claims"][0]
            challenges = [a["id"] for a in detail["actions"] if a["action"] == "CHALLENGE"]
            if challenges and rng.random() > 0.3:
                kwargs["refuted_by_action_id"] = rng.choice(challenges)
            elif rng.random() > 0.5:
                kwargs["grounding"] = [
                    Grounding(type="code_ref", ref=f"self_{step}.py:2", detail="self-refuted")
                ]
        elif action == "MERGE_INTO":
            other_cids = [c["claim_id"] for c in all_claims if c["claim_id"] != cid]
            if other_cids:
                kwargs["target_claim_id"] = rng.choice(other_cids)

        if cid in terminal_retracted:
            with pytest.raises(DeliberationError) as exc:
                store.act_on_claim(**kwargs)  # type: ignore[arg-type]
            assert exc.value.code in ("CLAIM_ALREADY_RETRACTED", "GROUNDING_REQUIRED")
            continue
        if cid in terminal_merged:
            with pytest.raises(DeliberationError) as exc:
                store.act_on_claim(**kwargs)  # type: ignore[arg-type]
            assert exc.value.code in ("CLAIM_ALREADY_MERGED", "GROUNDING_REQUIRED")
            continue

        try:
            receipt = store.act_on_claim(**kwargs)  # type: ignore[arg-type]
            if receipt["new_status"] == "retracted":
                terminal_retracted.add(cid)
            elif receipt["new_status"] == "merged":
                terminal_merged.add(cid)
        except DeliberationError:
            # Invalid transitions are cleanly rejected by domain rules.
            pass

        _assert_room_invariants(store, room_id, pids)

    # Finalize idempotency invariant
    verdict_1 = store.finalize_room(room_id=room_id, allow_unexamined=True, force=True)
    seq_after_first = store.get_room_seq(room_id)
    verdict_2 = store.finalize_room(room_id=room_id, allow_unexamined=True, force=True)
    seq_after_second = store.get_room_seq(room_id)

    assert verdict_1 == verdict_2
    assert seq_after_first == seq_after_second
    assert verdict_1["phase"] == "finalized"
