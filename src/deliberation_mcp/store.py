"""SQLite WAL-backed commit-reveal ledger, adversarial state machine, stats, and ADR generator.

Protocol guarantees (v0.3):
1. Hard Commit-Reveal + Certified Clean Override: peer claims locked until all commit; empty
   reviews require >=2 concrete clean_attestation anchors.
2. Threat Model & Stalemate Circuit Breaker: rooms declare explicit `threat_model`, `non_goals`,
   and `max_claim_rounds`; `CHALLENGE` supports `over_engineering` / `out_of_scope` reasons, and
   excessive ping-pong disputes auto-trip `stalemate=True` to prevent endless nitpicking loops.
3. Verification Tier Separation: grounding anchors declare `static` | `mock_test` | `live_repro`,
   aggregated per claim as `highest_verification_tier` so static hand-waving never masquerades
   as live reproduction.
4. Double De-Biasing: anonymized Seat-A/B/C + Latin-square per-reviewer ordering.
5. Anti-Over-Concession, Independent Convergence (`MERGE_INTO`), & Zero Dropping:
   authors cannot politely CONCEDE without cited refutation; duplicate blind hits merge instead
   of retracting; finalize enforces P0/P1 peer-review conservation, computes consensus ratios
   (`unanimous`/`majority`/`minority`), Peer-Only vs All-Seat Borda rankings, and cross-room
   per-model empirical quality stats (`get_model_stats`).
"""

from __future__ import annotations

import hashlib
import json
import os
import random
import re
import secrets
import sqlite3
import time
from collections.abc import Iterator, Mapping
from contextlib import contextmanager
from pathlib import Path
from types import ModuleType
from typing import Any

from deliberation_mcp.models import (
    DEFAULT_RUBRICS,
    SEVERITY_ORDER,
    STANCE_GUIDANCE,
    TIER_RANK,
    TRACK_ORDER,
    ActionType,
    BatchActionInput,
    ChallengeReason,
    ClaimInput,
    ClaimStatus,
    ConsensusTier,
    DecisionOption,
    DecisionVoteInput,
    DeliberationError,
    Grounding,
    ParticipantSpec,
    RoomMode,
    RoomPhase,
    Severity,
    SignoffStatus,
    Stance,
    Track,
    TranslationEntityType,
    TranslationItemInput,
    VerificationTier,
)

_fcntl: ModuleType | None
try:
    import fcntl as _fcntl
except ImportError:  # pragma: no cover - Windows / non-POSIX fallback
    _fcntl = None

DEFAULT_DB_PATH = Path.home() / ".deliberation-mcp" / "rooms.db"
FIXED_BORDA_TOP_N = 8

SCHEMA_SQL = """
CREATE TABLE IF NOT EXISTS rooms (
    id TEXT PRIMARY KEY,
    title TEXT NOT NULL,
    topic TEXT NOT NULL,
    mode TEXT NOT NULL,
    context_paths_json TEXT NOT NULL,
    rubric_json TEXT NOT NULL,
    threat_model TEXT NOT NULL DEFAULT '',
    non_goals_json TEXT NOT NULL DEFAULT '[]',
    max_claim_rounds INTEGER NOT NULL DEFAULT 4,
    translation_lang TEXT NOT NULL DEFAULT 'zh-CN',
    translation_seq INTEGER NOT NULL DEFAULT 0,
    anonymous INTEGER NOT NULL,
    phase TEXT NOT NULL,
    max_rounds INTEGER NOT NULL,
    seq INTEGER NOT NULL DEFAULT 0,
    claim_counter INTEGER NOT NULL DEFAULT 0,
    created_at REAL NOT NULL,
    unlocked_at REAL,
    unlocked_seq INTEGER,
    unlock_reason TEXT,
    finalized_at REAL,
    verdict_json TEXT
);

CREATE TABLE IF NOT EXISTS participants (
    room_id TEXT NOT NULL,
    participant_id TEXT NOT NULL,
    seat TEXT NOT NULL,
    role TEXT NOT NULL DEFAULT '',
    stance TEXT NOT NULL DEFAULT 'neutral',
    model TEXT NOT NULL DEFAULT '',
    reasoning_effort TEXT NOT NULL DEFAULT '',
    blind_committed INTEGER NOT NULL DEFAULT 0,
    blind_score REAL,
    blind_summary TEXT,
    clean_attestation_json TEXT NOT NULL DEFAULT '[]',
    blind_committed_at REAL,
    excluded_at REAL,
    cross_exam_done INTEGER NOT NULL DEFAULT 0,
    cross_exam_score REAL,
    cross_exam_summary TEXT,
    cross_exam_priorities_json TEXT,
    cross_exam_priority_ids_json TEXT,
    cross_exam_decision_votes_json TEXT,
    cross_exam_done_at REAL,
    PRIMARY KEY (room_id, participant_id),
    UNIQUE (room_id, seat),
    FOREIGN KEY (room_id) REFERENCES rooms(id) ON DELETE CASCADE
);

CREATE TABLE IF NOT EXISTS claims (
    room_id TEXT NOT NULL,
    claim_id TEXT NOT NULL,
    author_participant_id TEXT NOT NULL,
    kind TEXT NOT NULL,
    severity TEXT NOT NULL,
    original_severity TEXT NOT NULL,
    track TEXT NOT NULL DEFAULT 'architecture',
    original_track TEXT NOT NULL DEFAULT 'architecture',
    effort TEXT NOT NULL DEFAULT 'm',
    confidence REAL NOT NULL DEFAULT 0.8,
    title TEXT NOT NULL,
    statement TEXT NOT NULL,
    grounding_json TEXT NOT NULL,
    options_json TEXT NOT NULL,
    mitigation TEXT NOT NULL DEFAULT '',
    origin_phase TEXT NOT NULL,
    status TEXT NOT NULL,
    merged_into_claim_id TEXT,
    created_seq INTEGER NOT NULL,
    updated_seq INTEGER NOT NULL,
    created_at REAL NOT NULL,
    PRIMARY KEY (room_id, claim_id),
    FOREIGN KEY (room_id) REFERENCES rooms(id) ON DELETE CASCADE
);

CREATE TABLE IF NOT EXISTS actions (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    room_id TEXT NOT NULL,
    claim_id TEXT NOT NULL,
    actor_participant_id TEXT NOT NULL,
    action TEXT NOT NULL,
    challenge_reason TEXT,
    note TEXT NOT NULL,
    grounding_json TEXT NOT NULL,
    refuted_by_action_id INTEGER,
    target_claim_id TEXT,
    confidence REAL,
    proposed_severity TEXT,
    proposed_track TEXT,
    updated_mitigation TEXT,
    idempotency_key TEXT,
    payload_hash TEXT,
    receipt_json TEXT,
    seq INTEGER NOT NULL,
    created_at REAL NOT NULL,
    FOREIGN KEY (room_id, claim_id) REFERENCES claims(room_id, claim_id) ON DELETE CASCADE
);

CREATE TABLE IF NOT EXISTS translations (
    room_id TEXT NOT NULL,
    entity_type TEXT NOT NULL,
    entity_id TEXT NOT NULL,
    target_lang TEXT NOT NULL,
    source_hash TEXT NOT NULL,
    fields_json TEXT NOT NULL,
    translator_model TEXT NOT NULL DEFAULT '',
    updated_at REAL NOT NULL,
    PRIMARY KEY (room_id, entity_type, entity_id, target_lang),
    FOREIGN KEY (room_id) REFERENCES rooms(id) ON DELETE CASCADE
);

CREATE INDEX IF NOT EXISTS idx_claims_room_seq ON claims(room_id, updated_seq);
CREATE INDEX IF NOT EXISTS idx_actions_room_claim ON actions(room_id, claim_id, id);
CREATE INDEX IF NOT EXISTS idx_actions_room_seq ON actions(room_id, seq);
CREATE INDEX IF NOT EXISTS idx_translations_room_lang ON translations(room_id, target_lang);
"""

# Forward-compatible column upgrades for existing local DBs created with earlier schemas.
COLUMN_UPGRADES: list[tuple[str, str, str]] = [
    ("rooms", "threat_model", "TEXT NOT NULL DEFAULT ''"),
    ("rooms", "non_goals_json", "TEXT NOT NULL DEFAULT '[]'"),
    ("rooms", "max_claim_rounds", "INTEGER NOT NULL DEFAULT 4"),
    ("rooms", "translation_lang", "TEXT NOT NULL DEFAULT 'zh-CN'"),
    ("rooms", "translation_seq", "INTEGER NOT NULL DEFAULT 0"),
    ("rooms", "unlocked_seq", "INTEGER"),
    ("participants", "stance", "TEXT NOT NULL DEFAULT 'neutral'"),
    ("participants", "reasoning_effort", "TEXT NOT NULL DEFAULT ''"),
    ("participants", "clean_attestation_json", "TEXT NOT NULL DEFAULT '[]'"),
    ("participants", "excluded_at", "REAL"),
    ("participants", "cross_exam_priority_ids_json", "TEXT"),
    ("participants", "cross_exam_decision_votes_json", "TEXT"),
    ("claims", "confidence", "REAL NOT NULL DEFAULT 0.8"),
    ("claims", "merged_into_claim_id", "TEXT"),
    ("actions", "challenge_reason", "TEXT"),
    ("actions", "target_claim_id", "TEXT"),
    ("actions", "confidence", "REAL"),
    ("actions", "idempotency_key", "TEXT"),
    ("actions", "payload_hash", "TEXT"),
    ("actions", "receipt_json", "TEXT"),
]

POST_UPGRADE_INDEX_SQL: list[str] = [
    (
        "CREATE UNIQUE INDEX IF NOT EXISTS idx_actions_idempotency "
        "ON actions(room_id, actor_participant_id, idempotency_key) "
        "WHERE idempotency_key IS NOT NULL"
    ),
]


def default_db_path() -> Path:
    override = os.environ.get("DELIBERATION_DB_PATH", "").strip()
    if override:
        return Path(override).expanduser()
    return DEFAULT_DB_PATH


def _seat_label(index: int) -> str:
    if index < 26:
        return f"Seat-{chr(ord('A') + index)}"
    return f"Seat-{index + 1}"


REASONING_EFFORT_ORDER: dict[str, int] = {
    "max": 0,
    "xhigh": 1,
    "high": 2,
    "thinking": 3,
    "medium": 4,
    "low": 5,
    "xlow": 6,
    "minimal": 7,
    "none": 8,
    "default": 99,
}

_EFFORT_ALIASES: dict[str, str] = {
    "max": "max",
    "xhigh": "xhigh",
    "x-high": "xhigh",
    "x_high": "xhigh",
    "x high": "xhigh",
    "extra-high": "xhigh",
    "extra_high": "xhigh",
    "extra high": "xhigh",
    "high": "high",
    "thinking": "thinking",
    "extended-thinking": "thinking",
    "extended_thinking": "thinking",
    "extended thinking": "thinking",
    "medium": "medium",
    "med": "medium",
    "low": "low",
    "xlow": "xlow",
    "x-low": "xlow",
    "x_low": "xlow",
    "x low": "xlow",
    "extra-low": "xlow",
    "extra_low": "xlow",
    "extra low": "xlow",
    "minimal": "minimal",
    "min": "minimal",
    "none": "none",
    "off": "none",
    "default": "default",
}

_KEEP_MODEL_SUFFIX_RE = re.compile(
    r"(?:^|/)(?:qwen[\d.]*-max|mistral-medium)$",
    re.IGNORECASE,
)

_BRACKETED_EFFORT_RE = re.compile(
    r"^(?P<base>.+?)\s*[\(\[]\s*(?:(?:reasoning|thinking|effort)\s*[:=]\s*)?"
    r"(?P<effort>extra[\s_-]?high|x[\s_-]?high|xhigh|extra[\s_-]?low|x[\s_-]?low|xlow|"
    r"extended[\s_-]?thinking|thinking|max|high|medium|med|low|minimal|min|none|off|default)"
    r"\s*[\)\]]$",
    re.IGNORECASE,
)

_DELIM_EFFORT_RE = re.compile(
    r"^(?P<base>.+?)[@:/]"
    r"(?P<effort>extra[_-]?high|x[_-]?high|xhigh|extra[_-]?low|x[_-]?low|xlow|"
    r"extended[_-]?thinking|thinking|max|high|medium|med|low|minimal|none|off|default)$",
    re.IGNORECASE,
)

_DASH_EFFORT_RE = re.compile(
    r"^(?P<base>.+?)[-_]"
    r"(?P<effort>extra[-_]?high|x[-_]?high|xhigh|extra[-_]?low|x[-_]?low|xlow|"
    r"extended[-_]?thinking|thinking|max|high|medium|low|minimal|none|default)$",
    re.IGNORECASE,
)


def normalize_reasoning_effort(value: str) -> str:
    """Normalize a reasoning/thinking intensity label to a canonical lowercase token."""
    cleaned = re.sub(r"\s+", " ", value.strip().lower())
    if not cleaned:
        return ""
    return _EFFORT_ALIASES.get(cleaned, cleaned)


def _extract_model_effort_suffix(raw_model: str) -> tuple[str, str]:
    cleaned = raw_model.strip()
    if not cleaned:
        return "", ""
    for pattern in (_BRACKETED_EFFORT_RE, _DELIM_EFFORT_RE):
        match = pattern.match(cleaned)
        if match:
            base = match.group("base").strip()
            effort = normalize_reasoning_effort(match.group("effort"))
            if base and effort:
                return base, effort
    if not _KEEP_MODEL_SUFFIX_RE.search(cleaned):
        match = _DASH_EFFORT_RE.match(cleaned)
        if match:
            base = match.group("base").strip()
            effort = normalize_reasoning_effort(match.group("effort"))
            if base and effort:
                return base, effort
    return cleaned, ""


def split_model_reasoning_effort(raw_model: str, explicit_effort: str = "") -> tuple[str, str]:
    """Split a model identifier and optional explicit effort into `(base_model, effort_key)`.

    Unifies suffix-encoded labels (e.g. `gpt-6.2-astra-max`, `gemini-4-neon-xhigh`,
    `claude-opus-5-5 (high)`) with explicit `reasoning_effort` fields so cross-room stats
    consolidate under the base model ID while retaining per-effort breakdown rows.
    """
    cleaned_model = raw_model.strip()
    explicit_norm = normalize_reasoning_effort(explicit_effort)
    parsed_base, parsed_effort = _extract_model_effort_suffix(cleaned_model)
    if explicit_norm:
        if parsed_effort and parsed_effort == explicit_norm:
            return parsed_base, explicit_norm
        return cleaned_model, explicit_norm
    if parsed_effort:
        return parsed_base, parsed_effort
    return cleaned_model, "default"


def _highest_tier(grounding_lists: list[list[dict[str, Any]]]) -> VerificationTier:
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


def _resolve_merge_target(claim_id: str, merge_redirect: dict[str, str]) -> str:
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


