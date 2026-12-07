"""Pure claim state machine and single-source-of-truth `derive_claim_view`."""

from __future__ import annotations

import hashlib
import json
import random
import re
import sqlite3
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from typing import Any

from deliberation_mcp.models import (
    TIER_RANK,
    ClaimStatus,
    ConsensusTier,
    VerificationTier,
)

RowLike = sqlite3.Row | Mapping[str, Any]


@dataclass(frozen=True, slots=True)
class ClaimView:
    """Canonical derived view of a single claim computed by ONE pure function."""

    claim_id: str
    author_participant_id: str
    status: ClaimStatus
    stalemate: bool
    highest_verification_tier: VerificationTier
    consensus_support: int
    consensus_ratio: str
    consensus_tier: ConsensusTier
    merged_into_claim_id: str | None
    merged_from_claims: list[str]
    corroborators: list[str]
    active_challengers: list[str]
    active_challenge_reasons: dict[str, str]
    verifiers: list[str]
    tradeoff_voters: list[str]
    peer_reviewers: list[str]
    peer_review_count: int
    independent_blind_convergers: int
    unilateral: bool
    challenger_dispute_turns: dict[str, int]
    grounding: list[dict[str, Any]]
    corroborated_grounding_raw: list[tuple[str, str, list[dict[str, Any]]]]
    options: list[dict[str, Any]]


def seat_label(index: int) -> str:
    if index < 26:
        return f"Seat-{chr(ord('A') + index)}"
    return f"Seat-{index + 1}"


def highest_tier(grounding_lists: Sequence[Sequence[Mapping[str, Any]]]) -> VerificationTier:
    best: VerificationTier = "static"
    best_rank = 0
    for items in grounding_lists:
        for item in items:
            raw = str(item.get("tier") or "static")
            tier: VerificationTier
            if raw == "live_repro":
                tier = "live_repro"
            elif raw == "mock_test":
                tier = "mock_test"
            else:
                tier = "static"
            rank = TIER_RANK[tier]
            if rank > best_rank:
                best = tier
                best_rank = rank
    return best


def resolve_merge_target(claim_id: str, merge_redirect: Mapping[str, str]) -> str:
    """Iteratively resolve a claim's merge redirect chain with cycle protection."""
    cur = claim_id
    visited: set[str] = {cur}
    while cur in merge_redirect:
        nxt = merge_redirect[cur]
        if nxt in visited:
            break
        visited.add(nxt)
        cur = nxt
    return cur


def consensus_metrics(
    *,
    author_id: str,
    status: ClaimStatus,
    verifiers: Sequence[str],
    corroborators: Sequence[str],
    committed_total: int,
    active_participant_ids: set[str] | None = None,
) -> tuple[int, str, ConsensusTier]:
    denom = max(1, committed_total)
    if status in ("retracted", "merged"):
        return 0, f"0/{denom}", "minority"
    supporters = {author_id, *corroborators, *verifiers}
    if active_participant_ids is not None:
        supporters = supporters & active_participant_ids
    count = min(len(supporters), denom)
    ratio = f"{count}/{denom}"
    if count >= denom and denom >= 2:
        tier: ConsensusTier = "unanimous"
    elif count * 2 > denom:
        tier = "majority"
    else:
        tier = "minority"
    return count, ratio, tier


def challenger_dispute_turns(
    author_id: str,
    actions: Sequence[Mapping[str, Any]],
) -> dict[str, int]:
    """Count dispute turns per (claim, challenger) exchange.

    Counts only that challenger's CHALLENGEs plus author REFINEs while that challenger
    is actively challenging — excluding unrelated pre-challenge author REFINEs and
    other seats' challenges.
    """
    turns: dict[str, int] = {}
    active_challengers: set[str] = set()
    for act in actions:
        actor = str(act["actor_participant_id"])
        kind = str(act["action"])
        if actor == author_id:
            if kind == "REFINE":
                for ch in active_challengers:
                    turns[ch] = turns.get(ch, 0) + 1
        else:
            if kind == "CHALLENGE":
                turns[actor] = turns.get(actor, 0) + 1
                active_challengers.add(actor)
            elif kind in ("CONCEDE", "VERIFY", "MARK_TRADEOFF"):
                active_challengers.discard(actor)
    return turns


