"""SQLite WAL-backed commit-reveal ledger facade orchestrating db, state_machine, verdict, and translation."""

from __future__ import annotations

import hashlib
import json
import random
import secrets
import sqlite3
import time
from collections.abc import Iterator, Mapping
from contextlib import contextmanager
from pathlib import Path
from typing import Any

from deliberation_mcp.db import (
    COLUMN_UPGRADES,
    DEFAULT_DB_PATH,
    POST_UPGRADE_INDEX_SQL,
    SCHEMA_SQL,
    connect_sqlite,
    default_db_path,
    init_schema,
    transaction,
)
from deliberation_mcp.models import (
    DEFAULT_RUBRICS,
    SEVERITY_ORDER,
    STANCE_GUIDANCE,
    TRACK_ORDER,
    VALID_HUMAN_DECISIONS,
    ActionType,
    BatchActionInput,
    BoardDetailLevel,
    ChallengeReason,
    ClaimInput,
    ClaimStatus,
    DecisionOption,
    DecisionVoteInput,
    DeliberationError,
    Grounding,
    HumanDecisionInput,
    ParticipantSpec,
    RoomMode,
    RoomPhase,
    Severity,
    Stance,
    Track,
    TranslationEntityType,
    TranslationItemInput,
    validate_grounding_tiers,
)
from deliberation_mcp.state_machine import (
    ClaimView,
    compute_claim_status,
    derive_claim_view,
    latin_square_order,
    merge_decision_options,
    normalize_option_choice,
    resolve_merge_target,
    seat_label,
)
from deliberation_mcp.translation import (
    build_translator_brief,
    extract_action_fields,
    extract_claim_fields,
    extract_room_fields,
    extract_verdict_fields,
    fields_needing_translation,
    needs_translation,
    render_translated_markdown_report,
    source_hash,
    validate_translation_fields,
)
from deliberation_mcp.verdict import (
    DEFAULT_MIN_SAMPLE_THRESHOLD,
    FIXED_BORDA_TOP_N,
    REASONING_EFFORT_ORDER,
    compute_borda_and_decision_votes,
    compute_model_stats,
    evaluate_signoff_gate,
    normalize_model_id,
    normalize_reasoning_effort,
    render_markdown_report,
    split_model_reasoning_effort,
    wilson_ci_95,
)

__all__ = [
    "COLUMN_UPGRADES",
    "DEFAULT_DB_PATH",
    "DEFAULT_MIN_SAMPLE_THRESHOLD",
    "FIXED_BORDA_TOP_N",
    "POST_UPGRADE_INDEX_SQL",
    "REASONING_EFFORT_ORDER",
    "SCHEMA_SQL",
    "ClaimView",
    "DeliberationStore",
    "compute_claim_status",
    "default_db_path",
    "derive_claim_view",
    "normalize_model_id",
    "normalize_reasoning_effort",
    "split_model_reasoning_effort",
    "wilson_ci_95",
]

COMPACT_STATEMENT_PREVIEW_CHARS = 280
LONG_TOPIC_WARNING_CHARS = 600


def _truncate_preview(text: str, limit: int = COMPACT_STATEMENT_PREVIEW_CHARS) -> str:
    collapsed = " ".join(text.split())
    if len(collapsed) <= limit:
        return collapsed
    return collapsed[: limit - 1].rstrip() + "…"


def _build_dispatch_brief(room_id: str, participant_id: str) -> str:
    """Build a strictly neutral, zero-leakage blind-review dispatch prompt for one seat."""
    return (
        f"You are an independent reviewer in deliberation room `{room_id}` "
        f"(your `participant_id`: `{participant_id}`).\n"
        f"1. Call `room_brief(room_id='{room_id}', participant_id='{participant_id}')` first to "
        "read the topic, scope, and rubric.\n"
        "2. Investigate independently and freely across the codebase/context using your own tools; "
        "follow evidence wherever it leads.\n"
        f"3. Call `room_commit_blind(room_id='{room_id}', participant_id='{participant_id}', "
        "summary=..., claims=[...], score=...)` with concrete grounding anchors tagged with honest "
        "`tier` ('static' | 'mock_test' | 'live_repro'; use empirical `type` like 'cmd_output' or "
        "'test_output' for mock_test/live_repro). If zero material issues exist, pass `claims=[]` "
        "with >=2 grounded `clean_attestation` anchors.\n"
        "4. Stop after committing your blind review and wait for Phase 2 cross-examination."
    )


def _compute_setup_warnings(
    *,
    topic: str,
    participants: list[ParticipantSpec],
) -> list[str]:
    warnings: list[str] = []
    if len(topic) > LONG_TOPIC_WARNING_CHARS:
        warnings.append(
            f"Topic is {len(topic)} chars (>{LONG_TOPIC_WARNING_CHARS}); long topics risk "
            "hypothesis anchoring. Prefer a concise, neutral problem statement and let reviewers "
            "discover details independently."
        )

    attack_count = sum(1 for p in participants if p.stance in ("red_team", "skeptic"))
    advocate_count = sum(1 for p in participants if p.stance == "advocate")
    if attack_count >= 2 and advocate_count == 0:
        warnings.append(
            f"Unbalanced attack stances ({attack_count} red_team/skeptic, 0 advocate). Default "
            "best practice is heterogeneous models with uniform stance='neutral' and empty role; "
            "if assigning stances for complex designs, prefer symmetric tension "
            "(neutral + red_team + advocate) with cross-room rotation."
        )

    distinct_roles = {p.role.strip().lower() for p in participants if p.role.strip()}
    if len(distinct_roles) >= 2:
        warnings.append(
            f"Distinct non-empty roles assigned across participants ({len(distinct_roles)} lenses). "
            "Orthogonal domain splits can weaken independent blind convergence; room_brief treats "
            "roles strictly as non-binding focus lenses rather than domain walls. Leaving role "
            "empty with uniform stance='neutral' is recommended for most reviews."
        )
    return warnings