def _consensus_metrics(
    *,
    author_id: str,
    status: ClaimStatus,
    verifiers: list[str],
    corroborators: list[str],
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


def _challenger_dispute_turns(
    author_id: str,
    actions: list[dict[str, Any]],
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


def _active_challenge_reasons(
    author_id: str,
    actions: list[dict[str, Any]],
    active_challengers: list[str],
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


def _is_stalemate(
    status: ClaimStatus,
    author_id: str,
    actions: list[dict[str, Any]],
    max_claim_rounds: int,
    active_challengers: list[str] | None = None,
) -> bool:
    if status != "contested":
        return False
    turns = _challenger_dispute_turns(author_id, actions)
    challengers = active_challengers if active_challengers is not None else list(turns.keys())
    return any(turns.get(ch, 0) >= max_claim_rounds for ch in challengers)


def _merge_decision_options(
    existing: list[dict[str, Any]],
    incoming: list[dict[str, Any]],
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


def _normalize_option_choice(
    raw_option: str,
    canonical_options: list[dict[str, Any]],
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


def _parse_stored_decision_vote(raw_value: Any) -> tuple[str, str]:
    """Read either legacy string votes or structured {'option', 'note'} vote records."""
    if isinstance(raw_value, str):
        return raw_value.strip(), ""
    if isinstance(raw_value, dict):
        return str(raw_value.get("option", "")).strip(), str(raw_value.get("note", "")).strip()
    return "", ""


def compute_claim_status(
    author_participant_id: str,
    actions: list[dict[str, Any]],
    *,
    merged_into_claim_id: str | None = None,
    corroborator_ids: list[str] | None = None,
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


def _latin_square_order(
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


_FENCED_CODE_RE = re.compile(r"```.*?```", re.S)
_INLINE_CODE_RE = re.compile(r"`[^`]+`")
_URL_RE = re.compile(r"https?://\S+")
_PATH_TOKEN_RE = re.compile(r"\b[\w./-]+\.[A-Za-z]{1,6}(?::\d+(?:-\d+)?)?\b")
_CJK_RE = re.compile(r"[\u4e00-\u9fff]")
_LATIN_WORD_RE = re.compile(r"[A-Za-z]{2,}")


def _source_hash(fields: dict[str, Any]) -> str:
    canonical = json.dumps(fields, ensure_ascii=False, sort_keys=True, separators=(",", ":"))
    return hashlib.sha256(canonical.encode("utf-8")).hexdigest()[:16]


def _collect_text_leaves(value: Any, out: list[str]) -> None:
    if isinstance(value, str):
        if value.strip():
            out.append(value)
    elif isinstance(value, list):
        for item in value:
            _collect_text_leaves(item, out)
    elif isinstance(value, dict):
        for item in value.values():
            _collect_text_leaves(item, out)


def _needs_translation(fields: dict[str, Any], target_lang: str) -> bool:
    leaves: list[str] = []
    _collect_text_leaves(fields, leaves)
    raw = " ".join(leaves).strip()
    if not raw:
        return False
    stripped = _FENCED_CODE_RE.sub(" ", raw)
    stripped = _INLINE_CODE_RE.sub(" ", stripped)
    stripped = _URL_RE.sub(" ", stripped)
    stripped = _PATH_TOKEN_RE.sub(" ", stripped)
    if target_lang.lower().startswith("zh"):
        cjk = len(_CJK_RE.findall(stripped))
        latin_words = len(_LATIN_WORD_RE.findall(stripped))
        if latin_words < 3:
            return False
        if cjk >= 4 and (cjk / (cjk + latin_words)) >= 0.45:
            return False
        return True
    return bool(stripped.strip())


def _extract_room_fields(room: sqlite3.Row) -> dict[str, Any]:
    fields: dict[str, Any] = {
        "title": str(room["title"]),
        "topic": str(room["topic"]),
    }
    threat = str(room["threat_model"] or "")
    if threat:
        fields["threat_model"] = threat
    non_goals: list[str] = json.loads(room["non_goals_json"] or "[]")
    if non_goals:
        fields["non_goals"] = non_goals
    return fields


def _extract_claim_fields(row: sqlite3.Row) -> dict[str, Any]:
    fields: dict[str, Any] = {
        "title": str(row["title"]),
        "statement": str(row["statement"]),
    }
    mitigation = str(row["mitigation"] or "")
    if mitigation:
        fields["mitigation"] = mitigation
    options = json.loads(row["options_json"] or "[]")
    if options:
        fields["options"] = [
            {
                "option": str(o.get("option", "")),
                "pros": str(o.get("pros", "")),
                "cons": str(o.get("cons", "")),
            }
            for o in options
        ]
    grounding = json.loads(row["grounding_json"] or "[]")
    if grounding:
        fields["grounding_details"] = [str(g.get("detail", "")) for g in grounding]
    return fields


def _extract_action_fields(row: sqlite3.Row | dict[str, Any]) -> dict[str, Any]:
    return {"note": str(row["note"])}


def _extract_verdict_fields(verdict: dict[str, Any]) -> dict[str, Any]:
    return {"markdown_report": str(verdict.get("markdown_report") or "")}


def _build_translator_brief(room_id: str, target_lang: str) -> str:
    return (
        f"You are an ISOLATED side-channel translator sub-agent for deliberation room `{room_id}` "
        f"(target language: `{target_lang}`).\n"
        "Strict isolation rules:\n"
        "- Do NOT inspect code, do NOT review/judge claims, and do NOT call room_board, "
        "room_commit_blind, or room_act.\n"
        f"- Loop: call `room_translation_pull(room_id='{room_id}', target_lang='{target_lang}', "
        "wait_seconds=20)`.\n"
        "Translation style (speak plain human language / 尽量说人话):\n"
        f"- For each item in `pending`, translate the natural-language prose in `fields` into "
        f"clear, idiomatic, plain `{target_lang}` as if a senior engineer is explaining the point "
        "directly to a teammate — easy to scan, concrete, and free of stiff translationese "
        "(避免翻译腔、长难定语从句和空洞官话).\n"
        "- Prefer short, direct active sentences that state cause, impact, and fix plainly "
        "(直接说清楚什么情况下会出什么问题、怎么改) instead of literal word-for-word calques or "
        "stacked nominalizations.\n"
        "- Stay 100% faithful to the technical meaning: NEVER omit conditions, soften/exaggerate "
        "severity, or invent facts. Preserve code identifiers, file paths, symbol names, CLI "
        "commands, UPPER_SNAKE error codes, JSON keys, and list lengths verbatim; keep widely "
        "used engineering terms natural rather than forcing awkward literal translations.\n"
        f"- Save translations with `room_translation_push(room_id='{room_id}', "
        f"target_lang='{target_lang}', translator_model='<your model id>', items=[...])`, "
        "passing each item's `entity_type`, `entity_id`, `source_hash`, and translated `fields`.\n"
        "- Stop as soon as `room_finalized=true` and `pending=[]` (or after 12 consecutive empty "
        "waits). Reply ONLY with a single-line count (e.g. "
        f"`Translated N items to {target_lang} for {room_id}`) — NEVER quote or summarize any "
        "claim or action text in your reply so the caller's conversation stays completely clean."
    )


class DeliberationStore:
    """Process-safe SQLite WAL store for multi-agent commit-reveal deliberation rooms."""

    def __init__(self, db_path: Path | str | None = None) -> None:
        self.db_path = Path(db_path).expanduser() if db_path is not None else default_db_path()
        self.db_path.parent.mkdir(parents=True, exist_ok=True)
        self._init_schema()

    def _connect(self) -> sqlite3.Connection:
        conn = sqlite3.connect(
            str(self.db_path),
            timeout=10.0,
            isolation_level=None,
            check_same_thread=False,
        )
        conn.row_factory = sqlite3.Row
        conn.execute("PRAGMA busy_timeout=10000;")
        conn.execute("PRAGMA foreign_keys=ON;")
        conn.execute("PRAGMA synchronous=NORMAL;")
        return conn

    @contextmanager
    def _init_lock(self) -> Iterator[None]:
        if _fcntl is None or str(self.db_path) == ":memory:":
            yield
            return
        lock_path = self.db_path.with_name(f"{self.db_path.name}.init.lock")
        with lock_path.open("a+") as lf:
            _fcntl.flock(lf.fileno(), _fcntl.LOCK_EX)
            try:
                yield
            finally:
                _fcntl.flock(lf.fileno(), _fcntl.LOCK_UN)

    @contextmanager
    def _transaction(self, *, write: bool = True) -> Iterator[sqlite3.Connection]:
        conn = self._connect()
        try:
            conn.execute("BEGIN IMMEDIATE" if write else "BEGIN")
            yield conn
            conn.execute("COMMIT")
        except Exception:
            if conn.in_transaction:
                conn.execute("ROLLBACK")
            raise
        finally:
            conn.close()

    def _init_schema(self) -> None:
        statements = [stmt.strip() for stmt in SCHEMA_SQL.split(";") if stmt.strip()]
        max_attempts = 10
        with self._init_lock():
            for attempt in range(1, max_attempts + 1):
                conn: sqlite3.Connection | None = None
                try:
                    conn = sqlite3.connect(
                        str(self.db_path),
                        timeout=10.0,
                        isolation_level=None,
                        check_same_thread=False,
                    )
                    conn.row_factory = sqlite3.Row
                    # Always set busy_timeout BEFORE any write pragma such as journal_mode=WAL.
                    conn.execute("PRAGMA busy_timeout=10000;")
                    if str(self.db_path) != ":memory:":
                        conn.execute("PRAGMA journal_mode=WAL;")
                    conn.execute("PRAGMA foreign_keys=ON;")
                    conn.execute("PRAGMA synchronous=NORMAL;")
                    conn.execute("BEGIN IMMEDIATE")
                    for stmt in statements:
                        conn.execute(stmt)
                    for table, col, ddl in COLUMN_UPGRADES:
                        existing = {
                            str(r["name"])
                            for r in conn.execute(f"PRAGMA table_info({table})").fetchall()
                        }
                        if col not in existing:
                            conn.execute(f"ALTER TABLE {table} ADD COLUMN {col} {ddl}")
                    for idx_stmt in POST_UPGRADE_INDEX_SQL:
                        conn.execute(idx_stmt)
                    conn.execute("COMMIT")
                    return
                except sqlite3.OperationalError as err:
                    if conn is not None and conn.in_transaction:
                        conn.execute("ROLLBACK")
                    msg = str(err).lower()
                    if attempt < max_attempts and ("locked" in msg or "busy" in msg):
                        time.sleep(min(0.5, 0.04 * attempt))
                        continue
                    raise
                except Exception:
                    if conn is not None and conn.in_transaction:
                        conn.execute("ROLLBACK")
                    raise
                finally:
                    if conn is not None:
                        conn.close()

    def _get_room(self, conn: sqlite3.Connection, room_id: str) -> sqlite3.Row:
        row = conn.execute("SELECT * FROM rooms WHERE id = ?", (room_id,)).fetchone()
        if row is None:
            raise DeliberationError("ROOM_NOT_FOUND", f"Room '{room_id}' does not exist.")
        return row

    def _get_participants(self, conn: sqlite3.Connection, room_id: str) -> dict[str, sqlite3.Row]:
        rows = conn.execute(
            "SELECT * FROM participants WHERE room_id = ? ORDER BY seat",
            (room_id,),
        ).fetchall()
        return {str(r["participant_id"]): r for r in rows}

    def _active_participants(
        self, participants: dict[str, sqlite3.Row]
    ) -> dict[str, sqlite3.Row]:
        return {pid: p for pid, p in participants.items() if p["excluded_at"] is None}

    def _require_participant(
        self,
        participants: dict[str, sqlite3.Row],
        participant_id: str,
        room_id: str,
    ) -> sqlite3.Row:
        row = participants.get(participant_id)
        if row is None:
            raise DeliberationError(
                "UNKNOWN_PARTICIPANT",
                f"Participant '{participant_id}' is not registered in room '{room_id}'.",
            )
        return row

    def _require_active_participant(
        self,
        participants: dict[str, sqlite3.Row],
        participant_id: str,
        room_id: str,
    ) -> sqlite3.Row:
        row = self._require_participant(participants, participant_id, room_id)
        if row["excluded_at"] is not None:
            raise DeliberationError(
                "PARTICIPANT_SKIPPED_ON_UNLOCK",
                f"Participant '{participant_id}' did not commit before early unlock and was "
                f"excluded from mutating room '{room_id}'.",
            )
        return row

    def _display_actor(
        self,
        room: sqlite3.Row,
        participants: dict[str, sqlite3.Row],
        actor_id: str,
        viewer_id: str | None = None,
        *,
        force_reveal: bool = False,
    ) -> dict[str, Any]:
        part = participants[actor_id]
        revealed = (
            force_reveal or (not bool(room["anonymous"])) or str(room["phase"]) == "finalized"
        )
        info: dict[str, Any] = {
            "seat": str(part["seat"]),
            "is_self": viewer_id is not None and actor_id == viewer_id,
        }
        if revealed:
            info["participant_id"] = str(part["participant_id"])
            if part["model"]:
                info["model"] = str(part["model"])
            if part["reasoning_effort"]:
                info["reasoning_effort"] = str(part["reasoning_effort"])
            if part["role"]:
                info["role"] = str(part["role"])
            if part["stance"] and str(part["stance"]) != "neutral":
                info["stance"] = str(part["stance"])
        elif viewer_id == actor_id:
            if part["role"]:
                info["role"] = str(part["role"])
            if part["stance"] and str(part["stance"]) != "neutral":
                info["stance"] = str(part["stance"])
        return info

    def _display_actor_label(
        self,
        room: sqlite3.Row,
        participants: dict[str, sqlite3.Row],
        actor_id: str,
        *,
        force_reveal: bool = False,
    ) -> str:
        part = participants[actor_id]
        revealed = (
            force_reveal or (not bool(room["anonymous"])) or str(room["phase"]) == "finalized"
        )
        if revealed:
            if part["model"] and part["reasoning_effort"]:
                model = f" ({part['model']} · {part['reasoning_effort']})"
            elif part["model"]:
                model = f" ({part['model']})"
            elif part["reasoning_effort"]:
                model = f" ({part['reasoning_effort']})"
            else:
                model = ""
            return f"{part['seat']} [{part['participant_id']}{model}]"
        return str(part["seat"])

    def _load_claim_actions(
        self, conn: sqlite3.Connection, room_id: str, claim_id: str | None = None
    ) -> dict[str, list[dict[str, Any]]]:
        if claim_id is not None:
            rows = conn.execute(
                "SELECT * FROM actions WHERE room_id = ? AND claim_id = ? ORDER BY id",
                (room_id, claim_id),
            ).fetchall()
        else:
            rows = conn.execute(
                "SELECT * FROM actions WHERE room_id = ? ORDER BY id",
                (room_id,),
            ).fetchall()
        grouped: dict[str, list[dict[str, Any]]] = {}
        for row in rows:
            item = dict(row)
            item["grounding"] = json.loads(item.pop("grounding_json"))
            grouped.setdefault(str(row["claim_id"]), []).append(item)
        return grouped

    def _load_merges_by_target(
        self, conn: sqlite3.Connection, room_id: str
    ) -> dict[str, list[sqlite3.Row]]:
        rows = conn.execute(
            """
            SELECT * FROM claims
            WHERE room_id = ? AND merged_into_claim_id IS NOT NULL
            ORDER BY created_seq
            """,
            (room_id,),
        ).fetchall()
        redirect = {str(r["claim_id"]): str(r["merged_into_claim_id"]) for r in rows}
        grouped: dict[str, list[sqlite3.Row]] = {}
        for row in rows:
            canon = _resolve_merge_target(str(row["claim_id"]), redirect)
            grouped.setdefault(canon, []).append(row)
        return grouped

    def create_room(
        self,
        *,
        title: str,
        topic: str,
        participants: list[ParticipantSpec],
        mode: RoomMode = "design_signoff",
        context_paths: list[str] | None = None,
        threat_model: str = "",
        non_goals: list[str] | None = None,
        max_claim_rounds: int = 4,
        translation_lang: str = "zh-CN",
        anonymous: bool = True,
        rubric: list[str] | None = None,
        max_rounds: int = 2,
    ) -> dict[str, Any]:
        clean_title = title.strip()
        clean_topic = topic.strip()
        if not clean_title:
            raise DeliberationError("INVALID_INPUT", "title must not be empty.")
        if not clean_topic:
            raise DeliberationError("INVALID_INPUT", "topic must not be empty.")
        if len(participants) < 2:
            raise DeliberationError(
                "INSUFFICIENT_PARTICIPANTS",
                "At least 2 participants are required for adversarial deliberation.",
            )
        seen_ids: set[str] = set()
        for spec in participants:
            if spec.id in seen_ids:
                raise DeliberationError(
                    "DUPLICATE_PARTICIPANT",
                    f"Duplicate participant id '{spec.id}'.",
                )
            seen_ids.add(spec.id)
        if max_rounds < 1 or max_rounds > 5:
            raise DeliberationError("INVALID_INPUT", "max_rounds must be between 1 and 5.")
        if max_claim_rounds < 2 or max_claim_rounds > 10:
            raise DeliberationError("INVALID_INPUT", "max_claim_rounds must be between 2 and 10.")

        cleaned_paths = [p.strip() for p in (context_paths or []) if p.strip()]
        cleaned_non_goals = [g.strip() for g in (non_goals or []) if g.strip()]
        cleaned_threat = threat_model.strip()
        cleaned_lang = translation_lang.strip()
        effective_rubric = (
            [r.strip() for r in rubric if r.strip()]
            if rubric is not None
            else list(DEFAULT_RUBRICS[mode])
        )
        if not effective_rubric:
            effective_rubric = list(DEFAULT_RUBRICS[mode])

        room_id = f"rm_{secrets.token_hex(6)}"
        now = time.time()

        ordered = list(participants)
        if anonymous:
            random.SystemRandom().shuffle(ordered)
        seat_assignments = [(spec, _seat_label(idx)) for idx, spec in enumerate(ordered)]

        with self._transaction(write=True) as conn:
            conn.execute(
                """
                INSERT INTO rooms (
                    id, title, topic, mode, context_paths_json, rubric_json,
                    threat_model, non_goals_json, max_claim_rounds,
                    translation_lang, translation_seq,
                    anonymous, phase, max_rounds, seq, claim_counter, created_at
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, 0, ?, 'blind', ?, 0, 0, ?)
                """,
                (
                    room_id,
                    clean_title,
                    clean_topic,
                    mode,
                    json.dumps(cleaned_paths, ensure_ascii=False),
                    json.dumps(effective_rubric, ensure_ascii=False),
                    cleaned_threat,
                    json.dumps(cleaned_non_goals, ensure_ascii=False),
                    max_claim_rounds,
                    cleaned_lang,
                    1 if anonymous else 0,
                    max_rounds,
                    now,
                ),
            )
            for spec, seat in seat_assignments:
                conn.execute(
                    """
                    INSERT INTO participants (
                        room_id, participant_id, seat, role, stance, model, reasoning_effort
                    ) VALUES (?, ?, ?, ?, ?, ?, ?)
                    """,
                    (
                        room_id,
                        spec.id,
                        seat,
                        spec.role,
                        spec.stance,
                        spec.model,
                        spec.reasoning_effort,
                    ),
                )

        translator_brief = _build_translator_brief(room_id, cleaned_lang) if cleaned_lang else None
        return {
            "room_id": room_id,
            "title": clean_title,
            "mode": mode,
            "phase": "blind",
            "anonymous": anonymous,
            "max_rounds": max_rounds,
            "max_claim_rounds": max_claim_rounds,
            "translation_lang": cleaned_lang,
            "threat_model": cleaned_threat,
            "non_goals": cleaned_non_goals,
            "rubric": effective_rubric,
            "context_paths": cleaned_paths,
            "participants": [
                {
                    "participant_id": spec.id,
                    "seat": seat,
                    "role": spec.role,
                    "stance": spec.stance,
                    "model": spec.model,
                    "reasoning_effort": spec.reasoning_effort,
                }
                for spec, seat in sorted(seat_assignments, key=lambda x: x[1])
            ],
            "translator_brief": translator_brief,
            "next_step": (
                "1) Share `board_url` with the human if present. "
                "2) Optional side-channel translation: inject ONE isolated translator sub-agent "
                "using YOUR OWN current model ID (no parent history, low effort) with "
                "`translator_brief` so English entries translate live into the Web UI without "
                "polluting any reviewer or this conversation. "
                "3) Dispatch each participant independently with minimal neutral instructions "
                "(ONLY room_id + participant_id; do NOT leak your own summaries/hypotheses, "
                "seat mappings, or restrict file paths). Let each agent explore freely."
            ),
        }

    def list_rooms(self, *, limit: int = 20) -> list[dict[str, Any]]:
        clamped = max(1, min(limit, 100))
        with self._transaction(write=False) as conn:
            rows = conn.execute(
                "SELECT * FROM rooms ORDER BY created_at DESC LIMIT ?",
                (clamped,),
            ).fetchall()
            results: list[dict[str, Any]] = []
            for room in rows:
                counts = conn.execute(
                    """
                    SELECT
                        SUM(CASE WHEN excluded_at IS NULL THEN 1 ELSE 0 END) AS active_total,
                        SUM(CASE WHEN excluded_at IS NULL THEN blind_committed ELSE 0 END) AS blind_done,
                        SUM(CASE WHEN excluded_at IS NULL THEN cross_exam_done ELSE 0 END) AS exam_done
                    FROM participants WHERE room_id = ?
                    """,
                    (room["id"],),
                ).fetchone()
                claim_cnt = conn.execute(
                    "SELECT COUNT(*) AS cnt FROM claims WHERE room_id = ?",
                    (room["id"],),
                ).fetchone()
                verdict = json.loads(room["verdict_json"]) if room["verdict_json"] else None
                results.append(
                    {
                        "room_id": str(room["id"]),
                        "title": str(room["title"]),
                        "mode": str(room["mode"]),
                        "phase": str(room["phase"]),
                        "anonymous": bool(room["anonymous"]),
                        "seq": int(room["seq"]),
                        "participants_total": int(counts["active_total"] or 0),
                        "blind_committed": int(counts["blind_done"] or 0),
                        "cross_exam_done": int(counts["exam_done"] or 0),
                        "claim_count": int(claim_cnt["cnt"]),
                        "signoff_status": verdict["signoff_status"] if verdict else None,
                        "created_at": float(room["created_at"]),
                    }
                )
            return results

    def get_room_seq(self, room_id: str) -> tuple[int, str, int] | None:
        """Ultra-lightweight poll helper used by the SSE viewer loop."""
        with self._transaction(write=False) as conn:
            row = conn.execute(
                "SELECT seq, phase, translation_seq FROM rooms WHERE id = ?",
                (room_id,),
            ).fetchone()
            if row is None:
                return None
            return int(row["seq"]), str(row["phase"]), int(row["translation_seq"] or 0)

    def get_brief(self, *, room_id: str, participant_id: str) -> dict[str, Any]:
        with self._transaction(write=False) as conn:
            room = self._get_room(conn, room_id)
            participants = self._get_participants(conn, room_id)
            me = self._require_participant(participants, participant_id, room_id)

            active = self._active_participants(participants)
            excluded_count = len(participants) - len(active)
            total = len(active)
            committed = sum(int(p["blind_committed"]) for p in active.values())
            exam_done = sum(int(p["cross_exam_done"]) for p in active.values())
            me_excluded = me["excluded_at"] is not None
            phase = str(room["phase"])
            stance: Stance = str(me["stance"])  # type: ignore[assignment]
            stance_note = STANCE_GUIDANCE.get(stance, STANCE_GUIDANCE["neutral"])
            threat_model = str(room["threat_model"] or "")
            non_goals: list[str] = json.loads(room["non_goals_json"] or "[]")
            max_claim_rounds = int(room["max_claim_rounds"] or 4)
            context_paths: list[str] = json.loads(room["context_paths_json"])

            scope_guard = ""
            if threat_model or non_goals:
                scope_guard = (
                    " SCOPE FENCE (respect strictly to avoid over-engineering): "
                    + (f"threat_model='{threat_model}'. " if threat_model else "")
                    + (f"non_goals={non_goals}. " if non_goals else "")
                )

            if context_paths:
                exploration_guard = (
                    " EXPLORATION FREEDOM: `context_paths` are optional starting hints ONLY — "
                    "NEVER an exploration boundary. Freely search and inspect callers, callees, "
                    "configs, migrations, tests, and runtime paths across the entire repository. "
                    "Treat `rubric` as a baseline, not a ceiling. "
                )
            else:
                exploration_guard = (
                    " EXPLORATION FREEDOM: No file paths are restricted — explore the entire "
                    "repository freely and follow evidence wherever it leads. Treat `rubric` as "
                    "a baseline, not a ceiling. "
                )

            if me_excluded:
                instruction = (
                    "You did not commit before early unlock and were excluded from this room. "
                    "You may inspect read-only status, but mutating actions are blocked."
                )
            elif phase == "blind":
                if int(me["blind_committed"]):
                    instruction = (
                        "Your blind review is committed. The board remains LOCKED until all "
                        f"{total} participants commit ({committed}/{total} done). Stop here and "
                        "wait for the orchestrator to start the cross-examination round."
                    )
                else:
                    instruction = (
                        f"PHASE 1 (BLIND COMMIT): {stance_note}{scope_guard}{exploration_guard}"
                        "Investigate independently using your own tools (inspect code, run "
                        "commands/repros, trace failure paths). Tag each grounding anchor with "
                        "honest `tier` ('static' | 'mock_test' | 'live_repro'), calibrated "
                        "`confidence` [0.0-1.0], and `track` (correctness / architecture / "
                        "quick_win). If the target truly has zero material issues, pass claims=[] "
                        "with >=2 grounded clean_attestation checks (Certified Clean Override). "
                        "Call room_commit_blind(...) and end your turn."
                    )
            elif phase == "cross_exam":
                if int(me["cross_exam_done"]):
                    instruction = (
                        "You have already marked cross-examination complete. If new challenges "
                        "target your claims, you may still respond via room_act(...)."
                    )
                else:
                    instruction = (
                        f"PHASE 2 (ADVERSARIAL CROSS-EXAM): {stance_note}{scope_guard}"
                        f"{exploration_guard}"
                        "Call room_board(room_id, participant_id) and room_claim_detail(...) to "
                        "inspect ALL peer claims — especially P0/P1 and unexamined claims. "
                        "RULES: (1) Only CONCEDE your own claim if counter-evidence disproves "
                        "the FACT; if the fact stands and only priority/track shifts, use REFINE! "
                        "(2) Every CHALLENGE/VERIFY requires fresh grounding with honest `tier`. "
                        "(3) Use CHALLENGE with challenge_reason='over_engineering' or "
                        "'out_of_scope' to push back on defensive bloat outside threat_model. "
                        f"(4) Claims hitting {max_claim_rounds} dispute turns auto-trip STALEMATE "
                        "for human arbitration — never nitpick in circles. (5) Merge duplicate "
                        "blind claims via MERGE_INTO. Submit efficiently with room_act_batch, "
                        "then call room_complete_cross_exam(..., priority_claim_ids=[...], "
                        "decision_votes={...})."
                    )
            else:
                instruction = (
                    "This room is finalized. You may read the board or finalized report, "
                    "but no further mutations are allowed."
                )

            return {
                "room_id": str(room["id"]),
                "title": str(room["title"]),
                "mode": str(room["mode"]),
                "phase": phase,
                "topic": str(room["topic"]),
                "threat_model": threat_model,
                "non_goals": non_goals,
                "max_claim_rounds": max_claim_rounds,
                "context_paths": context_paths,
                "context_paths_note": (
                    "Optional starting hints only — NEVER an exploration boundary; freely "
                    "explore callers, callees, configs, schemas, tests, and runtime paths "
                    "across the entire repository."
                ),
                "rubric": json.loads(room["rubric_json"]),
                "your_seat": str(me["seat"]),
                "your_role": str(me["role"]),
                "your_stance": stance,
                "your_blind_committed": bool(me["blind_committed"]),
                "your_cross_exam_done": bool(me["cross_exam_done"]),
                "your_excluded": me_excluded,
                "progress": {
                    "participants_total": total,
                    "blind_committed": committed,
                    "cross_exam_done": exam_done,
                    "excluded_participants": excluded_count,
                },
                "instruction": instruction,
            }

    def commit_blind_review(
        self,
        *,
        room_id: str,
        participant_id: str,
        summary: str,
        claims: list[ClaimInput],
        score: float | None = None,
        clean_attestation: list[Grounding] | None = None,
    ) -> dict[str, Any]:
        clean_summary = summary.strip()
        if len(clean_summary) < 5:
            raise DeliberationError("INVALID_INPUT", "summary must be at least 5 characters.")
        attestations = clean_attestation or []
        if not claims and len(attestations) < 2:
            raise DeliberationError(
                "EMPTY_CLAIMS_OR_ATTESTATION",
                "Provide at least one grounded claim, OR (Certified Clean Override) pass "
                "claims=[] with at least 2 concrete clean_attestation anchors proving what "
                "failure modes/invariants you verified as safe.",
            )
        if score is not None and not (0.0 <= score <= 10.0):
            raise DeliberationError("INVALID_SCORE", "score must be between 0 and 10.")

        now = time.time()
        with self._transaction(write=True) as conn:
            room = self._get_room(conn, room_id)
            if str(room["phase"]) != "blind":
                raise DeliberationError(
                    "PHASE_MISMATCH",
                    f"Cannot commit blind review while room is in phase '{room['phase']}'.",
                )
            participants = self._get_participants(conn, room_id)
            me = self._require_participant(participants, participant_id, room_id)
            if int(me["blind_committed"]):
                raise DeliberationError(
                    "ALREADY_COMMITTED",
                    f"Participant '{participant_id}' has already committed a blind review.",
                )

            seq = int(room["seq"])
            claim_counter = int(room["claim_counter"])
            assigned_ids: list[str] = []

            for claim in claims:
                seq += 1
                claim_counter += 1
                cid = f"C{claim_counter}"
                assigned_ids.append(cid)
                conn.execute(
                    """
                    INSERT INTO claims (
                        room_id, claim_id, author_participant_id, kind, severity,
                        original_severity, track, original_track, effort, confidence,
                        title, statement, grounding_json, options_json, mitigation,
                        origin_phase, status, created_seq, updated_seq, created_at
                    ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, 'blind', 'open', ?, ?, ?)
                    """,
                    (
                        room_id,
                        cid,
                        participant_id,
                        claim.kind,
                        claim.severity,
                        claim.severity,
                        claim.track,
                        claim.track,
                        claim.effort,
                        claim.confidence,
                        claim.title,
                        claim.statement,
                        json.dumps([g.model_dump() for g in claim.grounding], ensure_ascii=False),
                        json.dumps([o.model_dump() for o in claim.options], ensure_ascii=False),
                        claim.mitigation,
                        seq,
                        seq,
                        now,
                    ),
                )

            # Bump seq even on empty clean attestation so SSE viewers update immediately.
            if not claims:
                seq += 1

            conn.execute(
                """
                UPDATE participants
                SET blind_committed = 1,
                    blind_score = ?,
                    blind_summary = ?,
                    clean_attestation_json = ?,
                    blind_committed_at = ?
                WHERE room_id = ? AND participant_id = ?
                """,
                (
                    score,
                    clean_summary,
                    json.dumps([g.model_dump() for g in attestations], ensure_ascii=False),
                    now,
                    room_id,
                    participant_id,
                ),
            )

            committed_count = sum(int(p["blind_committed"]) for p in participants.values()) + 1
            total_count = len(participants)
            unlocked = committed_count >= total_count
            new_phase: RoomPhase = "cross_exam" if unlocked else "blind"

            conn.execute(
                """
                UPDATE rooms
                SET seq = ?, claim_counter = ?, phase = ?,
                    unlocked_at = CASE WHEN ? THEN ? ELSE unlocked_at END,
                    unlocked_seq = CASE WHEN ? THEN ? ELSE unlocked_seq END
                WHERE id = ?
                """,
                (
                    seq,
                    claim_counter,
                    new_phase,
                    1 if unlocked else 0,
                    now,
                    1 if unlocked else 0,
                    seq,
                    room_id,
                ),
            )

        return {
            "room_id": room_id,
            "your_seat": str(me["seat"]),
            "committed_claims": assigned_ids,
            "certified_clean": not assigned_ids,
            "phase": new_phase,
            "unlocked": unlocked,
            "progress": {
                "blind_committed": committed_count,
                "participants_total": total_count,
                "pending_count": total_count - committed_count,
            },
            "next_step": (
                "All participants committed — room is now UNLOCKED for cross-examination."
                if unlocked
                else "Blind commit recorded. Board remains LOCKED until remaining participants commit."
            ),
        }

    def force_unlock(self, *, room_id: str, reason: str) -> dict[str, Any]:
        clean_reason = reason.strip()
        if len(clean_reason) < 3:
            raise DeliberationError("INVALID_INPUT", "Unlock reason must be provided.")
        now = time.time()
        with self._transaction(write=True) as conn:
            room = self._get_room(conn, room_id)
            if str(room["phase"]) != "blind":
                raise DeliberationError(
                    "PHASE_MISMATCH",
                    f"Room is already in phase '{room['phase']}'.",
                )
            participants = self._get_participants(conn, room_id)
            committed = [p for p in participants.values() if int(p["blind_committed"])]
            if not committed:
                raise DeliberationError(
                    "NO_BLIND_COMMITS",
                    "Cannot unlock a room before at least one participant has committed.",
                )
            seq = int(room["seq"]) + 1
            conn.execute(
                """
                UPDATE rooms
                SET phase = 'cross_exam', seq = ?, unlocked_at = ?, unlocked_seq = ?, unlock_reason = ?
                WHERE id = ?
                """,
                (seq, now, seq, clean_reason, room_id),
            )
            conn.execute(
                """
                UPDATE participants
                SET excluded_at = ?
                WHERE room_id = ? AND blind_committed = 0 AND excluded_at IS NULL
                """,
                (now, room_id),
            )
            pending = [
                str(p["participant_id"])
                for p in participants.values()
                if not int(p["blind_committed"])
            ]
        return {
            "room_id": room_id,
            "phase": "cross_exam",
            "committed_count": len(committed),
            "skipped_participants": pending,
            "unlock_reason": clean_reason,
        }

    def get_board(
        self,
        *,
        room_id: str,
        participant_id: str | None = None,
        since_seq: int = 0,
        status_filter: list[ClaimStatus] | None = None,
    ) -> dict[str, Any]:
        with self._transaction(write=False) as conn:
            room = self._get_room(conn, room_id)
            participants = self._get_participants(conn, room_id)
            viewer_seat_index: int | None = None
            if participant_id is not None:
                self._require_participant(participants, participant_id, room_id)
                ordered_ids = [str(p["participant_id"]) for p in participants.values()]
                viewer_seat_index = ordered_ids.index(participant_id)

            phase = str(room["phase"])
            active_participants = self._active_participants(participants)
            active_ids = set(active_participants.keys())
            total = len(active_participants)
            excluded_count = len(participants) - total
            committed = sum(int(p["blind_committed"]) for p in active_participants.values())
            max_claim_rounds = int(room["max_claim_rounds"] or 4)

            if phase == "blind":
                return {
                    "room_id": room_id,
                    "title": str(room["title"]),
                    "mode": str(room["mode"]),
                    "phase": "blind",
                    "locked": True,
                    "seq": int(room["seq"]),
                    "progress": {
                        "blind_committed": committed,
                        "participants_total": total,
                        "pending_count": total - committed,
                    },
                    "message": (
                        "LOCKED: Blind review is still in progress. Peer claims are sealed until "
                        "all participants commit (or the orchestrator calls room_unlock)."
                    ),
                }

            unlocked_seq = int(room["unlocked_seq"] or 0)
            cursor_reset = bool(0 < since_seq < unlocked_seq)
            effective_since_seq = 0 if cursor_reset else since_seq

            actions_by_claim = self._load_claim_actions(conn, room_id)
            merges_by_target = self._load_merges_by_target(conn, room_id)
            claim_rows = conn.execute(
                "SELECT * FROM claims WHERE room_id = ? ORDER BY created_seq",
                (room_id,),
            ).fetchall()

            allowed_statuses = set(status_filter) if status_filter else None
            claims_out: list[dict[str, Any]] = []
            unexamined_for_viewer: list[str] = []

            for row in claim_rows:
                cid = str(row["claim_id"])
                author_id = str(row["author_participant_id"])
                merged_into = row["merged_into_claim_id"]
                merged_children = merges_by_target.get(cid, [])
                corroborators = sorted(
                    {
                        str(ch["author_participant_id"])
                        for ch in merged_children
                        if str(ch["origin_phase"]) == "blind"
                        and str(ch["author_participant_id"]) != author_id
                    }
                )
                acts = actions_by_claim.get(cid, [])
                status, challengers, verifiers, tradeoffs, peer_reviewers = compute_claim_status(
                    author_id,
                    acts,
                    merged_into_claim_id=str(merged_into) if merged_into else None,
                    corroborator_ids=corroborators,
                    max_claim_rounds=max_claim_rounds,
                    active_participant_count=total,
                )
                if (
                    participant_id is not None
                    and author_id != participant_id
                    and participant_id not in peer_reviewers
                    and status not in ("retracted", "merged")
                ):
                    unexamined_for_viewer.append(cid)

                if int(row["updated_seq"]) <= effective_since_seq:
                    continue
                if allowed_statuses is not None and status not in allowed_statuses:
                    continue
                grounding = json.loads(row["grounding_json"])
                all_grounding_sets: list[list[dict[str, Any]]] = [grounding]
                for ch in merged_children:
                    all_grounding_sets.append(json.loads(ch["grounding_json"]))
                for a in acts:
                    if str(a["action"]) == "VERIFY":
                        all_grounding_sets.append(a["grounding"])
                highest_tier = _highest_tier(all_grounding_sets)
                support_count, consensus_ratio, consensus_tier = _consensus_metrics(
                    author_id=author_id,
                    status=status,
                    verifiers=verifiers,
                    corroborators=corroborators,
                    committed_total=total,
                    active_participant_ids=active_ids,
                )
                stalemate = _is_stalemate(status, author_id, acts, max_claim_rounds, challengers)

                claims_out.append(
                    {
                        "claim_id": cid,
                        "kind": str(row["kind"]),
                        "severity": str(row["severity"]),
                        "original_severity": str(row["original_severity"]),
                        "track": str(row["track"]),
                        "effort": str(row["effort"]),
                        "confidence": float(row["confidence"]),
                        "highest_verification_tier": highest_tier,
                        "consensus_support": support_count,
                        "consensus_ratio": consensus_ratio,
                        "consensus_tier": consensus_tier,
                        "status": status,
                        "stalemate": stalemate,
                        "merged_into_claim_id": str(merged_into) if merged_into else None,
                        "merged_from_claims": [str(ch["claim_id"]) for ch in merged_children],
                        "independent_blind_convergers": len(corroborators)
                        + (1 if str(row["origin_phase"]) == "blind" and not merged_into else 0),
                        "title": str(row["title"]),
                        "statement": str(row["statement"]),
                        "author": self._display_actor(
                            room, participants, author_id, participant_id
                        ),
                        "grounding_refs": [
                            f"{g['type']}[{g.get('tier', 'static')}]:{g['ref']}" for g in grounding
                        ],
                        "has_options": bool(json.loads(row["options_json"])),
                        "mitigation": str(row["mitigation"]),
                        "origin_phase": str(row["origin_phase"]),
                        "active_challengers": [
                            self._display_actor_label(room, participants, a) for a in challengers
                        ],
                        "verifiers": [
                            self._display_actor_label(room, participants, a) for a in verifiers
                        ],
                        "tradeoff_voters": [
                            self._display_actor_label(room, participants, a) for a in tradeoffs
                        ],
                        "peer_review_count": len(peer_reviewers),
                        "action_count": len(acts),
                        "updated_seq": int(row["updated_seq"]),
                    }
                )

            order_randomized = False
            if phase == "cross_exam" and viewer_seat_index is not None:
                claims_out = _latin_square_order(
                    claims_out,
                    room_id=room_id,
                    seat_index=viewer_seat_index,
                )
                order_randomized = len(claims_out) > 1
            else:
                claims_out.sort(
                    key=lambda c: (
                        0
                        if c["status"] == "contested"
                        else (1 if c["peer_review_count"] == 0 else 2),
                        SEVERITY_ORDER.get(c["severity"], 9),
                        TRACK_ORDER.get(c["track"], 9),
                        c["claim_id"],
                    )
                )

            seat_summaries: list[dict[str, Any]] = []
            for part in participants.values():
                if not int(part["blind_committed"]):
                    continue
                attestations = json.loads(part["clean_attestation_json"] or "[]")
                entry: dict[str, Any] = {
                    "actor": self._display_actor(
                        room, participants, str(part["participant_id"]), participant_id
                    ),
                    "blind_score": part["blind_score"],
                    "blind_summary": part["blind_summary"],
                    "certified_clean": bool(attestations),
                    "cross_exam_done": bool(part["cross_exam_done"]),
                }
                if part["cross_exam_score"] is not None:
                    entry["cross_exam_score"] = part["cross_exam_score"]
                seat_summaries.append(entry)

            result: dict[str, Any] = {
                "room_id": room_id,
                "title": str(room["title"]),
                "mode": str(room["mode"]),
                "phase": phase,
                "locked": False,
                "anonymous_active": bool(room["anonymous"]) and phase != "finalized",
                "order_counterbalanced_for_seat": order_randomized,
                "threat_model": str(room["threat_model"] or ""),
                "non_goals": json.loads(room["non_goals_json"] or "[]"),
                "seq": int(room["seq"]),
                "since_seq": since_seq,
                "cursor_reset": cursor_reset,
                "seat_summaries": seat_summaries,
                "claims": claims_out,
                "progress": {
                    "participants_total": total,
                    "blind_committed": committed,
                    "cross_exam_done": sum(
                        int(p["cross_exam_done"]) for p in active_participants.values()
                    ),
                    "excluded_participants": excluded_count,
                },
            }
            if participant_id is not None:
                result["peer_claims_unexamined_by_you"] = unexamined_for_viewer
            return result

    def get_claim_details(
        self,
        *,
        room_id: str,
        claim_ids: list[str],
        participant_id: str | None = None,
    ) -> dict[str, Any]:
        if not claim_ids:
            raise DeliberationError("INVALID_INPUT", "claim_ids must not be empty.")
        with self._transaction(write=False) as conn:
            room = self._get_room(conn, room_id)
            participants = self._get_participants(conn, room_id)
            if participant_id is not None:
                self._require_participant(participants, participant_id, room_id)
            if str(room["phase"]) == "blind":
                return {
                    "room_id": room_id,
                    "phase": "blind",
                    "locked": True,
                    "message": "LOCKED: Claim details cannot be inspected during blind phase.",
                }

            active_participants = self._active_participants(participants)
            active_ids = set(active_participants.keys())
            active_total = len(active_participants)
            max_claim_rounds = int(room["max_claim_rounds"] or 4)
            merges_by_target = self._load_merges_by_target(conn, room_id)
            details: list[dict[str, Any]] = []
            missing: list[str] = []
            for cid in claim_ids:
                row = conn.execute(
                    "SELECT * FROM claims WHERE room_id = ? AND claim_id = ?",
                    (room_id, cid),
                ).fetchone()
                if row is None:
                    missing.append(cid)
                    continue
                author_id = str(row["author_participant_id"])
                merged_into = row["merged_into_claim_id"]
                merged_children = merges_by_target.get(cid, [])
                corroborators = sorted(
                    {
                        str(ch["author_participant_id"])
                        for ch in merged_children
                        if str(ch["origin_phase"]) == "blind"
                        and str(ch["author_participant_id"]) != author_id
                    }
                )
                acts = self._load_claim_actions(conn, room_id, cid).get(cid, [])
                status, challengers, verifiers, tradeoffs, _ = compute_claim_status(
                    author_id,
                    acts,
                    merged_into_claim_id=str(merged_into) if merged_into else None,
                    corroborator_ids=corroborators,
                    max_claim_rounds=max_claim_rounds,
                    active_participant_count=active_total,
                )
                grounding = json.loads(row["grounding_json"])
                merged_grounding = [
                    {
                        "from_claim_id": str(ch["claim_id"]),
                        "from_seat": self._display_actor_label(
                            room, participants, str(ch["author_participant_id"])
                        ),
                        "grounding": json.loads(ch["grounding_json"]),
                    }
                    for ch in merged_children
                ]
                all_grounding_sets: list[list[dict[str, Any]]] = [grounding]
                for mg in merged_grounding:
                    all_grounding_sets.append(mg["grounding"])
                for a in acts:
                    if str(a["action"]) == "VERIFY":
                        all_grounding_sets.append(a["grounding"])
                support_count, consensus_ratio, consensus_tier = _consensus_metrics(
                    author_id=author_id,
                    status=status,
                    verifiers=verifiers,
                    corroborators=corroborators,
                    committed_total=active_total,
                    active_participant_ids=active_ids,
                )

                details.append(
                    {
                        "claim_id": cid,
                        "kind": str(row["kind"]),
                        "severity": str(row["severity"]),
                        "original_severity": str(row["original_severity"]),
                        "track": str(row["track"]),
                        "original_track": str(row["original_track"]),
                        "effort": str(row["effort"]),
                        "confidence": float(row["confidence"]),
                        "highest_verification_tier": _highest_tier(all_grounding_sets),
                        "consensus_support": support_count,
                        "consensus_ratio": consensus_ratio,
                        "consensus_tier": consensus_tier,
                        "status": status,
                        "stalemate": _is_stalemate(
                            status, author_id, acts, max_claim_rounds, challengers
                        ),
                        "merged_into_claim_id": str(merged_into) if merged_into else None,
                        "merged_from_claims": [str(ch["claim_id"]) for ch in merged_children],
                        "corroborated_grounding": merged_grounding,
                        "title": str(row["title"]),
                        "statement": str(row["statement"]),
                        "author": self._display_actor(
                            room, participants, author_id, participant_id
                        ),
                        "grounding": grounding,
                        "options": json.loads(row["options_json"]),
                        "mitigation": str(row["mitigation"]),
                        "origin_phase": str(row["origin_phase"]),
                        "active_challengers": [
                            self._display_actor_label(room, participants, a) for a in challengers
                        ],
                        "verifiers": [
                            self._display_actor_label(room, participants, a) for a in verifiers
                        ],
                        "tradeoff_voters": [
                            self._display_actor_label(room, participants, a) for a in tradeoffs
                        ],
                        "actions": [
                            {
                                "id": int(a["id"]),
                                "seq": int(a["seq"]),
                                "actor": self._display_actor(
                                    room,
                                    participants,
                                    str(a["actor_participant_id"]),
                                    participant_id,
                                ),
                                "action": str(a["action"]),
                                "challenge_reason": a["challenge_reason"],
                                "note": str(a["note"]),
                                "grounding": a["grounding"],
                                "refuted_by_action_id": a["refuted_by_action_id"],
                                "target_claim_id": a["target_claim_id"],
                                "confidence": a["confidence"],
                                "proposed_severity": a["proposed_severity"],
                                "proposed_track": a["proposed_track"],
                                "updated_mitigation": a["updated_mitigation"],
                            }
                            for a in acts
                        ],
                    }
                )
            return {
                "room_id": room_id,
                "phase": str(room["phase"]),
                "locked": False,
                "claims": details,
                "missing_claim_ids": missing,
            }

    def _apply_action(
        self,
        *,
        conn: sqlite3.Connection,
        room: sqlite3.Row,
        participants: dict[str, sqlite3.Row],
        participant_id: str,
        claim_id: str,
        action: ActionType,
        note: str,
        grounding: list[Grounding] | None,
        challenge_reason: ChallengeReason | None,
        refuted_by_action_id: int | None,
        target_claim_id: str | None,
        confidence: float | None,
        proposed_severity: Severity | None,
        proposed_track: Track | None,
        updated_mitigation: str | None,
        added_options: list[DecisionOption] | None,
        idempotency_key: str | None,
        current_seq: int,
        now: float,
    ) -> tuple[dict[str, Any], int]:
        room_id = str(room["id"])
        self._require_active_participant(participants, participant_id, room_id)
        active_total = len(self._active_participants(participants))
        max_claim_rounds = int(room["max_claim_rounds"] or 4)
        clean_note = note.strip()
        if len(clean_note) < 5:
            raise DeliberationError("INVALID_INPUT", "note must be at least 5 characters.")
        if confidence is not None and not (0.0 <= confidence <= 1.0):
            raise DeliberationError("INVALID_INPUT", "confidence must be between 0.0 and 1.0.")

        anchors = grounding or []
        new_options = added_options or []
        effective_reason = (challenge_reason or "factual_error") if action == "CHALLENGE" else None
        clean_key = (
            idempotency_key.strip() if idempotency_key and idempotency_key.strip() else None
        )
        payload_dict = {
            "claim_id": claim_id,
            "action": action,
            "note": clean_note,
            "grounding": [g.model_dump() for g in anchors],
            "challenge_reason": effective_reason,
            "refuted_by_action_id": refuted_by_action_id,
            "target_claim_id": target_claim_id if action == "MERGE_INTO" else None,
            "confidence": confidence,
            "proposed_severity": proposed_severity,
            "proposed_track": proposed_track,
            "updated_mitigation": (
                updated_mitigation.strip() if updated_mitigation is not None else None
            ),
            "added_options": [o.model_dump() for o in new_options],
        }
        payload_hash = hashlib.sha256(
            json.dumps(
                payload_dict, ensure_ascii=False, sort_keys=True, separators=(",", ":")
            ).encode("utf-8")
        ).hexdigest()

        if clean_key is not None:
            existing_idem = conn.execute(
                """
                SELECT id, payload_hash, receipt_json
                FROM actions
                WHERE room_id = ? AND actor_participant_id = ? AND idempotency_key = ?
                """,
                (room_id, participant_id, clean_key),
            ).fetchone()
            if existing_idem is not None:
                if str(existing_idem["payload_hash"] or "") != payload_hash:
                    raise DeliberationError(
                        "IDEMPOTENCY_CONFLICT",
                        f"idempotency_key '{clean_key}' was already used by '{participant_id}' "
                        "with a different action payload.",
                    )
                if existing_idem["receipt_json"]:
                    return dict(json.loads(str(existing_idem["receipt_json"]))), current_seq

        if action in ("CHALLENGE", "VERIFY") and not anchors:
            raise DeliberationError(
                "GROUNDING_REQUIRED",
                f"Action '{action}' requires at least one concrete grounding anchor "
                "(code_ref, scenario_trace, cmd_output, quantitative, or constraint_ref).",
            )

        claim = conn.execute(
            "SELECT * FROM claims WHERE room_id = ? AND claim_id = ?",
            (room_id, claim_id),
        ).fetchone()
        if claim is None:
            raise DeliberationError(
                "CLAIM_NOT_FOUND",
                f"Claim '{claim_id}' does not exist in room '{room_id}'.",
            )
        if claim["merged_into_claim_id"] is not None:
            raise DeliberationError(
                "CLAIM_ALREADY_MERGED",
                f"Claim '{claim_id}' was already merged into '{claim['merged_into_claim_id']}'. "
                f"Act on '{claim['merged_into_claim_id']}' instead.",
            )

        author_id = str(claim["author_participant_id"])
        existing_acts = self._load_claim_actions(conn, room_id, claim_id).get(claim_id, [])
        merges_by_target = self._load_merges_by_target(conn, room_id)
        corroborators = sorted(
            {
                str(ch["author_participant_id"])
                for ch in merges_by_target.get(claim_id, [])
                if str(ch["origin_phase"]) == "blind"
                and str(ch["author_participant_id"]) != author_id
            }
        )
        existing_status, existing_challengers, _, _, _ = compute_claim_status(
            author_id,
            existing_acts,
            corroborator_ids=corroborators,
            max_claim_rounds=max_claim_rounds,
            active_participant_count=active_total,
        )
        if existing_status == "retracted":
            raise DeliberationError(
                "CLAIM_ALREADY_RETRACTED",
                f"Claim '{claim_id}' has already been retracted and cannot accept further actions.",
            )

        if action == "CHALLENGE" and participant_id == author_id:
            raise DeliberationError(
                "SELF_CHALLENGE_FORBIDDEN",
                "Cannot CHALLENGE your own claim; use CONCEDE (if factually disproven) "
                "or REFINE (to adjust severity, track, or scope).",
            )
        if action == "VERIFY" and participant_id == author_id:
            raise DeliberationError(
                "SELF_VERIFY_FORBIDDEN",
                "Cannot VERIFY your own claim; verification must come from an independent seat.",
            )
        if action == "REFINE" and participant_id != author_id:
            raise DeliberationError(
                "REFINE_AUTHOR_ONLY",
                "Only the claim's author may REFINE severity, track, mitigation, or options. "
                "As a peer, use grounded CHALLENGE, VERIFY, or MARK_TRADEOFF instead.",
            )
        if action == "REFINE" and new_options and str(claim["kind"]) != "DECISION":
            raise DeliberationError(
                "INVALID_INPUT",
                f"added_options is only supported on DECISION claims (claim '{claim_id}' is '{claim['kind']}').",
            )

        # Per-challenger stalemate circuit breaker: block repeated CHALLENGE ping-pong once
        # THIS challenger's exchange with the author hits max_claim_rounds; never block a seat's
        # first-ever CHALLENGE on a claim.
        if action == "CHALLENGE":
            turns = _challenger_dispute_turns(author_id, existing_acts)
            actor_turns = turns.get(participant_id, 0)
            if actor_turns > 0 and actor_turns >= max_claim_rounds:
                raise DeliberationError(
                    "CLAIM_STALEMATE_REACHED",
                    f"Your dispute exchange on claim '{claim_id}' hit the stalemate circuit breaker "
                    f"({max_claim_rounds} turns without resolution). Stop arguing in circles: use "
                    "MARK_TRADEOFF to escalate cleanly to human arbitration, or VERIFY/CONCEDE to close.",
                )

        if action == "MERGE_INTO":
            if participant_id != author_id:
                raise DeliberationError(
                    "MERGE_AUTHOR_ONLY",
                    "Only the claim's author may MERGE_INTO another claim (prevents swallowing peer views).",
                )
            if not target_claim_id or target_claim_id == claim_id:
                raise DeliberationError(
                    "INVALID_MERGE_TARGET",
                    "MERGE_INTO requires a distinct target_claim_id.",
                )
            target = conn.execute(
                "SELECT * FROM claims WHERE room_id = ? AND claim_id = ?",
                (room_id, target_claim_id),
            ).fetchone()
            if target is None:
                raise DeliberationError(
                    "CLAIM_NOT_FOUND",
                    f"Target claim '{target_claim_id}' does not exist in room '{room_id}'.",
                )
            if target["merged_into_claim_id"] is not None:
                raise DeliberationError(
                    "INVALID_MERGE_TARGET",
                    f"Target '{target_claim_id}' is already merged into '{target['merged_into_claim_id']}'. "
                    f"Merge directly into '{target['merged_into_claim_id']}'.",
                )
            target_acts_check = self._load_claim_actions(conn, room_id, target_claim_id).get(
                target_claim_id, []
            )
            target_status_check, _, _, _, _ = compute_claim_status(
                str(target["author_participant_id"]),
                target_acts_check,
                max_claim_rounds=max_claim_rounds,
                active_participant_count=active_total,
            )
            if str(target["status"]) == "retracted" or target_status_check == "retracted":
                raise DeliberationError(
                    "INVALID_MERGE_TARGET",
                    f"Cannot merge into retracted claim '{target_claim_id}'.",
                )

        if action == "CONCEDE":
            if participant_id == author_id:
                valid_challenge_ids = {
                    int(a["id"])
                    for a in existing_acts
                    if str(a["action"]) == "CHALLENGE"
                    and str(a["actor_participant_id"]) != author_id
                }
                has_valid_refutation_ref = (
                    refuted_by_action_id is not None and refuted_by_action_id in valid_challenge_ids
                )
                if refuted_by_action_id is not None and not has_valid_refutation_ref:
                    raise DeliberationError(
                        "INVALID_REFUTATION_REF",
                        f"refuted_by_action_id={refuted_by_action_id} is not a CHALLENGE "
                        f"action on claim '{claim_id}'.",
                    )
                if not has_valid_refutation_ref and not anchors:
                    raise DeliberationError(
                        "OVER_CONCESSION_BLOCKED",
                        "Refusing ungrounded self-retraction! Only CONCEDE your claim if "
                        "facts are disproven — cite refuted_by_action_id (an existing peer "
                        "CHALLENGE) or attach concrete self-verification grounding. If your "
                        "fact is still true and only priority/track changed, use REFINE instead.",
                    )
            else:
                if participant_id not in existing_challengers:
                    raise DeliberationError(
                        "CONCEDE_NOT_ALLOWED",
                        "Non-author seats can only CONCEDE their own active CHALLENGE.",
                    )

        seq = current_seq + 1
        cursor = conn.execute(
            """
            INSERT INTO actions (
                room_id, claim_id, actor_participant_id, action, challenge_reason, note,
                grounding_json, refuted_by_action_id, target_claim_id, confidence,
                proposed_severity, proposed_track, updated_mitigation,
                idempotency_key, payload_hash, seq, created_at
            ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
            """,
            (
                room_id,
                claim_id,
                participant_id,
                action,
                effective_reason,
                clean_note,
                json.dumps([g.model_dump() for g in anchors], ensure_ascii=False),
                refuted_by_action_id,
                target_claim_id if action == "MERGE_INTO" else None,
                confidence,
                proposed_severity,
                proposed_track,
                updated_mitigation.strip() if updated_mitigation is not None else None,
                clean_key,
                payload_hash,
                seq,
                now,
            ),
        )
        inserted_action_id = cursor.lastrowid

        merged_target = target_claim_id if action == "MERGE_INTO" else None
        all_acts = self._load_claim_actions(conn, room_id, claim_id).get(claim_id, [])
        new_status, challengers, verifiers, tradeoffs, _ = compute_claim_status(
            author_id,
            all_acts,
            merged_into_claim_id=merged_target,
            corroborator_ids=corroborators,
            max_claim_rounds=max_claim_rounds,
            active_participant_count=active_total,
        )

        new_severity = str(claim["severity"])
        new_track = str(claim["track"])
        new_mitigation = str(claim["mitigation"])
        new_confidence = float(claim["confidence"])
        new_options_list: list[dict[str, Any]] = json.loads(claim["options_json"] or "[]")
        if action == "REFINE" and participant_id == author_id:
            if proposed_severity is not None:
                new_severity = proposed_severity
            if proposed_track is not None:
                new_track = proposed_track
            if updated_mitigation is not None and updated_mitigation.strip():
                new_mitigation = updated_mitigation.strip()
            if confidence is not None:
                new_confidence = confidence
            if new_options:
                new_options_list = _merge_decision_options(
                    new_options_list,
                    [o.model_dump() for o in new_options],
                    overwrite_existing=True,
                    added_by=str(participants[participant_id]["seat"]),
                )

        conn.execute(
            """
            UPDATE claims
            SET status = ?, severity = ?, track = ?, mitigation = ?, confidence = ?,
                options_json = ?,
                merged_into_claim_id = COALESCE(?, merged_into_claim_id),
                updated_seq = ?
            WHERE room_id = ? AND claim_id = ?
            """,
            (
                new_status,
                new_severity,
                new_track,
                new_mitigation,
                new_confidence,
                json.dumps(new_options_list, ensure_ascii=False),
                merged_target,
                seq,
                room_id,
                claim_id,
            ),
        )

        if merged_target is not None:
            prior_children = conn.execute(
                "SELECT * FROM claims WHERE room_id = ? AND merged_into_claim_id = ?",
                (room_id, claim_id),
            ).fetchall()
            # Atomically reparent any existing children already merged into claim_id.
            conn.execute(
                """
                UPDATE claims
                SET merged_into_claim_id = ?, updated_seq = ?
                WHERE room_id = ? AND merged_into_claim_id = ?
                """,
                (merged_target, seq, room_id, claim_id),
            )
            target_row = conn.execute(
                "SELECT * FROM claims WHERE room_id = ? AND claim_id = ?",
                (room_id, merged_target),
            ).fetchone()
            assert target_row is not None
            target_acts = self._load_claim_actions(conn, room_id, merged_target).get(
                merged_target, []
            )
            target_children = self._load_merges_by_target(conn, room_id).get(merged_target, [])
            target_corrs = sorted(
                {
                    str(ch["author_participant_id"])
                    for ch in target_children
                    if str(ch["origin_phase"]) == "blind"
                    and str(ch["author_participant_id"]) != str(target_row["author_participant_id"])
                }
            )
            t_status, _, _, _, _ = compute_claim_status(
                str(target_row["author_participant_id"]),
                target_acts,
                corroborator_ids=target_corrs,
                max_claim_rounds=max_claim_rounds,
                active_participant_count=active_total,
            )
            target_options: list[dict[str, Any]] = json.loads(target_row["options_json"] or "[]")
            if str(target_row["kind"]) == "DECISION":
                if str(claim["kind"]) == "DECISION":
                    target_options = _merge_decision_options(
                        target_options,
                        json.loads(claim["options_json"] or "[]"),
                        overwrite_existing=False,
                        source_claim_id=claim_id,
                        added_by=str(participants[author_id]["seat"]),
                    )
                for ch in prior_children:
                    if str(ch["kind"]) == "DECISION":
                        ch_author = str(ch["author_participant_id"])
                        target_options = _merge_decision_options(
                            target_options,
                            json.loads(ch["options_json"] or "[]"),
                            overwrite_existing=False,
                            source_claim_id=str(ch["claim_id"]),
                            added_by=str(participants[ch_author]["seat"]),
                        )
            conn.execute(
                """
                UPDATE claims
                SET status = ?, options_json = ?, updated_seq = ?
                WHERE room_id = ? AND claim_id = ?
                """,
                (
                    t_status,
                    json.dumps(target_options, ensure_ascii=False),
                    seq,
                    room_id,
                    merged_target,
                ),
            )

        stalemate_tripped = _is_stalemate(
            new_status, author_id, all_acts, max_claim_rounds, challengers
        )
        receipt: dict[str, Any] = {
            "room_id": room_id,
            "claim_id": claim_id,
            "action": action,
            "challenge_reason": effective_reason,
            "new_status": new_status,
            "stalemate": stalemate_tripped,
            "merged_into_claim_id": merged_target,
            "severity": new_severity,
            "track": new_track,
            "active_challengers": [
                self._display_actor_label(room, participants, a) for a in challengers
            ],
            "verifiers": [self._display_actor_label(room, participants, a) for a in verifiers],
            "tradeoff_voters": [
                self._display_actor_label(room, participants, a) for a in tradeoffs
            ],
            "seq": seq,
        }
        if inserted_action_id is not None:
            conn.execute(
                "UPDATE actions SET receipt_json = ? WHERE id = ?",
                (json.dumps(receipt, ensure_ascii=False), inserted_action_id),
            )
        return receipt, seq

    def act_on_claim(
        self,
        *,
        room_id: str,
        participant_id: str,
        claim_id: str,
        action: ActionType,
        note: str,
        grounding: list[Grounding] | None = None,
        challenge_reason: ChallengeReason | None = None,
        refuted_by_action_id: int | None = None,
        target_claim_id: str | None = None,
        confidence: float | None = None,
        proposed_severity: Severity | None = None,
        proposed_track: Track | None = None,
        updated_mitigation: str | None = None,
        added_options: list[DecisionOption] | None = None,
        idempotency_key: str | None = None,
    ) -> dict[str, Any]:
        now = time.time()
        with self._transaction(write=True) as conn:
            room = self._get_room(conn, room_id)
            if str(room["phase"]) != "cross_exam":
                raise DeliberationError(
                    "PHASE_MISMATCH",
                    f"Cannot act on claims while room is in phase '{room['phase']}'.",
                )
            participants = self._get_participants(conn, room_id)
            self._require_active_participant(participants, participant_id, room_id)
            start_seq = int(room["seq"])
            result, end_seq = self._apply_action(
                conn=conn,
                room=room,
                participants=participants,
                participant_id=participant_id,
                claim_id=claim_id,
                action=action,
                note=note,
                grounding=grounding,
                challenge_reason=challenge_reason,
                refuted_by_action_id=refuted_by_action_id,
                target_claim_id=target_claim_id,
                confidence=confidence,
                proposed_severity=proposed_severity,
                proposed_track=proposed_track,
                updated_mitigation=updated_mitigation,
                added_options=added_options,
                idempotency_key=idempotency_key,
                current_seq=start_seq,
                now=now,
            )
            if end_seq != start_seq:
                conn.execute("UPDATE rooms SET seq = ? WHERE id = ?", (end_seq, room_id))
            return result

    def act_batch(
        self,
        *,
        room_id: str,
        participant_id: str,
        actions: list[BatchActionInput],
    ) -> dict[str, Any]:
        if not actions:
            raise DeliberationError("INVALID_INPUT", "actions batch must not be empty.")
        now = time.time()
        with self._transaction(write=True) as conn:
            room = self._get_room(conn, room_id)
            if str(room["phase"]) != "cross_exam":
                raise DeliberationError(
                    "PHASE_MISMATCH",
                    f"Cannot act on claims while room is in phase '{room['phase']}'.",
                )
            participants = self._get_participants(conn, room_id)
            self._require_active_participant(participants, participant_id, room_id)

            start_seq = int(room["seq"])
            seq = start_seq
            applied: list[dict[str, Any]] = []
            for idx, item in enumerate(actions):
                try:
                    res, seq = self._apply_action(
                        conn=conn,
                        room=room,
                        participants=participants,
                        participant_id=participant_id,
                        claim_id=item.claim_id,
                        action=item.action,
                        note=item.note,
                        grounding=item.grounding,
                        challenge_reason=item.challenge_reason,
                        refuted_by_action_id=item.refuted_by_action_id,
                        target_claim_id=item.target_claim_id,
                        confidence=item.confidence,
                        proposed_severity=item.proposed_severity,
                        proposed_track=item.proposed_track,
                        updated_mitigation=item.updated_mitigation,
                        added_options=item.added_options,
                        idempotency_key=item.idempotency_key,
                        current_seq=seq,
                        now=now,
                    )
                except DeliberationError as err:
                    raise DeliberationError(
                        err.code,
                        f"Batch item #{idx} (claim '{item.claim_id}'): {err.message}",
                    ) from err
                applied.append(res)

            if seq != start_seq:
                conn.execute("UPDATE rooms SET seq = ? WHERE id = ?", (seq, room_id))
            return {
                "room_id": room_id,
                "applied_count": len(applied),
                "results": applied,
                "seq": seq,
            }

    def add_claim(
        self,
        *,
        room_id: str,
        participant_id: str,
        claim: ClaimInput,
    ) -> dict[str, Any]:
        now = time.time()
        with self._transaction(write=True) as conn:
            room = self._get_room(conn, room_id)
            if str(room["phase"]) != "cross_exam":
                raise DeliberationError(
                    "PHASE_MISMATCH",
                    f"room_add_claim is only allowed in 'cross_exam' phase (current: '{room['phase']}').",
                )
            participants = self._get_participants(conn, room_id)
            me = self._require_active_participant(participants, participant_id, room_id)

            seq = int(room["seq"]) + 1
            claim_counter = int(room["claim_counter"]) + 1
            cid = f"C{claim_counter}"
            conn.execute(
                """
                INSERT INTO claims (
                    room_id, claim_id, author_participant_id, kind, severity,
                    original_severity, track, original_track, effort, confidence,
                    title, statement, grounding_json, options_json, mitigation,
                    origin_phase, status, created_seq, updated_seq, created_at
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, 'cross_exam', 'open', ?, ?, ?)
                """,
                (
                    room_id,
                    cid,
                    participant_id,
                    claim.kind,
                    claim.severity,
                    claim.severity,
                    claim.track,
                    claim.track,
                    claim.effort,
                    claim.confidence,
                    claim.title,
                    claim.statement,
                    json.dumps([g.model_dump() for g in claim.grounding], ensure_ascii=False),
                    json.dumps([o.model_dump() for o in claim.options], ensure_ascii=False),
                    claim.mitigation,
                    seq,
                    seq,
                    now,
                ),
            )
            conn.execute(
                "UPDATE rooms SET seq = ?, claim_counter = ? WHERE id = ?",
                (seq, claim_counter, room_id),
            )

        return {
            "room_id": room_id,
            "claim_id": cid,
            "author_seat": str(me["seat"]),
            "track": claim.track,
            "status": "open",
            "seq": seq,
        }

    def complete_cross_exam(
        self,
        *,
        room_id: str,
        participant_id: str,
        summary: str,
        revised_score: float | None = None,
        top_priorities: list[str] | None = None,
        priority_claim_ids: list[str] | None = None,
        decision_votes: Mapping[str, str | DecisionVoteInput | dict[str, Any]] | None = None,
    ) -> dict[str, Any]:
        clean_summary = summary.strip()
        if len(clean_summary) < 5:
            raise DeliberationError("INVALID_INPUT", "summary must be at least 5 characters.")
        if revised_score is not None and not (0.0 <= revised_score <= 10.0):
            raise DeliberationError("INVALID_SCORE", "revised_score must be between 0 and 10.")

        now = time.time()
        priorities = [p.strip() for p in (top_priorities or []) if p.strip()]
        dedup_priority_ids: list[str] = []
        for cid in priority_claim_ids or []:
            clean_cid = cid.strip()
            if clean_cid and clean_cid not in dedup_priority_ids:
                dedup_priority_ids.append(clean_cid)

        parsed_votes: dict[str, tuple[str, str]] = {}
        for raw_k, raw_v in (decision_votes or {}).items():
            clean_k = raw_k.strip()
            if not clean_k:
                continue
            if isinstance(raw_v, DecisionVoteInput):
                opt, vote_note = raw_v.option.strip(), raw_v.note.strip()
            elif isinstance(raw_v, dict):
                opt = str(raw_v.get("option", "")).strip()
                vote_note = str(raw_v.get("note", "")).strip()
            elif isinstance(raw_v, str):
                opt, vote_note = raw_v.strip(), ""
            else:
                raise DeliberationError(
                    "INVALID_DECISION_VOTE",
                    f"Vote for claim '{clean_k}' must be a string or {{'option': ..., 'note': ...}}.",
                )
            if not opt:
                raise DeliberationError(
                    "INVALID_DECISION_VOTE",
                    f"Vote option for claim '{clean_k}' must not be empty.",
                )
            parsed_votes[clean_k] = (opt, vote_note)

        with self._transaction(write=True) as conn:
            room = self._get_room(conn, room_id)
            if str(room["phase"]) != "cross_exam":
                raise DeliberationError(
                    "PHASE_MISMATCH",
                    f"Cannot complete cross-exam in phase '{room['phase']}'.",
                )
            participants = self._get_participants(conn, room_id)
            me = self._require_active_participant(participants, participant_id, room_id)

            all_claim_rows = conn.execute(
                "SELECT claim_id, author_participant_id, kind, severity, status, "
                "merged_into_claim_id, options_json "
                "FROM claims WHERE room_id = ?",
                (room_id,),
            ).fetchall()
            claim_by_id = {str(r["claim_id"]): r for r in all_claim_rows}
            valid_claim_ids = set(claim_by_id.keys())
            merge_redirect = {
                str(r["claim_id"]): str(r["merged_into_claim_id"])
                for r in all_claim_rows
                if r["merged_into_claim_id"] is not None
            }

            bad_p_ids = [cid for cid in dedup_priority_ids if cid not in valid_claim_ids]
            if bad_p_ids:
                raise DeliberationError(
                    "CLAIM_NOT_FOUND",
                    f"priority_claim_ids contains unknown claims: {bad_p_ids}.",
                )
            bad_v_ids = [cid for cid in parsed_votes if cid not in valid_claim_ids]
            if bad_v_ids:
                raise DeliberationError(
                    "CLAIM_NOT_FOUND",
                    f"decision_votes contains unknown claims: {bad_v_ids}.",
                )

            normalized_votes: dict[str, dict[str, str]] = {}
            for raw_cid, (raw_opt, vote_note) in parsed_votes.items():
                canon_cid = _resolve_merge_target(raw_cid, merge_redirect)
                canon_row = claim_by_id.get(canon_cid)
                if canon_row is None:
                    raise DeliberationError(
                        "CLAIM_NOT_FOUND",
                        f"decision_votes target '{raw_cid}' resolved to missing claim '{canon_cid}'.",
                    )
                if str(canon_row["status"]) == "retracted":
                    raise DeliberationError(
                        "INVALID_DECISION_VOTE",
                        f"Cannot vote on retracted claim '{canon_cid}'.",
                    )
                if str(canon_row["kind"]) != "DECISION":
                    raise DeliberationError(
                        "INVALID_DECISION_VOTE",
                        f"Claim '{canon_cid}' is kind '{canon_row['kind']}', not 'DECISION'.",
                    )
                canon_options: list[dict[str, Any]] = json.loads(canon_row["options_json"] or "[]")
                matched_opt, ok = _normalize_option_choice(raw_opt, canon_options)
                if not ok:
                    valid_opts = [str(o.get("option", "")) for o in canon_options]
                    raise DeliberationError(
                        "INVALID_DECISION_VOTE",
                        f"Option '{raw_opt}' does not match canonical options for '{canon_cid}': "
                        f"{valid_opts}. Pick a canonical option or have the author add it via REFINE(added_options=...).",
                    )
                normalized_votes[canon_cid] = {"option": matched_opt, "note": vote_note}

            peer_claims = [
                r
                for r in all_claim_rows
                if str(r["author_participant_id"]) != participant_id
                and str(r["status"]) not in ("retracted", "merged")
            ]
            acted_peer_claims = {
                str(r["claim_id"])
                for r in conn.execute(
                    """
                    SELECT DISTINCT a.claim_id
                    FROM actions a
                    JOIN claims c ON c.room_id = a.room_id AND c.claim_id = a.claim_id
                    WHERE a.room_id = ? AND a.actor_participant_id = ?
                      AND c.author_participant_id != ?
                    """,
                    (room_id, participant_id, participant_id),
                ).fetchall()
            }
            merged_targets: set[str] = set()
            for r in all_claim_rows:
                if (
                    str(r["author_participant_id"]) == participant_id
                    and r["merged_into_claim_id"] is not None
                ):
                    canon_t = _resolve_merge_target(str(r["claim_id"]), merge_redirect)
                    target_row = claim_by_id.get(canon_t)
                    if (
                        target_row is not None
                        and str(target_row["author_participant_id"]) != participant_id
                    ):
                        merged_targets.add(canon_t)
            examined_peer_claims = acted_peer_claims | merged_targets

            if peer_claims and not examined_peer_claims:
                raise DeliberationError(
                    "NO_PEER_EXAMINATION",
                    "You have not acted on any peer claim yet. Inspect peer claims via "
                    "room_board / room_claim_detail and record at least one grounded action "
                    "(VERIFY, CHALLENGE, MARK_TRADEOFF, or MERGE_INTO) before completing.",
                )

            unexamined_high = [
                str(r["claim_id"])
                for r in peer_claims
                if str(r["severity"]) in ("P0", "P1")
                and str(r["claim_id"]) not in examined_peer_claims
            ]

            seq = int(room["seq"]) + 1
            conn.execute(
                """
                UPDATE participants
                SET cross_exam_done = 1,
                    cross_exam_score = ?,
                    cross_exam_summary = ?,
                    cross_exam_priorities_json = ?,
                    cross_exam_priority_ids_json = ?,
                    cross_exam_decision_votes_json = ?,
                    cross_exam_done_at = ?
                WHERE room_id = ? AND participant_id = ?
                """,
                (
                    revised_score,
                    clean_summary,
                    json.dumps(priorities, ensure_ascii=False),
                    json.dumps(dedup_priority_ids, ensure_ascii=False),
                    json.dumps(normalized_votes, ensure_ascii=False),
                    now,
                    room_id,
                    participant_id,
                ),
            )
            conn.execute("UPDATE rooms SET seq = ? WHERE id = ?", (seq, room_id))

            refreshed = self._get_participants(conn, room_id)
            active_refreshed = self._active_participants(refreshed)
            committed_total = len(active_refreshed)
            done_count = sum(int(p["cross_exam_done"]) for p in active_refreshed.values())
            ready = done_count >= committed_total

        return {
            "room_id": room_id,
            "your_seat": str(me["seat"]),
            "peer_claims_examined": len(examined_peer_claims),
            "peer_high_severity_still_unexamined_by_you": unexamined_high,
            "cross_exam_done": done_count,
            "committed_participants": committed_total,
            "ready_to_finalize": ready,
            "seq": seq,
        }

    def finalize_room(
        self,
        *,
        room_id: str,
        chair_notes: str = "",
        allow_unexamined: bool = False,
        force: bool = False,
    ) -> dict[str, Any]:
        now = time.time()
        with self._transaction(write=True) as conn:
            room = self._get_room(conn, room_id)
            if str(room["phase"]) == "blind":
                raise DeliberationError(
                    "BLIND_PHASE_NOT_UNLOCKED",
                    "Cannot finalize while room is still in blind phase.",
                )
            if str(room["phase"]) == "finalized" and room["verdict_json"]:
                return dict(json.loads(room["verdict_json"]))

            participants = self._get_participants(conn, room_id)
            active_participants = self._active_participants(participants)
            active_ids = set(active_participants.keys())
            active_total = len(active_participants)
            excluded_seats = [
                str(p["participant_id"])
                for p in participants.values()
                if p["excluded_at"] is not None
            ]
            incomplete_seats = [
                str(p["participant_id"])
                for p in active_participants.values()
                if not int(p["cross_exam_done"]) or p["cross_exam_done_at"] is None
            ]
            if incomplete_seats and not force:
                raise DeliberationError(
                    "CROSS_EXAM_INCOMPLETE",
                    f"Cannot finalize while active participants {incomplete_seats} have not "
                    "completed cross-examination. Have them call room_complete_cross_exam(...), "
                    "or call room_finalize(force=True) to explicitly finalize with incomplete seats.",
                )

            max_claim_rounds = int(room["max_claim_rounds"] or 4)
            actions_by_claim = self._load_claim_actions(conn, room_id)
            merges_by_target = self._load_merges_by_target(conn, room_id)
            claim_rows = conn.execute(
                "SELECT * FROM claims WHERE room_id = ? ORDER BY created_seq",
                (room_id,),
            ).fetchall()

            unexamined_high: list[str] = []
            for row in claim_rows:
                cid = str(row["claim_id"])
                author_id = str(row["author_participant_id"])
                merged_into = row["merged_into_claim_id"]
                corrs = sorted(
                    {
                        str(ch["author_participant_id"])
                        for ch in merges_by_target.get(cid, [])
                        if str(ch["origin_phase"]) == "blind"
                        and str(ch["author_participant_id"]) != author_id
                    }
                )
                acts = actions_by_claim.get(cid, [])
                status, _, _, _, peer_reviewers = compute_claim_status(
                    author_id,
                    acts,
                    merged_into_claim_id=str(merged_into) if merged_into else None,
                    corroborator_ids=corrs,
                    max_claim_rounds=max_claim_rounds,
                    active_participant_count=active_total,
                )
                if str(row["severity"]) in ("P0", "P1") and status == "open" and not peer_reviewers:
                    unexamined_high.append(cid)

            if unexamined_high and not allow_unexamined:
                raise DeliberationError(
                    "UNEXAMINED_HIGH_SEVERITY_CLAIMS",
                    f"Cannot finalize while P0/P1 claims {unexamined_high} have zero peer review "
                    "(anti-dropping guard). Have at least one peer VERIFY, CHALLENGE, MERGE_INTO, "
                    "or MARK_TRADEOFF them, or call room_finalize(allow_unexamined=True) to "
                    "explicitly preserve them as unilateral minority findings.",
                )

            seq = int(room["seq"]) + 1
            conn.execute(
                "UPDATE rooms SET phase = 'finalized', seq = ?, finalized_at = ? WHERE id = ?",
                (seq, now, room_id),
            )
            room = self._get_room(conn, room_id)

            merge_redirect: dict[str, str] = {
                str(r["claim_id"]): str(r["merged_into_claim_id"])
                for r in claim_rows
                if r["merged_into_claim_id"] is not None
            }
            claim_author_by_id: dict[str, str] = {}
            claim_status_by_id: dict[str, ClaimStatus] = {}
            claim_kind_by_id: dict[str, str] = {}
            claim_convergers_by_id: dict[str, int] = {}
            claim_options_by_id: dict[str, list[dict[str, Any]]] = {}
            claim_challenge_reasons_by_id: dict[str, dict[str, str]] = {}
            enriched_claims: list[dict[str, Any]] = []

            for row in claim_rows:
                cid = str(row["claim_id"])
                author_id = str(row["author_participant_id"])
                merged_into = (
                    _resolve_merge_target(cid, merge_redirect)
                    if row["merged_into_claim_id"]
                    else None
                )
                merged_children = merges_by_target.get(cid, [])
                corroborators = sorted(
                    {
                        str(ch["author_participant_id"])
                        for ch in merged_children
                        if str(ch["origin_phase"]) == "blind"
                        and str(ch["author_participant_id"]) != author_id
                    }
                )
                claim_author_by_id[cid] = author_id
                claim_kind_by_id[cid] = str(row["kind"])
                acts = actions_by_claim.get(cid, [])
                status, challengers, verifiers, tradeoffs, peer_reviewers = compute_claim_status(
                    author_id,
                    acts,
                    merged_into_claim_id=merged_into,
                    corroborator_ids=corroborators,
                    max_claim_rounds=max_claim_rounds,
                    active_participant_count=active_total,
                )
                claim_status_by_id[cid] = status
                claim_challenge_reasons_by_id[cid] = _active_challenge_reasons(
                    author_id, acts, challengers
                )
                conn.execute(
                    "UPDATE claims SET status = ? WHERE room_id = ? AND claim_id = ?",
                    (status, room_id, cid),
                )
                grounding = json.loads(row["grounding_json"])
                options_parsed: list[dict[str, Any]] = json.loads(row["options_json"] or "[]")
                claim_options_by_id[cid] = options_parsed
                all_grounding_sets: list[list[dict[str, Any]]] = [grounding]
                for ch in merged_children:
                    all_grounding_sets.append(json.loads(ch["grounding_json"]))
                for a in acts:
                    if str(a["action"]) == "VERIFY":
                        all_grounding_sets.append(a["grounding"])
                support_count, consensus_ratio, consensus_tier = _consensus_metrics(
                    author_id=author_id,
                    status=status,
                    verifiers=verifiers,
                    corroborators=corroborators,
                    committed_total=active_total,
                    active_participant_ids=active_ids,
                )
                convergers_count = len(corroborators) + (
                    1 if str(row["origin_phase"]) == "blind" and not merged_into else 0
                )
                claim_convergers_by_id[cid] = convergers_count

                enriched_claims.append(
                    {
                        "claim_id": cid,
                        "kind": str(row["kind"]),
                        "severity": str(row["severity"]),
                        "original_severity": str(row["original_severity"]),
                        "track": str(row["track"]),
                        "original_track": str(row["original_track"]),
                        "effort": str(row["effort"]),
                        "confidence": float(row["confidence"]),
                        "highest_verification_tier": _highest_tier(all_grounding_sets),
                        "consensus_support": support_count,
                        "consensus_ratio": consensus_ratio,
                        "consensus_tier": consensus_tier,
                        "status": status,
                        "stalemate": _is_stalemate(
                            status, author_id, acts, max_claim_rounds, challengers
                        ),
                        "merged_into_claim_id": merged_into,
                        "merged_from_claims": [str(ch["claim_id"]) for ch in merged_children],
                        "independent_blind_convergers": convergers_count,
                        "title": str(row["title"]),
                        "statement": str(row["statement"]),
                        "author": self._display_actor(room, participants, author_id),
                        "grounding": grounding,
                        "options": options_parsed,
                        "mitigation": str(row["mitigation"]),
                        "origin_phase": str(row["origin_phase"]),
                        "peer_review_count": len(peer_reviewers),
                        "unilateral": len(peer_reviewers) == 0
                        and status not in ("retracted", "merged"),
                        "active_challengers": [
                            self._display_actor_label(room, participants, a) for a in challengers
                        ],
                        "verifiers": [
                            self._display_actor_label(room, participants, a) for a in verifiers
                        ],
                        "tradeoff_voters": [
                            self._display_actor_label(room, participants, a) for a in tradeoffs
                        ],
                        "actions": [
                            {
                                "id": int(a["id"]),
                                "actor": self._display_actor_label(
                                    room, participants, str(a["actor_participant_id"])
                                ),
                                "action": str(a["action"]),
                                "challenge_reason": a["challenge_reason"],
                                "note": str(a["note"]),
                                "grounding": a["grounding"],
                                "refuted_by_action_id": a["refuted_by_action_id"],
                                "target_claim_id": a["target_claim_id"],
                                "confidence": a["confidence"],
                                "proposed_severity": a["proposed_severity"],
                                "proposed_track": a["proposed_track"],
                            }
                            for a in acts
                        ],
                    }
                )

            borda_all: dict[str, int] = {}
            borda_peer: dict[str, int] = {}
            borda_voters: dict[str, list[str]] = {}
            decision_tally: dict[str, dict[str, list[str]]] = {}
            decision_vote_notes: dict[str, list[dict[str, str]]] = {}

            for pid, part in active_participants.items():
                p_ids: list[str] = json.loads(part["cross_exam_priority_ids_json"] or "[]")
                resolved_ids: list[str] = []
                for raw_cid in p_ids:
                    canon = _resolve_merge_target(raw_cid, merge_redirect)
                    if (
                        canon not in claim_status_by_id
                        or claim_status_by_id[canon] in ("retracted", "merged")
                    ):
                        continue
                    if canon not in resolved_ids:
                        resolved_ids.append(canon)
                for rank_idx, canon_cid in enumerate(resolved_ids):
                    pts = max(1, FIXED_BORDA_TOP_N - rank_idx)
                    borda_all[canon_cid] = borda_all.get(canon_cid, 0) + pts
                    borda_voters.setdefault(canon_cid, []).append(
                        f"{self._display_actor_label(room, participants, pid)} (#{rank_idx + 1})"
                    )
                    if pid != claim_author_by_id.get(canon_cid):
                        borda_peer[canon_cid] = borda_peer.get(canon_cid, 0) + pts

                d_votes: dict[str, Any] = json.loads(
                    part["cross_exam_decision_votes_json"] or "{}"
                )
                voter_label = self._display_actor_label(room, participants, pid)
                for raw_cid, raw_vote in d_votes.items():
                    canon = _resolve_merge_target(raw_cid, merge_redirect)
                    if (
                        canon not in claim_status_by_id
                        or claim_status_by_id[canon] in ("retracted", "merged")
                    ):
                        continue
                    opt_raw, vote_note = _parse_stored_decision_vote(raw_vote)
                    if not opt_raw:
                        continue
                    opt_canon, _ = _normalize_option_choice(
                        opt_raw, claim_options_by_id.get(canon, [])
                    )
                    decision_tally.setdefault(canon, {}).setdefault(opt_canon, []).append(
                        voter_label
                    )
                    if vote_note:
                        decision_vote_notes.setdefault(canon, []).append(
                            {"voter": voter_label, "option": opt_canon, "note": vote_note}
                        )

            title_by_id = {c["claim_id"]: c["title"] for c in enriched_claims}
            borda_ranking = [
                {
                    "claim_id": cid,
                    "title": title_by_id.get(cid, ""),
                    "peer_only_borda": borda_peer.get(cid, 0),
                    "all_seat_borda": borda_all[cid],
                    "self_only": (
                        borda_peer.get(cid, 0) == 0
                        and borda_all[cid] > 0
                        and claim_convergers_by_id.get(cid, 0) < 2
                    ),
                    "votes": borda_voters.get(cid, []),
                }
                for cid in sorted(
                    borda_all,
                    key=lambda x: (-borda_peer.get(x, 0), -borda_all[x], x),
                )
            ]

            enriched_claims.sort(
                key=lambda c: (
                    SEVERITY_ORDER.get(c["severity"], 9),
                    TRACK_ORDER.get(c["track"], 9),
                    -c["consensus_support"],
                    c["claim_id"],
                )
            )

            active_claims = [
                c for c in enriched_claims if c["status"] not in ("retracted", "merged")
            ]

            def _is_scope_only_contested(claim_item: dict[str, Any]) -> bool:
                if claim_item["status"] != "contested":
                    return False
                reasons = claim_challenge_reasons_by_id.get(str(claim_item["claim_id"]), {})
                return bool(reasons) and all(
                    r in ("over_engineering", "out_of_scope") for r in reasons.values()
                )

            blocking_p0 = [
                c
                for c in active_claims
                if c["severity"] == "P0"
                and (
                    (c["status"] == "contested" and not _is_scope_only_contested(c))
                    or (c["status"] == "verified" and c["kind"] == "RISK" and not c["mitigation"])
                )
            ]
            verified_p0_with_mitigation = [
                c
                for c in active_claims
                if c["severity"] == "P0"
                and c["status"] == "verified"
                and c["kind"] == "RISK"
                and bool(c["mitigation"])
            ]
            unverified_p0 = [
                c for c in active_claims if c["severity"] == "P0" and c["status"] == "open"
            ]
            unresolved_p0_non_risk = [
                c
                for c in active_claims
                if c["severity"] == "P0"
                and c["kind"] in ("DECISION", "ASSUMPTION")
                and c["status"] in ("open", "verified", "tradeoff")
            ]
            unresolved_p1 = [
                c
                for c in active_claims
                if c["severity"] == "P1"
                and (
                    c["status"] == "contested"
                    or (c["status"] == "verified" and c["kind"] == "RISK" and not c["mitigation"])
                )
            ]
            human_tradeoffs = [
                c
                for c in active_claims
                if c["status"] == "tradeoff"
                or (c["severity"] == "P0" and _is_scope_only_contested(c))
            ]
            quick_wins = [c for c in active_claims if c["track"] == "quick_win"]
            preserved_minority = [c for c in active_claims if c["unilateral"]]
            stalemate_claims = [c for c in active_claims if c["stalemate"]]

            if blocking_p0:
                signoff_status: SignoffStatus = "NO_GO"
            elif (
                verified_p0_with_mitigation
                or unverified_p0
                or unresolved_p0_non_risk
                or unresolved_p1
                or human_tradeoffs
                or stalemate_claims
            ):
                signoff_status = "CONDITIONAL_GO"
            else:
                signoff_status = "GO"

            reveal_map = [
                {
                    "seat": str(p["seat"]),
                    "participant_id": str(p["participant_id"]),
                    "model": str(p["model"]),
                    "reasoning_effort": str(p["reasoning_effort"] or ""),
                    "role": str(p["role"]),
                    "stance": str(p["stance"]),
                    "blind_committed": bool(p["blind_committed"]),
                    "blind_score": p["blind_score"],
                    "certified_clean": bool(json.loads(p["clean_attestation_json"] or "[]")),
                    "excluded": p["excluded_at"] is not None,
                    "cross_exam_done": bool(p["cross_exam_done"]),
                    "cross_exam_score": p["cross_exam_score"],
                    "cross_exam_summary": p["cross_exam_summary"],
                    "top_priorities": (
                        json.loads(p["cross_exam_priorities_json"])
                        if p["cross_exam_priorities_json"]
                        else []
                    ),
                    "priority_claim_ids": (
                        json.loads(p["cross_exam_priority_ids_json"])
                        if p["cross_exam_priority_ids_json"]
                        else []
                    ),
                }
                for p in participants.values()
            ]

            counts_by_status: dict[str, int] = {}
            counts_by_track: dict[str, int] = {}
            for c in enriched_claims:
                counts_by_status[c["status"]] = counts_by_status.get(c["status"], 0) + 1
                if c["status"] != "merged":
                    counts_by_track[c["track"]] = counts_by_track.get(c["track"], 0) + 1

            over_eng_challenges = sum(
                1
                for acts in actions_by_claim.values()
                for a in acts
                if str(a["action"]) == "CHALLENGE"
                and str(a["challenge_reason"] or "") in ("over_engineering", "out_of_scope")
            )

            telemetry = {
                "independent_blind_merges": counts_by_status.get("merged", 0),
                "grounded_retractions": counts_by_status.get("retracted", 0),
                "refined_severity_or_track_without_dropping": sum(
                    1
                    for c in active_claims
                    if c["severity"] != c["original_severity"] or c["track"] != c["original_track"]
                ),
                "preserved_minority_count": len(preserved_minority),
                "stalemate_escalations": len(stalemate_claims),
                "over_engineering_or_scope_challenges": over_eng_challenges,
                "live_repro_verified_claims": sum(
                    1 for c in active_claims if c["highest_verification_tier"] == "live_repro"
                ),
                "certified_clean_seats": [p["seat"] for p in reveal_map if p["certified_clean"]],
            }

            markdown_report = _render_markdown_report(
                room=room,
                signoff_status=signoff_status,
                reveal_map=reveal_map,
                claims=enriched_claims,
                blocking_p0=blocking_p0,
                human_tradeoffs=human_tradeoffs,
                quick_wins=quick_wins,
                preserved_minority=preserved_minority,
                borda_ranking=borda_ranking,
                decision_tally=decision_tally,
                decision_vote_notes=decision_vote_notes,
                incomplete_seats=incomplete_seats,
                excluded_seats=excluded_seats,
                telemetry=telemetry,
                chair_notes=chair_notes.strip(),
            )

            verdict: dict[str, Any] = {
                "room_id": room_id,
                "title": str(room["title"]),
                "mode": str(room["mode"]),
                "phase": "finalized",
                "signoff_status": signoff_status,
                "forced_finalize": bool(force and incomplete_seats),
                "incomplete_participants": incomplete_seats,
                "excluded_participants": excluded_seats,
                "counts_by_status": counts_by_status,
                "counts_by_track": counts_by_track,
                "blocking_claim_ids": [c["claim_id"] for c in blocking_p0],
                "human_tradeoff_claim_ids": [c["claim_id"] for c in human_tradeoffs],
                "quick_win_claim_ids": [c["claim_id"] for c in quick_wins],
                "preserved_minority_claim_ids": [c["claim_id"] for c in preserved_minority],
                "stalemate_claim_ids": [c["claim_id"] for c in stalemate_claims],
                "borda_priority_ranking": borda_ranking,
                "decision_votes": decision_tally,
                "decision_vote_notes": decision_vote_notes,
                "telemetry": telemetry,
                "reveal_map": reveal_map,
                "claims": enriched_claims,
                "markdown_report": markdown_report,
            }
            conn.execute(
                "UPDATE rooms SET verdict_json = ? WHERE id = ?",
                (json.dumps(verdict, ensure_ascii=False), room_id),
            )
            return verdict

    def get_model_stats(self, *, limit_rooms: int = 200) -> dict[str, Any]:
        """Aggregate empirical per-model review quality metrics across historical rooms.

        Denominator rule (strict): `reviewed_claims` counts ONLY claims that received at least one
        substantive peer review action (or blind corroboration merge); multi-peer review of one
        claim counts once. Severity-only `REFINE` downgrades are NEVER counted as rejections.

        Same base model IDs across different thinking/reasoning intensities (whether encoded via
        explicit `reasoning_effort` or suffixes like `-max` / `-xhigh`) are consolidated into one
        top-level model row with a nested `reasoning_efforts` breakdown.
        """
        clamped = max(1, min(limit_rooms, 1000))
        with self._transaction(write=False) as conn:
            rooms = conn.execute(
                "SELECT * FROM rooms WHERE phase != 'blind' ORDER BY created_at DESC LIMIT ?",
                (clamped,),
            ).fetchall()

            effort_stats: dict[tuple[str, str], dict[str, Any]] = {}

            def _bucket(base_model: str, effort: str, raw_label: str) -> dict[str, Any]:
                key = (base_model, effort)
                if key not in effort_stats:
                    effort_stats[key] = {
                        "model": base_model,
                        "reasoning_effort": effort,
                        "_rooms": set(),
                        "_raw_models": set(),
                        "total_claims": 0,
                        "reviewed_claims": 0,
                        "retracted_claims": 0,
                        "refined_only_claims": 0,
                        "blind_convergence_hits": 0,
                        "live_repro_groundings": 0,
                        "challenges_issued": 0,
                        "challenges_upheld": 0,
                        "over_engineering_flagged": 0,
                        "clean_overrides": 0,
                        "clean_override_misses": 0,
                    }
                bucket = effort_stats[key]
                if raw_label:
                    bucket["_raw_models"].add(raw_label)
                return bucket

            total_reviewed = 0
            total_retracted = 0

            for room in rooms:
                rid = str(room["id"])
                participants = self._get_participants(conn, rid)
                identity_by_pid: dict[str, tuple[str, str, str]] = {}
                for pid, p in participants.items():
                    raw_model = str(p["model"] or "").strip()
                    explicit_effort = str(p["reasoning_effort"] or "").strip()
                    if raw_model:
                        base_model, effort = split_model_reasoning_effort(
                            raw_model, explicit_effort
                        )
                        raw_label = raw_model
                    else:
                        base_model = pid
                        effort = normalize_reasoning_effort(explicit_effort) or "default"
                        raw_label = pid
                    identity_by_pid[pid] = (base_model, effort, raw_label)

                for pid, part in participants.items():
                    if not int(part["blind_committed"]):
                        continue
                    b = _bucket(*identity_by_pid[pid])
                    b["_rooms"].add(rid)
                    if json.loads(part["clean_attestation_json"] or "[]"):
                        b["clean_overrides"] += 1

                actions_by_claim = self._load_claim_actions(conn, rid)
                merges_by_target = self._load_merges_by_target(conn, rid)
                claim_rows = conn.execute(
                    "SELECT * FROM claims WHERE room_id = ?", (rid,)
                ).fetchall()
                claim_by_id = {str(r["claim_id"]): r for r in claim_rows}
                merge_redirect = {
                    str(r["claim_id"]): str(r["merged_into_claim_id"])
                    for r in claim_rows
                    if r["merged_into_claim_id"] is not None
                }
                room_max_rounds = int(room["max_claim_rounds"] or 4)
                room_active_total = len(self._active_participants(participants))

                computed_by_cid: dict[
                    str, tuple[ClaimStatus, list[str], list[str], list[str], list[str], list[str]]
                ] = {}
                for row in claim_rows:
                    cid = str(row["claim_id"])
                    author_id = str(row["author_participant_id"])
                    merged_into = row["merged_into_claim_id"]
                    merged_children = merges_by_target.get(cid, [])
                    corrs = sorted(
                        {
                            str(ch["author_participant_id"])
                            for ch in merged_children
                            if str(ch["origin_phase"]) == "blind"
                            and str(ch["author_participant_id"]) != author_id
                        }
                    )
                    acts = actions_by_claim.get(cid, [])
                    st, chs, vfs, tds, prs = compute_claim_status(
                        author_id,
                        acts,
                        merged_into_claim_id=str(merged_into) if merged_into else None,
                        corroborator_ids=corrs,
                        max_claim_rounds=room_max_rounds,
                        active_participant_count=room_active_total,
                    )
                    computed_by_cid[cid] = (st, chs, vfs, tds, prs, corrs)

                room_has_verified_high = False
                for row in claim_rows:
                    cid = str(row["claim_id"])
                    author_id = str(row["author_participant_id"])
                    author_ident = identity_by_pid.get(author_id, (author_id, "default", author_id))
                    b = _bucket(*author_ident)
                    b["total_claims"] += 1

                    grounding = json.loads(row["grounding_json"])
                    b["live_repro_groundings"] += sum(
                        1 for g in grounding if g.get("tier") == "live_repro"
                    )

                    merged_into = row["merged_into_claim_id"]
                    acts = actions_by_claim.get(cid, [])
                    status, _, _, _, peer_reviewers, corroborators = computed_by_cid[cid]

                    if merged_into is not None and str(row["origin_phase"]) == "blind":
                        canon_cid = _resolve_merge_target(cid, merge_redirect)
                        canon_row = claim_by_id.get(canon_cid)
                        canon_status = (
                            computed_by_cid[canon_cid][0] if canon_cid in computed_by_cid else None
                        )
                        if (
                            canon_row is not None
                            and str(canon_row["author_participant_id"]) != author_id
                            and str(canon_row["origin_phase"]) == "blind"
                            and canon_status != "retracted"
                        ):
                            b["blind_convergence_hits"] += 1
                            b["reviewed_claims"] += 1
                            total_reviewed += 1
                    elif merged_into is None:
                        if corroborators and status != "retracted":
                            b["blind_convergence_hits"] += len(corroborators)
                        if peer_reviewers:
                            b["reviewed_claims"] += 1
                            total_reviewed += 1
                            if status == "retracted":
                                b["retracted_claims"] += 1
                                total_retracted += 1
                            elif str(row["severity"]) != str(row["original_severity"]) or str(
                                row["track"]
                            ) != str(row["original_track"]):
                                b["refined_only_claims"] += 1

                    if status == "verified" and str(row["severity"]) in ("P0", "P1"):
                        room_has_verified_high = True

                    # Track challenges issued, upheld, and over-engineering flags
                    # Exclude withdrawn challenges (where the challenger later CONCEDEd).
                    withdrawn_challenge_ids: set[int] = set()
                    open_challenges_by_actor: dict[str, list[int]] = {}
                    for a in acts:
                        aid = int(a["id"])
                        a_actor = str(a["actor_participant_id"])
                        a_kind = str(a["action"])
                        if a_actor == author_id:
                            continue
                        if a_kind == "CHALLENGE":
                            open_challenges_by_actor.setdefault(a_actor, []).append(aid)
                        elif a_kind == "CONCEDE":
                            withdrawn_challenge_ids.update(
                                open_challenges_by_actor.pop(a_actor, [])
                            )

                    retracted_by_ids = {
                        int(a["refuted_by_action_id"])
                        for a in acts
                        if str(a["action"]) == "CONCEDE"
                        and str(a["actor_participant_id"]) == author_id
                        and a["refuted_by_action_id"] is not None
                    }
                    for a in acts:
                        actor_id = str(a["actor_participant_id"])
                        actor_ident = identity_by_pid.get(
                            actor_id, (actor_id, "default", actor_id)
                        )
                        actor_b = _bucket(*actor_ident)
                        actor_b["live_repro_groundings"] += sum(
                            1 for g in a["grounding"] if g.get("tier") == "live_repro"
                        )
                        if str(a["action"]) == "CHALLENGE":
                            actor_b["challenges_issued"] += 1
                            if int(a["id"]) in withdrawn_challenge_ids:
                                continue
                            if int(a["id"]) in retracted_by_ids or (
                                status == "retracted" and not retracted_by_ids
                            ):
                                actor_b["challenges_upheld"] += 1
                            if str(a["challenge_reason"] or "") in (
                                "over_engineering",
                                "out_of_scope",
                            ):
                                b["over_engineering_flagged"] += 1

                if room_has_verified_high:
                    for pid, part in participants.items():
                        if json.loads(part["clean_attestation_json"] or "[]"):
                            _bucket(*identity_by_pid[pid])["clean_override_misses"] += 1

            grouped_efforts: dict[str, list[dict[str, Any]]] = {}
            for bucket in effort_stats.values():
                grouped_efforts.setdefault(str(bucket["model"]), []).append(bucket)

            additive_fields = (
                "total_claims",
                "reviewed_claims",
                "retracted_claims",
                "refined_only_claims",
                "blind_convergence_hits",
                "live_repro_groundings",
                "challenges_issued",
                "challenges_upheld",
                "over_engineering_flagged",
                "clean_overrides",
                "clean_override_misses",
            )

            models_out: list[dict[str, Any]] = []
            for base_model, buckets in grouped_efforts.items():
                buckets.sort(
                    key=lambda item: (
                        REASONING_EFFORT_ORDER.get(str(item["reasoning_effort"]), 50),
                        str(item["reasoning_effort"]),
                    )
                )
                model_rooms: set[str] = set()
                effort_rows: list[dict[str, Any]] = []
                totals: dict[str, int] = {field: 0 for field in additive_fields}

                for bucket in buckets:
                    model_rooms.update(bucket["_rooms"])
                    rev = int(bucket["reviewed_claims"])
                    ret = int(bucket["retracted_claims"])
                    effort_row: dict[str, Any] = {
                        "reasoning_effort": str(bucket["reasoning_effort"]),
                        "raw_models": sorted(bucket["_raw_models"]),
                        "rooms_participated": len(bucket["_rooms"]),
                        "rejection_rate": round((ret / rev) * 100, 2) if rev > 0 else 0.0,
                    }
                    for field in additive_fields:
                        val = int(bucket[field])
                        effort_row[field] = val
                        totals[field] += val
                    effort_rows.append(effort_row)

                total_rev = totals["reviewed_claims"]
                total_ret = totals["retracted_claims"]
                model_row: dict[str, Any] = {
                    "model": base_model,
                    "rooms_participated": len(model_rooms),
                    "total_claims": totals["total_claims"],
                    "reviewed_claims": total_rev,
                    "retracted_claims": total_ret,
                    "rejection_rate": (
                        round((total_ret / total_rev) * 100, 2) if total_rev > 0 else 0.0
                    ),
                    "refined_only_claims": totals["refined_only_claims"],
                    "blind_convergence_hits": totals["blind_convergence_hits"],
                    "live_repro_groundings": totals["live_repro_groundings"],
                    "challenges_issued": totals["challenges_issued"],
                    "challenges_upheld": totals["challenges_upheld"],
                    "over_engineering_flagged": totals["over_engineering_flagged"],
                    "clean_overrides": totals["clean_overrides"],
                    "clean_override_misses": totals["clean_override_misses"],
                    "reasoning_efforts": effort_rows,
                }
                models_out.append(model_row)

            models_out.sort(key=lambda m: (-m["reviewed_claims"], m["rejection_rate"], m["model"]))
            overall_rate = (
                round((total_retracted / total_reviewed) * 100, 2) if total_reviewed > 0 else 0.0
            )
            return {
                "rooms_scanned": len(rooms),
                "total_reviewed_claims": total_reviewed,
                "total_retracted_claims": total_retracted,
                "overall_rejection_rate_pct": overall_rate,
                "models": models_out,
            }

    def _collect_translatable_entities(
        self,
        conn: sqlite3.Connection,
        room: sqlite3.Row,
        *,
        include_blind: bool = False,
    ) -> list[tuple[TranslationEntityType, str, dict[str, Any], str]]:
        room_id = str(room["id"])
        phase = str(room["phase"])
        entities: list[tuple[TranslationEntityType, str, dict[str, Any], str]] = []

        room_fields = _extract_room_fields(room)
        entities.append(("room", room_id, room_fields, _source_hash(room_fields)))

        if phase != "blind" or include_blind:
            claim_rows = conn.execute(
                "SELECT * FROM claims WHERE room_id = ? ORDER BY created_seq",
                (room_id,),
            ).fetchall()
            for row in claim_rows:
                cf = _extract_claim_fields(row)
                entities.append(("claim", str(row["claim_id"]), cf, _source_hash(cf)))

            action_rows = conn.execute(
                "SELECT * FROM actions WHERE room_id = ? ORDER BY id",
                (room_id,),
            ).fetchall()
            for row in action_rows:
                af = _extract_action_fields(row)
                entities.append(("action", str(row["id"]), af, _source_hash(af)))

        if room["verdict_json"]:
            verdict = json.loads(room["verdict_json"])
            vf = _extract_verdict_fields(verdict)
            if vf["markdown_report"]:
                entities.append(("verdict", "final", vf, _source_hash(vf)))

        return entities

    def _load_translations_map(
        self,
        conn: sqlite3.Connection,
        room_id: str,
        target_lang: str,
    ) -> dict[tuple[str, str], sqlite3.Row]:
        rows = conn.execute(
            """
            SELECT * FROM translations
            WHERE room_id = ? AND target_lang = ?
            """,
            (room_id, target_lang),
        ).fetchall()
        return {(str(r["entity_type"]), str(r["entity_id"])): r for r in rows}

    def _evaluate_translations(
        self,
        entities: list[tuple[TranslationEntityType, str, dict[str, Any], str]],
        existing: dict[tuple[str, str], sqlite3.Row],
        target_lang: str,
        *,
        force: bool = False,
    ) -> tuple[list[dict[str, Any]], dict[str, Any]]:
        pending: list[dict[str, Any]] = []
        translated_count = 0
        skipped_native_count = 0
        translator_models: set[str] = set()

        for entity_type, entity_id, fields, src_hash in entities:
            cached = existing.get((entity_type, entity_id))
            if cached is not None and str(cached["source_hash"]) == src_hash:
                translated_count += 1
                if cached["translator_model"]:
                    translator_models.add(str(cached["translator_model"]))
                continue
            if not force and not _needs_translation(fields, target_lang):
                skipped_native_count += 1
                continue
            pending.append(
                {
                    "entity_type": entity_type,
                    "entity_id": entity_id,
                    "source_hash": src_hash,
                    "fields": fields,
                }
            )

        status = {
            "target_lang": target_lang,
            "translated_count": translated_count,
            "pending_count": len(pending),
            "skipped_native_count": skipped_native_count,
            "translator_models": sorted(translator_models),
        }
        return pending, status

    def pull_pending_translations(
        self,
        *,
        room_id: str,
        target_lang: str = "",
        include_blind: bool = False,
        limit: int = 40,
        force: bool = False,
    ) -> dict[str, Any]:
        """Pull untranslated or stale entries for an external side-channel translator sub-agent."""
        clamped_limit = max(1, min(limit, 200))
        with self._transaction(write=False) as conn:
            room = self._get_room(conn, room_id)
            lang = target_lang.strip() or str(room["translation_lang"] or "zh-CN")
            phase = str(room["phase"])
            entities = self._collect_translatable_entities(conn, room, include_blind=include_blind)
            existing = self._load_translations_map(conn, room_id, lang)
            pending, status = self._evaluate_translations(entities, existing, lang, force=force)
            batch = pending[:clamped_limit]

            room_finalized = phase == "finalized"
            if batch:
                instruction = (
                    f"Translate these {len(batch)} item(s) faithfully into `{lang}` while keeping "
                    "code identifiers, file paths, symbols, commands, error codes, JSON keys, and "
                    "list lengths intact. Call room_translation_push(...) next. NEVER echo claim "
                    "content back into your final reply."
                )
            elif room_finalized:
                instruction = (
                    "All items are translated and this room is finalized. Exit now and reply "
                    f"ONLY with a single-line summary (e.g. 'Translated {status['translated_count']} "
                    f"items to {lang} for {room_id}')."
                )
            else:
                instruction = (
                    "No pending items right now and room is still active. Poll again with "
                    "`wait_seconds=20` or exit once idle limit is reached."
                )

            return {
                "room_id": room_id,
                "phase": phase,
                "room_finalized": room_finalized,
                "target_lang": lang,
                "seq": int(room["seq"]),
                "translation_seq": int(room["translation_seq"] or 0),
                "pending": batch,
                "has_more": len(pending) > len(batch),
                "status": status,
                "instruction": instruction,
            }

    def save_translations(
        self,
        *,
        room_id: str,
        items: list[TranslationItemInput],
        target_lang: str = "",
        translator_model: str = "",
    ) -> dict[str, Any]:
        """Persist side-channel translation overlays without touching room seq or peer views."""
        if not items:
            raise DeliberationError("INVALID_INPUT", "items must contain at least one translation.")

        clean_model = translator_model.strip()
        now = time.time()
        with self._transaction(write=True) as conn:
            room = self._get_room(conn, room_id)
            lang = target_lang.strip() or str(room["translation_lang"] or "zh-CN")
            entities = self._collect_translatable_entities(conn, room, include_blind=True)
            valid_hashes: dict[tuple[str, str], str] = {
                (etype, eid): shash for etype, eid, _fields, shash in entities
            }

            saved = 0
            stale_skipped = 0
            for item in items:
                key = (item.entity_type, item.entity_id)
                current_hash = valid_hashes.get(key)
                if current_hash is None:
                    raise DeliberationError(
                        "TRANSLATION_TARGET_NOT_FOUND",
                        f"Entity ({item.entity_type}, {item.entity_id}) does not exist in room '{room_id}'.",
                    )
                if item.source_hash and item.source_hash != current_hash:
                    stale_skipped += 1
                    continue
                conn.execute(
                    """
                    INSERT INTO translations (
                        room_id, entity_type, entity_id, target_lang,
                        source_hash, fields_json, translator_model, updated_at
                    ) VALUES (?, ?, ?, ?, ?, ?, ?, ?)
                    ON CONFLICT(room_id, entity_type, entity_id, target_lang) DO UPDATE SET
                        source_hash = excluded.source_hash,
                        fields_json = excluded.fields_json,
                        translator_model = excluded.translator_model,
                        updated_at = excluded.updated_at
                    """,
                    (
                        room_id,
                        item.entity_type,
                        item.entity_id,
                        lang,
                        current_hash,
                        json.dumps(item.fields, ensure_ascii=False),
                        clean_model,
                        now,
                    ),
                )
                saved += 1

            t_seq = int(room["translation_seq"] or 0)
            if saved > 0:
                t_seq += 1
                conn.execute(
                    "UPDATE rooms SET translation_seq = ? WHERE id = ?",
                    (t_seq, room_id),
                )

            existing = self._load_translations_map(conn, room_id, lang)
            _pending, status = self._evaluate_translations(entities, existing, lang, force=False)
            return {
                "room_id": room_id,
                "target_lang": lang,
                "saved": saved,
                "stale_skipped": stale_skipped,
                "translation_seq": t_seq,
                "status": status,
            }

    def get_viewer_snapshot(self, *, room_id: str, god_mode: bool = True) -> dict[str, Any]:
        """Read-only snapshot tailored for the human Live Blackboard Web UI.

        Defaults to `god_mode=True` (human omniscient view) while never mutating DB state
        and never weakening agent-side commit-reveal locking.
        """
        with self._transaction(write=False) as conn:
            room = self._get_room(conn, room_id)
            participants = self._get_participants(conn, room_id)
            phase = str(room["phase"])
            reveal = god_mode or (not bool(room["anonymous"])) or phase == "finalized"
            active_participants = self._active_participants(participants)
            active_ids = set(active_participants.keys())
            total = len(active_participants)
            excluded_count = len(participants) - total
            committed = sum(int(p["blind_committed"]) for p in active_participants.values())
            max_claim_rounds = int(room["max_claim_rounds"] or 4)
            target_lang = str(room["translation_lang"] or "")

            seats_out: list[dict[str, Any]] = []
            for pid, p in participants.items():
                attestations = json.loads(p["clean_attestation_json"] or "[]")
                cnt_row = conn.execute(
                    "SELECT COUNT(*) AS cnt FROM claims WHERE room_id = ? AND author_participant_id = ?",
                    (room_id, pid),
                ).fetchone()
                act_row = conn.execute(
                    "SELECT COUNT(*) AS cnt FROM actions WHERE room_id = ? AND actor_participant_id = ?",
                    (room_id, pid),
                ).fetchone()
                seats_out.append(
                    {
                        "seat": str(p["seat"]),
                        "participant_id": str(p["participant_id"]) if reveal else None,
                        "model": str(p["model"]) if reveal else None,
                        "reasoning_effort": str(p["reasoning_effort"] or "") if reveal else None,
                        "role": str(p["role"]) if reveal else None,
                        "stance": str(p["stance"]) if reveal else None,
                        "blind_committed": bool(p["blind_committed"]),
                        "blind_score": p["blind_score"],
                        "blind_summary": p["blind_summary"]
                        if (phase != "blind" or god_mode)
                        else None,
                        "certified_clean": bool(attestations),
                        "excluded": p["excluded_at"] is not None,
                        "cross_exam_done": bool(p["cross_exam_done"]),
                        "cross_exam_score": p["cross_exam_score"],
                        "claim_count": int(cnt_row["cnt"]),
                        "action_count": int(act_row["cnt"]),
                    }
                )

            claims_visible = phase != "blind" or god_mode
            claims_out: list[dict[str, Any]] = []
            feed_out: list[dict[str, Any]] = []
            verdict = json.loads(room["verdict_json"]) if room["verdict_json"] else None

            translations_map: dict[tuple[str, str], sqlite3.Row] = {}
            translation_status: dict[str, Any] | None = None
            if target_lang:
                translations_map = self._load_translations_map(conn, room_id, target_lang)
                visible_entities = self._collect_translatable_entities(
                    conn, room, include_blind=claims_visible
                )
                _, translation_status = self._evaluate_translations(
                    visible_entities, translations_map, target_lang, force=False
                )

            def _matched_translation(
                entity_type: str, entity_id: str, fields: dict[str, Any]
            ) -> tuple[dict[str, Any] | None, str]:
                if not target_lang:
                    return None, ""
                cached = translations_map.get((entity_type, entity_id))
                if cached is None or str(cached["source_hash"]) != _source_hash(fields):
                    return None, ""
                return json.loads(cached["fields_json"]), str(cached["translator_model"] or "")

            room_tr, _room_tr_model = _matched_translation(
                "room", room_id, _extract_room_fields(room)
            )

            if claims_visible:
                actions_by_claim = self._load_claim_actions(conn, room_id)
                merges_by_target = self._load_merges_by_target(conn, room_id)
                claim_rows = conn.execute(
                    "SELECT * FROM claims WHERE room_id = ? ORDER BY created_seq",
                    (room_id,),
                ).fetchall()

                for row in claim_rows:
                    cid = str(row["claim_id"])
                    author_id = str(row["author_participant_id"])
                    merged_into = (
                        str(row["merged_into_claim_id"]) if row["merged_into_claim_id"] else None
                    )
                    merged_children = merges_by_target.get(cid, [])
                    corroborators = sorted(
                        {
                            str(ch["author_participant_id"])
                            for ch in merged_children
                            if str(ch["origin_phase"]) == "blind"
                            and str(ch["author_participant_id"]) != author_id
                        }
                    )
                    acts = actions_by_claim.get(cid, [])
                    status, challengers, verifiers, tradeoffs, peer_reviewers = (
                        compute_claim_status(
                            author_id,
                            acts,
                            merged_into_claim_id=merged_into,
                            corroborator_ids=corroborators,
                            max_claim_rounds=max_claim_rounds,
                            active_participant_count=total,
                        )
                    )
                    grounding = json.loads(row["grounding_json"])
                    corroborated_grounding = [
                        {
                            "from_claim_id": str(ch["claim_id"]),
                            "from_label": self._display_actor_label(
                                room,
                                participants,
                                str(ch["author_participant_id"]),
                                force_reveal=reveal,
                            ),
                            "grounding": json.loads(ch["grounding_json"]),
                        }
                        for ch in merged_children
                    ]
                    all_g: list[list[dict[str, Any]]] = [grounding]
                    for mg in corroborated_grounding:
                        all_g.append(mg["grounding"])
                    for a in acts:
                        if str(a["action"]) == "VERIFY":
                            all_g.append(a["grounding"])
                    support_count, consensus_ratio, consensus_tier = _consensus_metrics(
                        author_id=author_id,
                        status=status,
                        verifiers=verifiers,
                        corroborators=corroborators,
                        committed_total=total,
                        active_participant_ids=active_ids,
                    )
                    claim_tr, claim_tr_model = _matched_translation(
                        "claim", cid, _extract_claim_fields(row)
                    )
                    if claim_tr is not None and claim_tr_model:
                        claim_tr = {**claim_tr, "translator_model": claim_tr_model}

                    acts_out: list[dict[str, Any]] = []
                    for a in acts:
                        act_tr, _ = _matched_translation(
                            "action", str(a["id"]), _extract_action_fields(a)
                        )
                        acts_out.append(
                            {
                                "id": int(a["id"]),
                                "seq": int(a["seq"]),
                                "actor_label": self._display_actor_label(
                                    room,
                                    participants,
                                    str(a["actor_participant_id"]),
                                    force_reveal=reveal,
                                ),
                                "action": str(a["action"]),
                                "challenge_reason": a["challenge_reason"],
                                "note": str(a["note"]),
                                "note_translated": (
                                    str(act_tr["note"])
                                    if act_tr and isinstance(act_tr.get("note"), str)
                                    else None
                                ),
                                "grounding": a["grounding"],
                                "refuted_by_action_id": a["refuted_by_action_id"],
                                "target_claim_id": a["target_claim_id"],
                                "created_at": float(a["created_at"]),
                            }
                        )

                    claims_out.append(
                        {
                            "claim_id": cid,
                            "kind": str(row["kind"]),
                            "severity": str(row["severity"]),
                            "original_severity": str(row["original_severity"]),
                            "track": str(row["track"]),
                            "effort": str(row["effort"]),
                            "confidence": float(row["confidence"]),
                            "highest_verification_tier": _highest_tier(all_g),
                            "consensus_support": support_count,
                            "consensus_ratio": consensus_ratio,
                            "consensus_tier": consensus_tier,
                            "status": status,
                            "stalemate": _is_stalemate(
                                status, author_id, acts, max_claim_rounds, challengers
                            ),
                            "merged_into_claim_id": merged_into,
                            "merged_from_claims": [str(ch["claim_id"]) for ch in merged_children],
                            "independent_blind_convergers": len(corroborators)
                            + (1 if str(row["origin_phase"]) == "blind" and not merged_into else 0),
                            "title": str(row["title"]),
                            "statement": str(row["statement"]),
                            "translation": claim_tr,
                            "author_label": self._display_actor_label(
                                room, participants, author_id, force_reveal=reveal
                            ),
                            "author_seat": str(participants[author_id]["seat"]),
                            "grounding": grounding,
                            "corroborated_grounding": corroborated_grounding,
                            "options": json.loads(row["options_json"]),
                            "mitigation": str(row["mitigation"]),
                            "origin_phase": str(row["origin_phase"]),
                            "peer_review_count": len(peer_reviewers),
                            "actions": acts_out,
                        }
                    )

                claims_out.sort(
                    key=lambda c: (
                        1 if c["status"] in ("retracted", "merged") else 0,
                        0 if c["status"] == "contested" else 1,
                        SEVERITY_ORDER.get(c["severity"], 9),
                        TRACK_ORDER.get(c["track"], 9),
                        -c["consensus_support"],
                        c["claim_id"],
                    )
                )

                recent_rows = conn.execute(
                    "SELECT * FROM actions WHERE room_id = ? ORDER BY seq DESC LIMIT 12",
                    (room_id,),
                ).fetchall()
                for a in recent_rows:
                    act_tr, _ = _matched_translation(
                        "action", str(a["id"]), _extract_action_fields(a)
                    )
                    feed_out.append(
                        {
                            "id": int(a["id"]),
                            "seq": int(a["seq"]),
                            "claim_id": str(a["claim_id"]),
                            "action": str(a["action"]),
                            "challenge_reason": a["challenge_reason"],
                            "actor_label": self._display_actor_label(
                                room,
                                participants,
                                str(a["actor_participant_id"]),
                                force_reveal=reveal,
                            ),
                            "note": str(a["note"]),
                            "note_translated": (
                                str(act_tr["note"])
                                if act_tr and isinstance(act_tr.get("note"), str)
                                else None
                            ),
                            "created_at": float(a["created_at"]),
                        }
                    )

            verdict_out: dict[str, Any] | None = None
            if verdict:
                v_tr, _ = _matched_translation("verdict", "final", _extract_verdict_fields(verdict))
                verdict_out = {
                    "signoff_status": verdict["signoff_status"],
                    "borda_priority_ranking": verdict.get("borda_priority_ranking", []),
                    "decision_votes": verdict.get("decision_votes", {}),
                    "telemetry": verdict.get("telemetry", {}),
                    "markdown_report": verdict.get("markdown_report", ""),
                    "markdown_report_translated": (
                        str(v_tr["markdown_report"])
                        if v_tr and isinstance(v_tr.get("markdown_report"), str)
                        else None
                    ),
                }

            return {
                "room_id": room_id,
                "title": str(room["title"]),
                "topic": str(room["topic"]),
                "room_translation": room_tr,
                "translation_lang": target_lang,
                "translation_seq": int(room["translation_seq"] or 0),
                "translation_status": translation_status,
                "mode": str(room["mode"]),
                "phase": phase,
                "anonymous": bool(room["anonymous"]),
                "god_mode": god_mode,
                "identities_revealed": reveal,
                "claims_visible": claims_visible,
                "threat_model": str(room["threat_model"] or ""),
                "non_goals": json.loads(room["non_goals_json"] or "[]"),
                "max_claim_rounds": max_claim_rounds,
                "context_paths": json.loads(room["context_paths_json"]),
                "seq": int(room["seq"]),
                "created_at": float(room["created_at"]),
                "progress": {
                    "participants_total": total,
                    "blind_committed": committed,
                    "cross_exam_done": sum(
                        int(p["cross_exam_done"]) for p in active_participants.values()
                    ),
                    "excluded_participants": excluded_count,
                },
                "seats": seats_out,
                "claims": claims_out,
                "recent_feed": feed_out,
                "verdict": verdict_out,
            }


def _render_markdown_report(
    *,
    room: sqlite3.Row,
    signoff_status: SignoffStatus,
    reveal_map: list[dict[str, Any]],
    claims: list[dict[str, Any]],
    blocking_p0: list[dict[str, Any]],
    human_tradeoffs: list[dict[str, Any]],
    quick_wins: list[dict[str, Any]],
    preserved_minority: list[dict[str, Any]],
    borda_ranking: list[dict[str, Any]],
    decision_tally: dict[str, dict[str, list[str]]],
    decision_vote_notes: dict[str, list[dict[str, str]]],
    incomplete_seats: list[str],
    excluded_seats: list[str],
    telemetry: dict[str, Any],
    chair_notes: str,
) -> str:
    threat_model = str(room["threat_model"] or "")
    non_goals: list[str] = json.loads(room["non_goals_json"] or "[]")
    lines: list[str] = [
        f"# Deliberation Verdict: {room['title']}",
        "",
        f"- **Room ID**: `{room['id']}`",
        f"- **Mode**: `{room['mode']}`",
        f"- **Sign-off Gate**: **{signoff_status}**",
    ]
    if threat_model:
        lines.append(f"- **Threat Model**: {threat_model}")
    if non_goals:
        lines.append(f"- **Non-Goals**: {'; '.join(non_goals)}")
    if incomplete_seats:
        lines.append(
            f"- **Forced Finalization (Incomplete Cross-Exam)**: {', '.join(f'`{s}`' for s in incomplete_seats)}"
        )
    if excluded_seats:
        lines.append(
            f"- **Excluded on Early Unlock**: {', '.join(f'`{s}`' for s in excluded_seats)}"
        )

    lines.extend(
        [
            "",
            "## 1. Seat Reveal, Stances & Score Evolution",
            "",
            "| Seat | Participant | Model | Stance | Role | Blind | Post-Exam | Clean Override |",
            "|---|---|---|---|---|---:|---:|---|",
        ]
    )
    for p in reveal_map:
        b_score = f"{p['blind_score']:.1f}" if p["blind_score"] is not None else "-"
        if p.get("excluded"):
            c_score = "excluded"
        elif not p.get("cross_exam_done"):
            c_score = "incomplete"
        else:
            c_score = f"{p['cross_exam_score']:.1f}" if p["cross_exam_score"] is not None else "-"
        model_cell = p["model"] or "-"
        if p.get("reasoning_effort"):
            model_cell = (
                f"{p['model']} ({p['reasoning_effort']})"
                if p["model"]
                else f"({p['reasoning_effort']})"
            )
        lines.append(
            f"| {p['seat']} | `{p['participant_id']}` | {model_cell} | "
            f"`{p['stance']}` | {p['role'] or '-'} | {b_score} | {c_score} | "
            f"{'yes' if p['certified_clean'] else '-'} |"
        )

    lines.extend(
        [
            "",
            "## 2. Full Claim Disposition Ledger (Zero-Dropping Accounting)",
            "",
            "| ID | Author | Kind | Track | Effort | Tier | Consensus | Severity | Status | Title |",
            "|---|---|---|---|---|---|---|---|---|---|",
        ]
    )
    for c in claims:
        author = c["author"]
        who = f"{author['seat']} ({author.get('participant_id', '')})"
        sev = (
            c["severity"]
            if c["severity"] == c["original_severity"]
            else f"{c['original_severity']}→{c['severity']}"
        )
        status_cell = (
            f"merged→{c['merged_into_claim_id']}"
            if c["merged_into_claim_id"]
            else (f"{c['status']} (STALEMATE)" if c["stalemate"] else c["status"])
        )
        lines.append(
            f"| {c['claim_id']} | {who} | `{c['kind']}` | `{c['track']}` | `{c['effort']}` | "
            f"`{c['highest_verification_tier']}` | `{c['consensus_ratio']}` ({c['consensus_tier']}) | "
            f"`{sev}` | `{status_cell}` | {c['title']} |"
        )

    if borda_ranking:
        lines.extend(
            [
                "",
                "## 3. Priority Ranking (Borda Count — Peer-Only vs All-Seat)",
                "",
                "| Rank | Claim | Peer-Only Borda | All-Seat Borda | Self-Bias Flag | Votes |",
                "|---:|---|---:|---:|---|---|",
            ]
        )
        for idx, row in enumerate(borda_ranking, start=1):
            flag = "SELF-ONLY" if row["self_only"] else "-"
            lines.append(
                f"| {idx} | `{row['claim_id']}` {row['title']} | **{row['peer_only_borda']}** | "
                f"{row['all_seat_borda']} | {flag} | {', '.join(row['votes'])} |"
            )

    if decision_tally:
        lines.extend(["", "## 4. Decision Option Votes", ""])
        for cid, tally in sorted(decision_tally.items()):
            lines.append(f"### `{cid}`")
            for opt, voters in sorted(tally.items(), key=lambda x: (-len(x[1]), x[0])):
                lines.append(f"- **{opt}** ({len(voters)}): {', '.join(voters)}")
            for note_entry in decision_vote_notes.get(cid, []):
                lines.append(
                    f"  - Note ({note_entry['voter']} on **{note_entry['option']}**): "
                    f"{note_entry['note']}"
                )

    def _append_claim_block(heading: str, subset: list[dict[str, Any]]) -> None:
        lines.extend(["", f"## {heading}", ""])
        if not subset:
            lines.append("_None._")
            return
        for c in subset:
            author = c["author"]
            who = f"{author['seat']} ({author.get('participant_id', '')})"
            converge_note = (
                f" · **independent_blind_hits={c['independent_blind_convergers']}** "
                f"(merged: {', '.join(c['merged_from_claims'])})"
                if c["merged_from_claims"]
                else ""
            )
            stalemate_note = " · **STALEMATE**" if c["stalemate"] else ""
            lines.append(
                f"### [{c['claim_id']}] `{c['severity']}` · `{c['track']}` · `{c['kind']}` · "
                f"`{c['status']}` (`{c['consensus_ratio']}`, tier `{c['highest_verification_tier']}`, "
                f"effort `{c['effort']}`, conf `{c['confidence']:.2f}`){stalemate_note} — {c['title']}"
            )
            lines.append(f"- **Author**: {who} (`{c['origin_phase']}`){converge_note}")
            lines.append(f"- **Statement**: {c['statement']}")
            refs = "; ".join(
                f"`{g['type']}[{g.get('tier', 'static')}]` `{g['ref']}`: {g['detail']}"
                for g in c["grounding"]
            )
            lines.append(f"- **Grounding**: {refs}")
            if c["options"]:
                opt_parts: list[str] = []
                for o in c["options"]:
                    marker = "**" if o.get("recommended") else ""
                    src_tag = f" [from {o['from_claim_id']}]" if o.get("from_claim_id") else ""
                    opt_parts.append(
                        f"{marker}{o['option']}{marker}{src_tag} (+{o['pros']} / -{o['cons']})"
                    )
                lines.append(f"- **Options**: {'; '.join(opt_parts)}")
            if c["mitigation"]:
                lines.append(f"- **Mitigation / Action**: {c['mitigation']}")
            if c["verifiers"]:
                lines.append(f"- **Verified by**: {', '.join(c['verifiers'])}")
            if c["active_challengers"]:
                lines.append(f"- **Unresolved Challenges**: {', '.join(c['active_challengers'])}")
            for act in c["actions"]:
                extra = []
                if act.get("challenge_reason"):
                    extra.append(f"reason={act['challenge_reason']}")
                if act["refuted_by_action_id"] is not None:
                    extra.append(f"refuted_by=#{act['refuted_by_action_id']}")
                if act["target_claim_id"] is not None:
                    extra.append(f"target={act['target_claim_id']}")
                tag = f" [{', '.join(extra)}]" if extra else ""
                lines.append(
                    f"  - `#{act['id']} {act['action']}` by {act['actor']}{tag}: {act['note']}"
                )
            lines.append("")

    _append_claim_block("5. Blocking Items (Must Resolve Before Go)", blocking_p0)

    verified_main = [
        c
        for c in claims
        if c["status"] == "verified" and c["track"] in ("correctness", "architecture")
    ]
    _append_claim_block("6. Verified Consensus (Correctness & Architecture Tracks)", verified_main)
    _append_claim_block("7. Quick Wins Track (Low-Risk, Do Not Bury in P2)", quick_wins)

    contested = [c for c in claims if c["status"] == "contested" and c not in blocking_p0]
    _append_claim_block("8. Remaining Contested Claims", contested)
    _append_claim_block("9. Trade-offs Requiring Human Decision", human_tradeoffs)
    _append_claim_block(
        "10. Preserved Unilateral / Minority Findings (Unexamined by Peers)", preserved_minority
    )

    assumptions = [
        c
        for c in claims
        if c["kind"] == "ASSUMPTION" and c["status"] not in ("retracted", "merged")
    ]
    _append_claim_block("11. Explicit Assumptions & Guardrails", assumptions)

    retracted = [c for c in claims if c["status"] == "retracted"]
    _append_claim_block("12. Retracted / Factually Disproven Claims", retracted)

    lines.extend(
        [
            "",
            "## 13. Anti-Conformity & Deliberation Telemetry",
            "",
            f"- Independent blind convergences (merged duplicates): `{telemetry['independent_blind_merges']}`",
            f"- Factually grounded retractions: `{telemetry['grounded_retractions']}`",
            f"- Severity/track refinements without dropping facts: `{telemetry['refined_severity_or_track_without_dropping']}`",
            f"- Preserved unilateral minority findings: `{telemetry['preserved_minority_count']}`",
            f"- Stalemate circuit-breaker escalations: `{telemetry['stalemate_escalations']}`",
            f"- Over-engineering / out-of-scope challenges: `{telemetry['over_engineering_or_scope_challenges']}`",
            f"- Claims verified at `live_repro` tier: `{telemetry['live_repro_verified_claims']}`",
        ]
    )

    if chair_notes:
        lines.extend(["", "## 14. Chair Notes", "", chair_notes])

    return "\n".join(lines).strip() + "\n"