def active_challenge_reasons(
    author_id: str,
    actions: Sequence[Mapping[str, Any]],
    active_challengers: Sequence[str],
) -> dict[str, str]:
    active_set = set(active_challengers)
    reasons: dict[str, str] = {}
    for act in actions:
        actor = str(act["actor_participant_id"])
        if actor == author_id or actor not in active_set:
            continue
        if str(act["action"]) == "CHALLENGE":
            reasons[actor] = str(act.get("challenge_reason") or "factual_error")
    return reasons


def is_stalemate(
    status: ClaimStatus,
    author_id: str,
    actions: Sequence[Mapping[str, Any]],
    max_claim_rounds: int,
    active_challengers: Sequence[str] | None = None,
) -> bool:
    if status != "contested":
        return False
    turns = challenger_dispute_turns(author_id, actions)
    challengers = active_challengers if active_challengers is not None else list(turns.keys())
    return any(turns.get(ch, 0) >= max_claim_rounds for ch in challengers)


def merge_decision_options(
    existing: Sequence[Mapping[str, Any]],
    incoming: Sequence[Mapping[str, Any]],
    *,
    overwrite_existing: bool = False,
    source_claim_id: str | None = None,
    added_by: str | None = None,
) -> list[dict[str, Any]]:
    """Pool or update structured DECISION options case-insensitively with provenance."""
    merged: list[dict[str, Any]] = [dict(o) for o in existing]
    index_by_key: dict[str, int] = {}
    for idx, opt in enumerate(merged):
        key = re.sub(r"\s+", " ", str(opt.get("option", "")).strip()).lower()
        if key:
            index_by_key[key] = idx

    for raw in incoming:
        label = str(raw.get("option", "")).strip()
        if not label:
            continue
        key = re.sub(r"\s+", " ", label).lower()
        if key in index_by_key:
            if overwrite_existing:
                cur = merged[index_by_key[key]]
                cur["option"] = label
                if "pros" in raw:
                    cur["pros"] = str(raw.get("pros", "")).strip()
                if "cons" in raw:
                    cur["cons"] = str(raw.get("cons", "")).strip()
                if "recommended" in raw:
                    cur["recommended"] = bool(raw.get("recommended", False))
            continue
        entry: dict[str, Any] = {
            "option": label,
            "pros": str(raw.get("pros", "")).strip(),
            "cons": str(raw.get("cons", "")).strip(),
            "recommended": bool(raw.get("recommended", False)),
        }
        src = source_claim_id or (str(raw["from_claim_id"]) if raw.get("from_claim_id") else None)
        if src:
            entry["from_claim_id"] = src
        by = added_by or (str(raw["added_by"]) if raw.get("added_by") else None)
        if by:
            entry["added_by"] = by
        index_by_key[key] = len(merged)
        merged.append(entry)
    return merged


def normalize_option_choice(
    raw_option: str,
    canonical_options: Sequence[Mapping[str, Any]],
) -> tuple[str, bool]:
    cleaned = raw_option.strip()
    if not canonical_options:
        return cleaned, True
    target_key = re.sub(r"\s+", " ", cleaned).lower()
    for opt in canonical_options:
        canon = str(opt.get("option", "")).strip()
        if canon and re.sub(r"\s+", " ", canon).lower() == target_key:
            return canon, True
    return cleaned, False


def parse_stored_decision_vote(raw_value: Any) -> tuple[str, str]:
    """Read either legacy string votes or structured {'option', 'note'} vote records."""
    if isinstance(raw_value, str):
        return raw_value.strip(), ""
    if isinstance(raw_value, dict):
        return str(raw_value.get("option", "")).strip(), str(raw_value.get("note", "")).strip()
    return "", ""