class DeliberationStore:
    """Process-safe SQLite WAL store for multi-agent commit-reveal deliberation rooms."""

    def __init__(self, db_path: Path | str | None = None) -> None:
        self.db_path = Path(db_path).expanduser() if db_path is not None else default_db_path()
        self.db_path.parent.mkdir(parents=True, exist_ok=True)
        init_schema(self.db_path)

    def _connect(self) -> sqlite3.Connection:
        return connect_sqlite(self.db_path)

    @contextmanager
    def _transaction(self, *, write: bool = True) -> Iterator[sqlite3.Connection]:
        with transaction(self.db_path, write=write) as conn:
            yield conn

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
            canon = resolve_merge_target(str(row["claim_id"]), redirect)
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
        seat_assignments = [(spec, seat_label(idx)) for idx, spec in enumerate(ordered)]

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

        translator_brief = build_translator_brief(room_id, cleaned_lang) if cleaned_lang else None
        dispatch_briefs = {spec.id: _build_dispatch_brief(room_id, spec.id) for spec in participants}
        setup_warnings = _compute_setup_warnings(topic=clean_topic, participants=participants)

        return {
            "room_id": room_id,
            "title": clean_title,
            "mode": mode,
            "phase": "blind",
            "anonymous": anonymous,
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
            "dispatch_briefs": dispatch_briefs,
            "setup_warnings": setup_warnings,
            "translator_brief": translator_brief,
            "next_step": (
                "1) Share `board_url` with the human if present. "
                "2) Forward `dispatch_briefs[participant_id]` verbatim to each participant "
                "(zero seat-mapping or hypothesis leakage). "
                "3) Optional side-channel translation: run an isolated translator sub-agent with "
                "`translator_brief` (checkpoint-burst after unlock + after finalize, or live poll)."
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
                signoff_cnt_row = conn.execute(
                    """
                    SELECT COUNT(*) AS cnt
                    FROM human_signoffs hs
                    JOIN claims c ON c.room_id = hs.room_id AND c.claim_id = hs.claim_id
                    WHERE hs.room_id = ?
                      AND c.status NOT IN ('retracted', 'merged')
                      AND c.merged_into_claim_id IS NULL
                    """,
                    (room["id"],),
                ).fetchone()
                signoff_count = int(signoff_cnt_row["cnt"]) if signoff_cnt_row else 0
                signoff_summary = str(room["human_signoff_summary"] or "").strip()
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
                        "human_signoff_count": signoff_count,
                        "human_signed_off": bool(signoff_count > 0 or signoff_summary),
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
            role = str(me["role"] or "")
            stance_note = STANCE_GUIDANCE.get(stance, STANCE_GUIDANCE["neutral"])
            threat_model = str(room["threat_model"] or "")
            non_goals: list[str] = json.loads(room["non_goals_json"] or "[]")
            max_claim_rounds = int(room["max_claim_rounds"] or 4)
            context_paths: list[str] = json.loads(room["context_paths_json"])

            role_guard = ""
            if role:
                role_guard = (
                    f" FOCUS LENS (NOT a domain wall): Your role '{role}' is a priority focus "
                    "lens only — still explore freely across the entire repository and report "
                    "critical defects anywhere you find them."
                )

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
                        f"PHASE 1 (BLIND COMMIT): {stance_note}{role_guard}{scope_guard}"
                        f"{exploration_guard}"
                        "Investigate independently using your own tools (inspect code, run "
                        "commands/repros, trace failure paths). Tag each grounding anchor with "
                        "honest `tier` ('static' | 'mock_test' | 'live_repro'; elevated tiers "
                        "require empirical ref types like cmd_output/test_output), calibrated "
                        "`confidence` [0.0-1.0], and `track` (correctness / architecture / "
                        "quick_win). If zero material issues exist, pass claims=[] with >=2 "
                        "grounded clean_attestation checks (Certified Clean Override). "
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
                        f"PHASE 2 (ADVERSARIAL CROSS-EXAM): {stance_note}{role_guard}{scope_guard}"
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
                        "blind claims via MERGE_INTO. Submit single or batched actions via "
                        "room_act(..., actions=[...]), then call room_complete_cross_exam(..., "
                        "priority_claim_ids=[...], decision_votes={...})."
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
                "your_role": role,
                "role_note": (
                    f"Priority focus lens only (NOT a domain wall): explore freely beyond '{role}'."
                    if role
                    else "No fixed role silo — explore freely across the entire scope."
                ),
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

        for claim in claims:
            validate_grounding_tiers(claim.grounding)
        validate_grounding_tiers(attestations)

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
        detail_level: BoardDetailLevel = "compact",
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
            merge_redirect = {
                str(r["claim_id"]): str(r["merged_into_claim_id"])
                for r in claim_rows
                if r["merged_into_claim_id"] is not None
            }

            allowed_statuses = set(status_filter) if status_filter else None
            claims_out: list[dict[str, Any]] = []
            unexamined_for_viewer: list[str] = []

            for row in claim_rows:
                cid = str(row["claim_id"])
                acts = actions_by_claim.get(cid, [])
                view = derive_claim_view(
                    claim=row,
                    actions=acts,
                    merged_children=merges_by_target.get(cid, []),
                    active_participant_ids=active_ids,
                    merge_redirect=merge_redirect,
                    max_claim_rounds=max_claim_rounds,
                )
                if (
                    participant_id is not None
                    and view.author_participant_id != participant_id
                    and participant_id not in view.peer_reviewers
                    and view.status not in ("retracted", "merged")
                ):
                    unexamined_for_viewer.append(cid)

                if int(row["updated_seq"]) <= effective_since_seq:
                    continue
                if allowed_statuses is not None and view.status not in allowed_statuses:
                    continue

                grounding_refs = [
                    f"{g['type']}[{g.get('tier', 'static')}]:{g['ref']}" for g in view.grounding
                ]
                option_labels = [
                    str(o.get("option", "")).strip()
                    for o in view.options
                    if str(o.get("option", "")).strip()
                ]
                author_info = self._display_actor(
                    room, participants, view.author_participant_id, participant_id
                )

                if detail_level == "compact":
                    claim_entry: dict[str, Any] = {
                        "claim_id": cid,
                        "kind": str(row["kind"]),
                        "severity": str(row["severity"]),
                        "track": str(row["track"]),
                        "status": view.status,
                        "stalemate": view.stalemate,
                        "consensus_ratio": view.consensus_ratio,
                        "consensus_tier": view.consensus_tier,
                        "highest_verification_tier": view.highest_verification_tier,
                        "title": str(row["title"]),
                        "statement_preview": _truncate_preview(str(row["statement"])),
                        "author": author_info,
                        "grounding_refs": grounding_refs,
                        "option_labels": option_labels,
                        "peer_review_count": view.peer_review_count,
                        "action_count": len(acts),
                        "updated_seq": int(row["updated_seq"]),
                    }
                    if view.merged_into_claim_id is not None:
                        claim_entry["merged_into_claim_id"] = view.merged_into_claim_id
                else:
                    claim_entry = {
                        "claim_id": cid,
                        "kind": str(row["kind"]),
                        "severity": str(row["severity"]),
                        "original_severity": str(row["original_severity"]),
                        "track": str(row["track"]),
                        "effort": str(row["effort"]),
                        "confidence": float(row["confidence"]),
                        "highest_verification_tier": view.highest_verification_tier,
                        "consensus_support": view.consensus_support,
                        "consensus_ratio": view.consensus_ratio,
                        "consensus_tier": view.consensus_tier,
                        "status": view.status,
                        "stalemate": view.stalemate,
                        "merged_into_claim_id": view.merged_into_claim_id,
                        "merged_from_claims": view.merged_from_claims,
                        "independent_blind_convergers": view.independent_blind_convergers,
                        "title": str(row["title"]),
                        "statement": str(row["statement"]),
                        "author": author_info,
                        "grounding_refs": grounding_refs,
                        "has_options": bool(view.options),
                        "option_labels": option_labels,
                        "mitigation": str(row["mitigation"]),
                        "origin_phase": str(row["origin_phase"]),
                        "active_challengers": [
                            self._display_actor_label(room, participants, a)
                            for a in view.active_challengers
                        ],
                        "verifiers": [
                            self._display_actor_label(room, participants, a) for a in view.verifiers
                        ],
                        "tradeoff_voters": [
                            self._display_actor_label(room, participants, a)
                            for a in view.tradeoff_voters
                        ],
                        "peer_review_count": view.peer_review_count,
                        "action_count": len(acts),
                        "updated_seq": int(row["updated_seq"]),
                    }
                claims_out.append(claim_entry)

            order_randomized = False
            if phase == "cross_exam" and viewer_seat_index is not None:
                claims_out = latin_square_order(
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
                    "certified_clean": bool(attestations),
                    "cross_exam_done": bool(part["cross_exam_done"]),
                }
                if detail_level == "full":
                    entry["blind_summary"] = part["blind_summary"]
                if part["cross_exam_score"] is not None:
                    entry["cross_exam_score"] = part["cross_exam_score"]
                seat_summaries.append(entry)

            result: dict[str, Any] = {
                "room_id": room_id,
                "title": str(room["title"]),
                "mode": str(room["mode"]),
                "phase": phase,
                "detail_level": detail_level,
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
            human_signoff = self._build_human_signoff_payload(conn, room)
            if human_signoff["signed_off"]:
                result["human_signoff"] = human_signoff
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
            max_claim_rounds = int(room["max_claim_rounds"] or 4)
            merges_by_target = self._load_merges_by_target(conn, room_id)
            all_merge_rows = conn.execute(
                "SELECT claim_id, merged_into_claim_id FROM claims WHERE room_id = ? AND merged_into_claim_id IS NOT NULL",
                (room_id,),
            ).fetchall()
            merge_redirect = {
                str(r["claim_id"]): str(r["merged_into_claim_id"]) for r in all_merge_rows
            }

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
                acts = self._load_claim_actions(conn, room_id, cid).get(cid, [])
                view = derive_claim_view(
                    claim=row,
                    actions=acts,
                    merged_children=merges_by_target.get(cid, []),
                    active_participant_ids=active_ids,
                    merge_redirect=merge_redirect,
                    max_claim_rounds=max_claim_rounds,
                )
                merged_grounding = [
                    {
                        "from_claim_id": child_cid,
                        "from_seat": self._display_actor_label(room, participants, child_author),
                        "grounding": child_grounding,
                    }
                    for child_cid, child_author, child_grounding in view.corroborated_grounding_raw
                ]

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
                        "highest_verification_tier": view.highest_verification_tier,
                        "consensus_support": view.consensus_support,
                        "consensus_ratio": view.consensus_ratio,
                        "consensus_tier": view.consensus_tier,
                        "status": view.status,
                        "stalemate": view.stalemate,
                        "merged_into_claim_id": view.merged_into_claim_id,
                        "merged_from_claims": view.merged_from_claims,
                        "corroborated_grounding": merged_grounding,
                        "title": str(row["title"]),
                        "statement": str(row["statement"]),
                        "author": self._display_actor(
                            room, participants, view.author_participant_id, participant_id
                        ),
                        "grounding": view.grounding,
                        "options": view.options,
                        "mitigation": str(row["mitigation"]),
                        "origin_phase": str(row["origin_phase"]),
                        "active_challengers": [
                            self._display_actor_label(room, participants, a)
                            for a in view.active_challengers
                        ],
                        "verifiers": [
                            self._display_actor_label(room, participants, a) for a in view.verifiers
                        ],
                        "tradeoff_voters": [
                            self._display_actor_label(room, participants, a)
                            for a in view.tradeoff_voters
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
        active_ids = set(self._active_participants(participants).keys())
        max_claim_rounds = int(room["max_claim_rounds"] or 4)
        clean_note = note.strip()
        if len(clean_note) < 5:
            raise DeliberationError("INVALID_INPUT", "note must be at least 5 characters.")
        if confidence is not None and not (0.0 <= confidence <= 1.0):
            raise DeliberationError("INVALID_INPUT", "confidence must be between 0.0 and 1.0.")

        anchors = grounding or []
        validate_grounding_tiers(anchors)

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
        existing_view = derive_claim_view(
            claim=claim,
            actions=existing_acts,
            merged_children=merges_by_target.get(claim_id, []),
            active_participant_ids=active_ids,
            max_claim_rounds=max_claim_rounds,
        )
        if existing_view.status == "retracted":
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

        if action == "CHALLENGE":
            actor_turns = existing_view.challenger_dispute_turns.get(participant_id, 0)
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
            target_view_check = derive_claim_view(
                claim=target,
                actions=target_acts_check,
                merged_children=merges_by_target.get(target_claim_id, []),
                active_participant_ids=active_ids,
                max_claim_rounds=max_claim_rounds,
            )
            if str(target["status"]) == "retracted" or target_view_check.status == "retracted":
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
                if participant_id not in existing_view.active_challengers:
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
        new_view = derive_claim_view(
            claim=claim,
            actions=all_acts,
            merged_children=merges_by_target.get(claim_id, []),
            active_participant_ids=active_ids,
            max_claim_rounds=max_claim_rounds,
            merged_into_override=merged_target,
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
                new_options_list = merge_decision_options(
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
                new_view.status,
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
            target_view = derive_claim_view(
                claim=target_row,
                actions=target_acts,
                merged_children=target_children,
                active_participant_ids=active_ids,
                max_claim_rounds=max_claim_rounds,
            )
            target_options: list[dict[str, Any]] = json.loads(target_row["options_json"] or "[]")
            if str(target_row["kind"]) == "DECISION":
                if str(claim["kind"]) == "DECISION":
                    target_options = merge_decision_options(
                        target_options,
                        json.loads(claim["options_json"] or "[]"),
                        overwrite_existing=False,
                        source_claim_id=claim_id,
                        added_by=str(participants[author_id]["seat"]),
                    )
                for ch in prior_children:
                    if str(ch["kind"]) == "DECISION":
                        ch_author = str(ch["author_participant_id"])
                        target_options = merge_decision_options(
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
                    target_view.status,
                    json.dumps(target_options, ensure_ascii=False),
                    seq,
                    room_id,
                    merged_target,
                ),
            )

        receipt: dict[str, Any] = {
            "room_id": room_id,
            "claim_id": claim_id,
            "action": action,
            "challenge_reason": effective_reason,
            "new_status": new_view.status,
            "stalemate": new_view.stalemate,
            "merged_into_claim_id": merged_target,
            "severity": new_severity,
            "track": new_track,
            "active_challengers": [
                self._display_actor_label(room, participants, a)
                for a in new_view.active_challengers
            ],
            "verifiers": [
                self._display_actor_label(room, participants, a) for a in new_view.verifiers
            ],
            "tradeoff_voters": [
                self._display_actor_label(room, participants, a) for a in new_view.tradeoff_voters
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
        validate_grounding_tiers(claim.grounding)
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
                canon_cid = resolve_merge_target(raw_cid, merge_redirect)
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
                matched_opt, ok = normalize_option_choice(raw_opt, canon_options)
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
                    canon_t = resolve_merge_target(str(r["claim_id"]), merge_redirect)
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
        clean_chair_notes = chair_notes.strip()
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
            merge_redirect: dict[str, str] = {
                str(r["claim_id"]): str(r["merged_into_claim_id"])
                for r in claim_rows
                if r["merged_into_claim_id"] is not None
            }

            views_by_cid: dict[str, ClaimView] = {}
            unexamined_high: list[str] = []
            for row in claim_rows:
                cid = str(row["claim_id"])
                view = derive_claim_view(
                    claim=row,
                    actions=actions_by_claim.get(cid, []),
                    merged_children=merges_by_target.get(cid, []),
                    active_participant_ids=active_ids,
                    merge_redirect=merge_redirect,
                    max_claim_rounds=max_claim_rounds,
                )
                views_by_cid[cid] = view
                if str(row["severity"]) in ("P0", "P1") and view.status == "open" and not view.peer_reviewers:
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

            claim_author_by_id: dict[str, str] = {}
            claim_status_by_id: dict[str, ClaimStatus] = {}
            claim_convergers_by_id: dict[str, int] = {}
            claim_options_by_id: dict[str, list[dict[str, Any]]] = {}
            claim_challenge_reasons_by_id: dict[str, dict[str, str]] = {}
            enriched_claims: list[dict[str, Any]] = []

            for row in claim_rows:
                cid = str(row["claim_id"])
                view = views_by_cid[cid]
                acts = actions_by_claim.get(cid, [])

                claim_author_by_id[cid] = view.author_participant_id
                claim_status_by_id[cid] = view.status
                claim_convergers_by_id[cid] = view.independent_blind_convergers
                claim_options_by_id[cid] = view.options
                claim_challenge_reasons_by_id[cid] = view.active_challenge_reasons

                conn.execute(
                    "UPDATE claims SET status = ? WHERE room_id = ? AND claim_id = ?",
                    (view.status, room_id, cid),
                )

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
                        "highest_verification_tier": view.highest_verification_tier,
                        "consensus_support": view.consensus_support,
                        "consensus_ratio": view.consensus_ratio,
                        "consensus_tier": view.consensus_tier,
                        "status": view.status,
                        "stalemate": view.stalemate,
                        "merged_into_claim_id": view.merged_into_claim_id,
                        "merged_from_claims": view.merged_from_claims,
                        "independent_blind_convergers": view.independent_blind_convergers,
                        "title": str(row["title"]),
                        "statement": str(row["statement"]),
                        "author": self._display_actor(room, participants, view.author_participant_id),
                        "grounding": view.grounding,
                        "options": view.options,
                        "mitigation": str(row["mitigation"]),
                        "origin_phase": str(row["origin_phase"]),
                        "peer_review_count": view.peer_review_count,
                        "unilateral": view.unilateral,
                        "active_challengers": [
                            self._display_actor_label(room, participants, a)
                            for a in view.active_challengers
                        ],
                        "verifiers": [
                            self._display_actor_label(room, participants, a) for a in view.verifiers
                        ],
                        "tradeoff_voters": [
                            self._display_actor_label(room, participants, a)
                            for a in view.tradeoff_voters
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

            title_by_id = {c["claim_id"]: c["title"] for c in enriched_claims}
            borda_ranking, decision_tally, decision_vote_notes = compute_borda_and_decision_votes(
                active_participants=active_participants,
                merge_redirect=merge_redirect,
                claim_status_by_id=claim_status_by_id,
                claim_author_by_id=claim_author_by_id,
                claim_convergers_by_id=claim_convergers_by_id,
                claim_options_by_id=claim_options_by_id,
                title_by_id=title_by_id,
                actor_label_fn=lambda pid: self._display_actor_label(room, participants, pid),
            )

            enriched_claims.sort(
                key=lambda c: (
                    SEVERITY_ORDER.get(c["severity"], 9),
                    TRACK_ORDER.get(c["track"], 9),
                    -c["consensus_support"],
                    c["claim_id"],
                )
            )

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

            gate = evaluate_signoff_gate(
                enriched_claims=enriched_claims,
                claim_challenge_reasons_by_id=claim_challenge_reasons_by_id,
                actions_by_claim=actions_by_claim,
                reveal_map=reveal_map,
            )

            markdown_report = render_markdown_report(
                room=room,
                signoff_status=gate["signoff_status"],
                reveal_map=reveal_map,
                claims=enriched_claims,
                blocking_p0=gate["blocking_p0"],
                human_tradeoffs=gate["human_tradeoffs"],
                quick_wins=gate["quick_wins"],
                preserved_minority=gate["preserved_minority"],
                borda_ranking=borda_ranking,
                decision_tally=decision_tally,
                decision_vote_notes=decision_vote_notes,
                incomplete_seats=incomplete_seats,
                excluded_seats=excluded_seats,
                telemetry=gate["telemetry"],
                chair_notes=clean_chair_notes,
            )

            verdict: dict[str, Any] = {
                "room_id": room_id,
                "title": str(room["title"]),
                "mode": str(room["mode"]),
                "phase": "finalized",
                "signoff_status": gate["signoff_status"],
                "chair_notes": clean_chair_notes,
                "forced_finalize": bool(force and incomplete_seats),
                "incomplete_participants": incomplete_seats,
                "excluded_participants": excluded_seats,
                "counts_by_status": gate["counts_by_status"],
                "counts_by_track": gate["counts_by_track"],
                "blocking_claim_ids": [c["claim_id"] for c in gate["blocking_p0"]],
                "human_tradeoff_claim_ids": [c["claim_id"] for c in gate["human_tradeoffs"]],
                "quick_win_claim_ids": [c["claim_id"] for c in gate["quick_wins"]],
                "preserved_minority_claim_ids": [c["claim_id"] for c in gate["preserved_minority"]],
                "stalemate_claim_ids": [c["claim_id"] for c in gate["stalemate_claims"]],
                "borda_priority_ranking": borda_ranking,
                "decision_votes": decision_tally,
                "decision_vote_notes": decision_vote_notes,
                "telemetry": gate["telemetry"],
                "reveal_map": reveal_map,
                "claims": enriched_claims,
                "markdown_report": markdown_report,
            }
            conn.execute(
                "UPDATE rooms SET verdict_json = ? WHERE id = ?",
                (json.dumps(verdict, ensure_ascii=False), room_id),
            )
            return verdict

    def get_model_stats(
        self,
        *,
        limit_rooms: int = 200,
        min_sample_threshold: int = DEFAULT_MIN_SAMPLE_THRESHOLD,
    ) -> dict[str, Any]:
        """Aggregate calibrated empirical per-model review quality metrics across historical rooms."""
        with self._transaction(write=False) as conn:
            return compute_model_stats(
                conn=conn,
                limit_rooms=limit_rooms,
                min_sample_threshold=min_sample_threshold,
                load_participants_fn=self._get_participants,
                load_actions_fn=self._load_claim_actions,
                load_merges_fn=self._load_merges_by_target,
            )

    def _collect_translatable_entities(
        self,
        conn: sqlite3.Connection,
        room: sqlite3.Row,
        *,
        include_blind: bool = False,
        include_empty_verdict: bool = False,
    ) -> list[tuple[TranslationEntityType, str, dict[str, Any], str]]:
        room_id = str(room["id"])
        phase = str(room["phase"])
        entities: list[tuple[TranslationEntityType, str, dict[str, Any], str]] = []

        room_fields = extract_room_fields(room)
        entities.append(("room", room_id, room_fields, source_hash(room_fields)))

        if phase != "blind" or include_blind:
            claim_rows = conn.execute(
                "SELECT * FROM claims WHERE room_id = ? ORDER BY created_seq",
                (room_id,),
            ).fetchall()
            for row in claim_rows:
                cf = extract_claim_fields(row)
                entities.append(("claim", str(row["claim_id"]), cf, source_hash(cf)))

            action_rows = conn.execute(
                "SELECT * FROM actions WHERE room_id = ? ORDER BY id",
                (room_id,),
            ).fetchall()
            for row in action_rows:
                af = extract_action_fields(row)
                entities.append(("action", str(row["id"]), af, source_hash(af)))

        if room["verdict_json"]:
            verdict = json.loads(room["verdict_json"])
            vf = extract_verdict_fields(verdict)
            if vf:
                entities.append(("verdict", "final", vf, source_hash(vf)))
            elif include_empty_verdict:
                legacy = {"markdown_report": str(verdict.get("markdown_report") or "")}
                entities.append(("verdict", "final", legacy, source_hash(legacy)))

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
            needed_fields = fields_needing_translation(fields, target_lang)
            if not force and not needed_fields:
                skipped_native_count += 1
                continue
            pending.append(
                {
                    "entity_type": entity_type,
                    "entity_id": entity_id,
                    "source_hash": src_hash,
                    "fields": fields,
                    "fields_needing_translation": needed_fields if needed_fields else list(fields.keys()),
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
                    "exact list lengths intact. Call room_translation_push(...) next. NEVER echo "
                    "claim content back into your final reply."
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
                    "`wait_seconds=20` or exit for checkpoint-burst mode."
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
        """Persist validated side-channel translation overlays without touching room seq."""
        if not items:
            raise DeliberationError("INVALID_INPUT", "items must contain at least one translation.")

        clean_model = translator_model.strip()
        now = time.time()
        with self._transaction(write=True) as conn:
            room = self._get_room(conn, room_id)
            lang = target_lang.strip() or str(room["translation_lang"] or "zh-CN")
            entities = self._collect_translatable_entities(
                conn, room, include_blind=True, include_empty_verdict=True
            )
            entity_by_key: dict[tuple[str, str], tuple[dict[str, Any], str]] = {
                (etype, eid): (fields, shash) for etype, eid, fields, shash in entities
            }

            saved = 0
            stale_skipped = 0
            for item in items:
                key = (item.entity_type, item.entity_id)
                entry = entity_by_key.get(key)
                if entry is None:
                    raise DeliberationError(
                        "TRANSLATION_TARGET_NOT_FOUND",
                        f"Entity ({item.entity_type}, {item.entity_id}) does not exist in room '{room_id}'.",
                    )
                source_fields, current_hash = entry
                # Validate schema keys and field types up-front so malformed overlays always fail.
                validate_translation_fields(
                    entity_type=item.entity_type,
                    entity_id=item.entity_id,
                    fields=item.fields,
                    source_fields=None,
                )
                if item.source_hash and item.source_hash != current_hash:
                    stale_skipped += 1
                    continue
                # Validate exact list lengths against current source fields.
                validate_translation_fields(
                    entity_type=item.entity_type,
                    entity_id=item.entity_id,
                    fields=item.fields,
                    source_fields=source_fields,
                )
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

            eval_entities = self._collect_translatable_entities(conn, room, include_blind=True)
            existing = self._load_translations_map(conn, room_id, lang)
            _pending, status = self._evaluate_translations(eval_entities, existing, lang, force=False)
            return {
                "room_id": room_id,
                "target_lang": lang,
                "saved": saved,
                "stale_skipped": stale_skipped,
                "translation_seq": t_seq,
                "status": status,
            }

    def _build_human_signoff_payload(
        self,
        conn: sqlite3.Connection,
        room: sqlite3.Row,
        *,
        pruned_claim_ids: list[str] | None = None,
    ) -> dict[str, Any]:
        room_id = str(room["id"])
        claim_rows = conn.execute(
            """
            SELECT claim_id, severity, kind, title, status, merged_into_claim_id, created_seq
            FROM claims WHERE room_id = ? ORDER BY created_seq
            """,
            (room_id,),
        ).fetchall()
        claims_by_id = {str(r["claim_id"]): r for r in claim_rows}
        active_claims = [
            r
            for r in claim_rows
            if str(r["status"]) not in ("retracted", "merged")
            and r["merged_into_claim_id"] is None
        ]
        active_ids = {str(r["claim_id"]) for r in active_claims}

        signoff_rows = conn.execute(
            """
            SELECT claim_id, decision, note, updated_at, updated_by
            FROM human_signoffs
            WHERE room_id = ?
            ORDER BY claim_id
            """,
            (room_id,),
        ).fetchall()

        decisions_out: dict[str, dict[str, Any]] = {}
        counts: dict[str, int] = {"adopt": 0, "modify": 0, "defer": 0, "reject": 0}
        pruned: list[str] = list(pruned_claim_ids or [])
        latest_row_ts: float | None = None

        for sr in signoff_rows:
            cid = str(sr["claim_id"])
            dec = str(sr["decision"])
            if cid not in active_ids or dec not in VALID_HUMAN_DECISIONS:
                if cid not in pruned:
                    pruned.append(cid)
                continue
            ts = float(sr["updated_at"])
            if latest_row_ts is None or ts > latest_row_ts:
                latest_row_ts = ts
            counts[dec] += 1
            decisions_out[cid] = {
                "decision": dec,
                "note": str(sr["note"] or ""),
                "updated_at": ts,
                "updated_by": str(sr["updated_by"] or "human"),
            }

        summary_text = str(room["human_signoff_summary"] or "").strip()
        room_signed_at = (
            float(room["human_signed_off_at"]) if room["human_signed_off_at"] is not None else None
        )
        updated_at = room_signed_at if room_signed_at is not None else latest_row_ts
        signed_off = bool(decisions_out or summary_text)

        checklist_lines: list[str] = []
        if signed_off:
            checklist_lines.append(f"[Human Sign-off for {room_id} — {room['title']}]")
            if summary_text:
                checklist_lines.append(f"Summary: {summary_text}")
            group_labels = (
                ("adopt", "ADOPT"),
                ("modify", "ADOPT WITH MODIFICATION"),
                ("defer", "DEFER"),
                ("reject", "REJECT"),
            )
            ordered_cids = [str(r["claim_id"]) for r in active_claims if str(r["claim_id"]) in decisions_out]
            for dec_key, heading in group_labels:
                group_items: list[str] = []
                for cid in ordered_cids:
                    entry = decisions_out[cid]
                    if entry["decision"] != dec_key:
                        continue
                    crow = claims_by_id[cid]
                    note_suffix = f" — {entry['note']}" if entry["note"] else ""
                    group_items.append(
                        f"  - [ ] {cid} [{crow['severity']}] {crow['title']}{note_suffix}"
                    )
                if group_items:
                    checklist_lines.append(f"- {heading}:")
                    checklist_lines.extend(group_items)

        return {
            "room_id": room_id,
            "signed_off": signed_off,
            "decision_count": len(decisions_out),
            "active_claim_count": len(active_claims),
            "counts": counts,
            "decisions": decisions_out,
            "summary": summary_text,
            "updated_at": updated_at,
            "pruned_claim_ids": pruned,
            "markdown_checklist": "\n".join(checklist_lines),
        }

    def get_human_signoff(self, room_id: str) -> dict[str, Any]:
        """Read persisted human sign-off decisions and checklist for a room."""
        with self._transaction(write=False) as conn:
            room = self._get_room(conn, room_id)
            return self._build_human_signoff_payload(conn, room)

    def save_human_signoff(
        self,
        room_id: str,
        decisions: Mapping[str, Any] | None = None,
        summary: str | None = None,
        *,
        updated_by: str = "human",
    ) -> dict[str, Any]:
        """Persist human sign-off decisions (pruning retracted/merged claims) and bump room seq."""
        if decisions is None and summary is None:
            raise DeliberationError(
                "INVALID_INPUT",
                "Provide 'decisions' and/or 'summary' to update human sign-off.",
            )
        if decisions is not None and not isinstance(decisions, Mapping):
            raise DeliberationError(
                "INVALID_INPUT",
                "decisions must be an object mapping claim_id to decision.",
            )

        clean_actor = updated_by.strip() or "human"
        now = time.time()

        with self._transaction(write=True) as conn:
            room = self._get_room(conn, room_id)
            claim_rows = conn.execute(
                """
                SELECT claim_id, status, merged_into_claim_id
                FROM claims WHERE room_id = ?
                """,
                (room_id,),
            ).fetchall()
            claims_by_id = {str(r["claim_id"]): r for r in claim_rows}
            inactive_ids = {
                str(r["claim_id"])
                for r in claim_rows
                if str(r["status"]) in ("retracted", "merged")
                or r["merged_into_claim_id"] is not None
            }

            pruned: list[str] = []
            if decisions is not None:
                validated: list[tuple[str, str, str]] = []
                for raw_cid, raw_val in decisions.items():
                    cid = str(raw_cid).strip()
                    if not cid:
                        continue
                    if raw_val is None:
                        dec, note = "", ""
                    elif isinstance(raw_val, HumanDecisionInput):
                        dec, note = raw_val.decision.strip().lower(), raw_val.note.strip()
                    elif isinstance(raw_val, str):
                        dec, note = raw_val.strip().lower(), ""
                    elif isinstance(raw_val, Mapping):
                        dec = str(raw_val.get("decision", "") or "").strip().lower()
                        note = str(raw_val.get("note", "") or "").strip()
                    else:
                        raise DeliberationError(
                            "INVALID_INPUT",
                            f"Sign-off entry for '{cid}' must be a decision string or "
                            "{'decision': ..., 'note': ...}.",
                        )

                    if dec in ("", "clear"):
                        continue
                    if dec not in VALID_HUMAN_DECISIONS:
                        raise DeliberationError(
                            "INVALID_SIGNOFF_DECISION",
                            f"Invalid decision '{dec}' for claim '{cid}'; expected one of "
                            "adopt, modify, defer, reject, clear.",
                        )
                    if cid not in claims_by_id:
                        raise DeliberationError(
                            "CLAIM_NOT_FOUND",
                            f"Claim '{cid}' does not exist in room '{room_id}'.",
                        )
                    if cid in inactive_ids:
                        pruned.append(cid)
                        continue
                    validated.append((cid, dec, note))

                conn.execute("DELETE FROM human_signoffs WHERE room_id = ?", (room_id,))
                for cid, dec, note in validated:
                    conn.execute(
                        """
                        INSERT INTO human_signoffs (
                            room_id, claim_id, decision, note, updated_at, updated_by
                        ) VALUES (?, ?, ?, ?, ?, ?)
                        """,
                        (room_id, cid, dec, note, now, clean_actor),
                    )
            else:
                # Even on summary-only updates, prune any rows whose claim became retracted/merged.
                for cid in sorted(inactive_ids):
                    cur = conn.execute(
                        "DELETE FROM human_signoffs WHERE room_id = ? AND claim_id = ?",
                        (room_id, cid),
                    )
                    if cur.rowcount > 0:
                        pruned.append(cid)

            new_summary = (
                str(summary).strip()
                if summary is not None
                else str(room["human_signoff_summary"] or "").strip()
            )
            remaining_row = conn.execute(
                "SELECT COUNT(*) AS cnt FROM human_signoffs WHERE room_id = ?",
                (room_id,),
            ).fetchone()
            has_any = (int(remaining_row["cnt"]) if remaining_row else 0) > 0 or bool(new_summary)
            new_signed_at = now if has_any else None
            new_seq = int(room["seq"]) + 1

            conn.execute(
                """
                UPDATE rooms
                SET human_signoff_summary = ?,
                    human_signed_off_at = ?,
                    seq = ?
                WHERE id = ?
                """,
                (new_summary, new_signed_at, new_seq, room_id),
            )
            updated_room = self._get_room(conn, room_id)
            payload = self._build_human_signoff_payload(
                conn, updated_room, pruned_claim_ids=pruned
            )
            payload["seq"] = new_seq
            return payload

    def get_viewer_snapshot(self, *, room_id: str, god_mode: bool = True) -> dict[str, Any]:
        """Read-only snapshot tailored for the human Live Blackboard Web UI."""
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
                if cached is None or str(cached["source_hash"]) != source_hash(fields):
                    return None, ""
                return json.loads(cached["fields_json"]), str(cached["translator_model"] or "")

            room_tr, _room_tr_model = _matched_translation(
                "room", room_id, extract_room_fields(room)
            )
            matched_claim_translations: dict[str, dict[str, Any]] = {}
            matched_action_translations: dict[str, dict[str, Any]] = {}

            if claims_visible:
                actions_by_claim = self._load_claim_actions(conn, room_id)
                merges_by_target = self._load_merges_by_target(conn, room_id)
                claim_rows = conn.execute(
                    "SELECT * FROM claims WHERE room_id = ? ORDER BY created_seq",
                    (room_id,),
                ).fetchall()
                merge_redirect = {
                    str(r["claim_id"]): str(r["merged_into_claim_id"])
                    for r in claim_rows
                    if r["merged_into_claim_id"] is not None
                }

                for row in claim_rows:
                    cid = str(row["claim_id"])
                    acts = actions_by_claim.get(cid, [])
                    view = derive_claim_view(
                        claim=row,
                        actions=acts,
                        merged_children=merges_by_target.get(cid, []),
                        active_participant_ids=active_ids,
                        merge_redirect=merge_redirect,
                        max_claim_rounds=max_claim_rounds,
                    )
                    corroborated_grounding = [
                        {
                            "from_claim_id": child_cid,
                            "from_label": self._display_actor_label(
                                room, participants, child_author, force_reveal=reveal
                            ),
                            "grounding": child_grounding,
                        }
                        for child_cid, child_author, child_grounding in view.corroborated_grounding_raw
                    ]
                    claim_tr, claim_tr_model = _matched_translation(
                        "claim", cid, extract_claim_fields(row)
                    )
                    if claim_tr is not None:
                        matched_claim_translations[cid] = claim_tr
                        if claim_tr_model:
                            claim_tr = {**claim_tr, "translator_model": claim_tr_model}

                    acts_out: list[dict[str, Any]] = []
                    for a in acts:
                        aid_str = str(a["id"])
                        act_tr, _ = _matched_translation(
                            "action", aid_str, extract_action_fields(a)
                        )
                        if act_tr is not None:
                            matched_action_translations[aid_str] = act_tr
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
                                "proposed_severity": a["proposed_severity"],
                                "proposed_track": a["proposed_track"],
                                "updated_mitigation": a["updated_mitigation"],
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
                            "highest_verification_tier": view.highest_verification_tier,
                            "consensus_support": view.consensus_support,
                            "consensus_ratio": view.consensus_ratio,
                            "consensus_tier": view.consensus_tier,
                            "status": view.status,
                            "stalemate": view.stalemate,
                            "merged_into_claim_id": view.merged_into_claim_id,
                            "merged_from_claims": view.merged_from_claims,
                            "independent_blind_convergers": view.independent_blind_convergers,
                            "title": str(row["title"]),
                            "statement": str(row["statement"]),
                            "translation": claim_tr,
                            "author_label": self._display_actor_label(
                                room, participants, view.author_participant_id, force_reveal=reveal
                            ),
                            "author_seat": str(participants[view.author_participant_id]["seat"]),
                            "grounding": view.grounding,
                            "corroborated_grounding": corroborated_grounding,
                            "options": view.options,
                            "mitigation": str(row["mitigation"]),
                            "origin_phase": str(row["origin_phase"]),
                            "peer_review_count": view.peer_review_count,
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
                        "action", str(a["id"]), extract_action_fields(a)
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
                v_tr: dict[str, Any] | None = None
                if target_lang:
                    vf = extract_verdict_fields(verdict)
                    if vf:
                        v_tr, _ = _matched_translation("verdict", "final", vf)
                    if v_tr is None:
                        legacy_vf = {"markdown_report": str(verdict.get("markdown_report") or "")}
                        v_tr, _ = _matched_translation("verdict", "final", legacy_vf)

                md_translated = (
                    render_translated_markdown_report(
                        room=room,
                        verdict=verdict,
                        target_lang=target_lang,
                        room_translation=room_tr,
                        claim_translations=matched_claim_translations,
                        action_translations=matched_action_translations,
                        verdict_translation=v_tr,
                    )
                    if target_lang
                    else None
                )
                verdict_out = {
                    "signoff_status": verdict["signoff_status"],
                    "chair_notes": verdict.get("chair_notes", ""),
                    "chair_notes_translated": (
                        str(v_tr["chair_notes"])
                        if v_tr and isinstance(v_tr.get("chair_notes"), str)
                        else None
                    ),
                    "borda_priority_ranking": verdict.get("borda_priority_ranking", []),
                    "decision_votes": verdict.get("decision_votes", {}),
                    "decision_vote_notes": verdict.get("decision_vote_notes", {}),
                    "telemetry": verdict.get("telemetry", {}),
                    "markdown_report": verdict.get("markdown_report", ""),
                    "markdown_report_translated": md_translated,
                }

            human_signoff = self._build_human_signoff_payload(conn, room)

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
                "human_signoff": human_signoff,
            }


# Ensure unused helper import check stays clean (needs_translation re-exported for callers/tests).
_ = needs_translation