def compute_claim_status(
    author_participant_id: str,
    actions: Sequence[Mapping[str, Any]],
    *,
    merged_into_claim_id: str | None = None,
    corroborator_ids: Sequence[str] | None = None,
    max_claim_rounds: int = 4,
    active_participant_count: int | None = None,
) -> tuple[ClaimStatus, list[str], list[str], list[str], list[str]]:
    """Deterministically compute claim status and active stances from full action log.

    Returns (status, active_challengers, verifiers, tradeoff_voters, peer_reviewers).
    """
    if merged_into_claim_id:
        return "merged", [], [], [], []

    author_conceded = False
    stance_by_actor: dict[str, str] = {}
    tradeoff_actors: set[str] = set()
    peer_reviewers: set[str] = set()
    active_challengers_set: set[str] = set()
    challenger_turns: dict[str, int] = {}
    tradeoff_escalated = False

    for corr in corroborator_ids or ():
        if corr != author_participant_id:
            peer_reviewers.add(corr)
            stance_by_actor[corr] = "VERIFY"

    for act in actions:
        actor = str(act["actor_participant_id"])
        kind = str(act["action"])
        if actor == author_participant_id:
            if kind == "CONCEDE":
                author_conceded = True
            elif kind == "REFINE":
                for ch in active_challengers_set:
                    challenger_turns[ch] = challenger_turns.get(ch, 0) + 1
            elif kind == "MARK_TRADEOFF":
                tradeoff_actors.add(actor)
                if active_challengers_set:
                    tradeoff_escalated = True
            continue

        peer_reviewers.add(actor)
        if kind == "CHALLENGE":
            stance_by_actor[actor] = "CHALLENGE"
            tradeoff_actors.discard(actor)
            active_challengers_set.add(actor)
            challenger_turns[actor] = challenger_turns.get(actor, 0) + 1
            tradeoff_escalated = False
        elif kind == "VERIFY":
            stance_by_actor[actor] = "VERIFY"
            tradeoff_actors.discard(actor)
            active_challengers_set.discard(actor)
        elif kind == "CONCEDE":
            stance_by_actor[actor] = "CONCEDED"
            tradeoff_actors.discard(actor)
            active_challengers_set.discard(actor)
        elif kind == "MARK_TRADEOFF":
            was_stalemate = any(
                challenger_turns.get(ch, 0) >= max_claim_rounds for ch in active_challengers_set
            )
            stance_by_actor[actor] = "TRADEOFF"
            tradeoff_actors.add(actor)
            active_challengers_set.discard(actor)
            if active_challengers_set:
                is_majority = (
                    len(tradeoff_actors) * 2 > active_participant_count
                    if active_participant_count is not None
                    else len(tradeoff_actors) > len(active_challengers_set)
                )
                if was_stalemate or is_majority:
                    tradeoff_escalated = True

    active_challengers = sorted(a for a, s in stance_by_actor.items() if s == "CHALLENGE")
    verifiers = sorted(a for a, s in stance_by_actor.items() if s == "VERIFY")
    tradeoff_voters = sorted(tradeoff_actors)

    if author_conceded:
        status: ClaimStatus = "retracted"
    elif active_challengers and not tradeoff_escalated:
        status = "contested"
    elif tradeoff_voters:
        status = "tradeoff"
    elif verifiers:
        status = "verified"
    else:
        status = "open"

    return status, active_challengers, verifiers, tradeoff_voters, sorted(peer_reviewers)


def _row_keys(row: RowLike) -> set[str]:
    return set(row.keys())


def _parse_json_list(row: RowLike, json_key: str, list_key: str) -> list[dict[str, Any]]:
    keys = _row_keys(row)
    if json_key in keys:
        raw = row[json_key]
        return list(json.loads(raw or "[]"))
    if list_key in keys:
        return [dict(item) for item in row[list_key]]
    return []


def derive_claim_view(
    *,
    claim: RowLike,
    actions: Sequence[Mapping[str, Any]],
    merged_children: Sequence[RowLike],
    active_participant_ids: set[str],
    merge_redirect: Mapping[str, str] | None = None,
    max_claim_rounds: int = 4,
    merged_into_override: str | None = None,
) -> ClaimView:
    """Single pure source of truth deriving all claim status, consensus, tier, and merge views."""
    cid = str(claim["claim_id"])
    author_id = str(claim["author_participant_id"])

    if merged_into_override is not None:
        merged_into: str | None = merged_into_override
    else:
        raw_merged = claim["merged_into_claim_id"]
        if raw_merged is not None:
            merged_into = (
                resolve_merge_target(cid, merge_redirect)
                if merge_redirect is not None
                else str(raw_merged)
            )
        else:
            merged_into = None

    corroborators = sorted(
        {
            str(ch["author_participant_id"])
            for ch in merged_children
            if str(ch["origin_phase"]) == "blind"
            and str(ch["author_participant_id"]) != author_id
        }
    )

    active_total = len(active_participant_ids)
    status, challengers, verifiers, tradeoffs, peer_reviewers = compute_claim_status(
        author_id,
        actions,
        merged_into_claim_id=merged_into,
        corroborator_ids=corroborators,
        max_claim_rounds=max_claim_rounds,
        active_participant_count=active_total,
    )

    turns = challenger_dispute_turns(author_id, actions)
    stalemate = (
        status == "contested" and any(turns.get(ch, 0) >= max_claim_rounds for ch in challengers)
    )
    reasons = active_challenge_reasons(author_id, actions, challengers)

    grounding = _parse_json_list(claim, "grounding_json", "grounding")
    options = _parse_json_list(claim, "options_json", "options")

    corroborated_grounding_raw: list[tuple[str, str, list[dict[str, Any]]]] = [
        (
            str(ch["claim_id"]),
            str(ch["author_participant_id"]),
            _parse_json_list(ch, "grounding_json", "grounding"),
        )
        for ch in merged_children
    ]

    all_grounding_sets: list[list[dict[str, Any]]] = [grounding]
    for _child_id, _child_author, child_grounding in corroborated_grounding_raw:
        all_grounding_sets.append(child_grounding)
    for act in actions:
        if str(act["action"]) == "VERIFY":
            act_grounding = act.get("grounding")
            if isinstance(act_grounding, list):
                all_grounding_sets.append(act_grounding)

    best_tier = highest_tier(all_grounding_sets)
    support_count, ratio, c_tier = consensus_metrics(
        author_id=author_id,
        status=status,
        verifiers=verifiers,
        corroborators=corroborators,
        committed_total=active_total,
        active_participant_ids=active_participant_ids,
    )

    convergers = len(corroborators) + (
        1 if str(claim["origin_phase"]) == "blind" and not merged_into else 0
    )
    unilateral = len(peer_reviewers) == 0 and status not in ("retracted", "merged")

    return ClaimView(
        claim_id=cid,
        author_participant_id=author_id,
        status=status,
        stalemate=stalemate,
        highest_verification_tier=best_tier,
        consensus_support=support_count,
        consensus_ratio=ratio,
        consensus_tier=c_tier,
        merged_into_claim_id=merged_into,
        merged_from_claims=[str(ch["claim_id"]) for ch in merged_children],
        corroborators=corroborators,
        active_challengers=challengers,
        active_challenge_reasons=reasons,
        verifiers=verifiers,
        tradeoff_voters=tradeoffs,
        peer_reviewers=peer_reviewers,
        peer_review_count=len(peer_reviewers),
        independent_blind_convergers=convergers,
        unilateral=unilateral,
        challenger_dispute_turns=turns,
        grounding=grounding,
        corroborated_grounding_raw=corroborated_grounding_raw,
        options=options,
    )


def latin_square_order(
    items: list[dict[str, Any]],
    *,
    room_id: str,
    seat_index: int,
) -> list[dict[str, Any]]:
    """Counterbalance position bias across reviewers via deterministic shuffle + Latin rotation."""
    if len(items) <= 1:
        return list(items)
    ordered = list(items)
    seed_bytes = hashlib.sha256(f"board-order:{room_id}".encode()).digest()
    rng = random.Random(int.from_bytes(seed_bytes[:8], "big"))
    rng.shuffle(ordered)
    shift = seat_index % len(ordered)
    return ordered[shift:] + ordered[:shift]
