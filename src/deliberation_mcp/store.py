"""SQLite WAL-backed commit-reveal ledger, adversarial state machine, and ADR generator.

Anti-sycophancy & anti-dropping guarantees built into the protocol:
1. Hard Commit-Reveal: peer claims cannot be read until all participants commit (or explicit unlock).
2. Anonymized Cross-Exam: seats are randomized (Seat-A, Seat-B...) until finalize to block brand bias.
3. Grounding Required: CHALLENGE, VERIFY, and CONCEDE all require verifiable grounding or explicit
   refutation linkage — preventing empty agreement AND preventing polite over-concession.
4. Claim Conservation (Zero Dropping): finalize blocks if P0/P1 claims remain completely unexamined
   by peers (unless explicitly overridden) and renders a full disposition table for EVERY claim.
5. Multi-Track Separation: correctness, architecture, and quick_win tracks are reported distinctly
   so low-effort high-ROI wins or unilateral minority findings are never drowned out.
"""

from __future__ import annotations

import json
import os
import random
import secrets
import sqlite3
import time
from collections.abc import Iterator
from contextlib import contextmanager
from pathlib import Path
from typing import Any

from deliberation_mcp.models import (
    DEFAULT_RUBRICS,
    SEVERITY_ORDER,
    TRACK_ORDER,
    ActionType,
    ClaimInput,
    ClaimStatus,
    DeliberationError,
    Grounding,
    ParticipantSpec,
    RoomMode,
    RoomPhase,
    Severity,
    SignoffStatus,
    Track,
)

DEFAULT_DB_PATH = Path.home() / ".deliberation-mcp" / "rooms.db"

SCHEMA_SQL = """
CREATE TABLE IF NOT EXISTS rooms (
    id TEXT PRIMARY KEY,
    title TEXT NOT NULL,
    topic TEXT NOT NULL,
    mode TEXT NOT NULL,
    context_paths_json TEXT NOT NULL,
    rubric_json TEXT NOT NULL,
    anonymous INTEGER NOT NULL,
    phase TEXT NOT NULL,
    max_rounds INTEGER NOT NULL,
    seq INTEGER NOT NULL DEFAULT 0,
    claim_counter INTEGER NOT NULL DEFAULT 0,
    created_at REAL NOT NULL,
    unlocked_at REAL,
    unlock_reason TEXT,
    finalized_at REAL,
    verdict_json TEXT
);

CREATE TABLE IF NOT EXISTS participants (
    room_id TEXT NOT NULL,
    participant_id TEXT NOT NULL,
    seat TEXT NOT NULL,
    role TEXT NOT NULL DEFAULT '',
    model TEXT NOT NULL DEFAULT '',
    blind_committed INTEGER NOT NULL DEFAULT 0,
    blind_score REAL,
    blind_summary TEXT,
    blind_committed_at REAL,
    cross_exam_done INTEGER NOT NULL DEFAULT 0,
    cross_exam_score REAL,
    cross_exam_summary TEXT,
    cross_exam_priorities_json TEXT,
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
    title TEXT NOT NULL,
    statement TEXT NOT NULL,
    grounding_json TEXT NOT NULL,
    options_json TEXT NOT NULL,
    mitigation TEXT NOT NULL DEFAULT '',
    origin_phase TEXT NOT NULL,
    status TEXT NOT NULL,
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
    note TEXT NOT NULL,
    grounding_json TEXT NOT NULL,
    refuted_by_action_id INTEGER,
    proposed_severity TEXT,
    proposed_track TEXT,
    updated_mitigation TEXT,
    seq INTEGER NOT NULL,
    created_at REAL NOT NULL,
    FOREIGN KEY (room_id, claim_id) REFERENCES claims(room_id, claim_id) ON DELETE CASCADE
);

CREATE INDEX IF NOT EXISTS idx_claims_room_seq ON claims(room_id, updated_seq);
CREATE INDEX IF NOT EXISTS idx_actions_room_claim ON actions(room_id, claim_id, id);
CREATE INDEX IF NOT EXISTS idx_actions_room_seq ON actions(room_id, seq);
"""


def default_db_path() -> Path:
    override = os.environ.get("DELIBERATION_DB_PATH", "").strip()
    if override:
        return Path(override).expanduser()
    return DEFAULT_DB_PATH


def _seat_label(index: int) -> str:
    if index < 26:
        return f"Seat-{chr(ord('A') + index)}"
    return f"Seat-{index + 1}"


def compute_claim_status(
    author_participant_id: str,
    actions: list[dict[str, Any]],
) -> tuple[ClaimStatus, list[str], list[str], list[str], list[str]]:
    """Deterministically compute claim status and active stances from full action log.

    Returns (status, active_challengers, verifiers, tradeoff_voters, peer_reviewers).
    """
    author_conceded = False
    stance_by_actor: dict[str, str] = {}
    tradeoff_actors: set[str] = set()
    peer_reviewers: set[str] = set()

    for act in actions:
        actor = str(act["actor_participant_id"])
        kind = str(act["action"])
        if actor == author_participant_id:
            if kind == "CONCEDE":
                author_conceded = True
            elif kind == "MARK_TRADEOFF":
                tradeoff_actors.add(actor)
            continue

        peer_reviewers.add(actor)
        if kind == "CHALLENGE":
            stance_by_actor[actor] = "CHALLENGE"
            tradeoff_actors.discard(actor)
        elif kind == "VERIFY":
            stance_by_actor[actor] = "VERIFY"
        elif kind == "CONCEDE":
            stance_by_actor[actor] = "CONCEDED"
        elif kind == "MARK_TRADEOFF":
            stance_by_actor[actor] = "TRADEOFF"
            tradeoff_actors.add(actor)

    active_challengers = sorted(a for a, s in stance_by_actor.items() if s == "CHALLENGE")
    verifiers = sorted(a for a, s in stance_by_actor.items() if s == "VERIFY")
    tradeoff_voters = sorted(tradeoff_actors)

    if author_conceded:
        status: ClaimStatus = "retracted"
    elif active_challengers:
        status = "contested"
    elif tradeoff_voters:
        status = "tradeoff"
    elif verifiers:
        status = "verified"
    else:
        status = "open"

    return status, active_challengers, verifiers, tradeoff_voters, sorted(peer_reviewers)


class DeliberationStore:
    """Process-safe SQLite WAL store for multi-agent commit-reveal deliberation rooms."""

    def __init__(self, db_path: Path | str | None = None) -> None:
        self.db_path = Path(db_path).expanduser() if db_path is not None else default_db_path()
        self.db_path.parent.mkdir(parents=True, exist_ok=True)
        self._init_schema()

    def _connect(self) -> sqlite3.Connection:
        conn = sqlite3.connect(
            str(self.db_path),
            timeout=15.0,
            isolation_level=None,
            check_same_thread=False,
        )
        conn.row_factory = sqlite3.Row
        conn.execute("PRAGMA journal_mode=WAL;")
        conn.execute("PRAGMA busy_timeout=15000;")
        conn.execute("PRAGMA foreign_keys=ON;")
        conn.execute("PRAGMA synchronous=NORMAL;")
        return conn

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
        with self._transaction(write=True) as conn:
            for stmt in statements:
                conn.execute(stmt)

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

    def _display_actor(
        self,
        room: sqlite3.Row,
        participants: dict[str, sqlite3.Row],
        actor_id: str,
        viewer_id: str | None = None,
    ) -> dict[str, Any]:
        part = participants[actor_id]
        revealed = (not bool(room["anonymous"])) or str(room["phase"]) == "finalized"
        info: dict[str, Any] = {
            "seat": str(part["seat"]),
            "is_self": viewer_id is not None and actor_id == viewer_id,
        }
        if revealed:
            info["participant_id"] = str(part["participant_id"])
            if part["model"]:
                info["model"] = str(part["model"])
            if part["role"]:
                info["role"] = str(part["role"])
        elif part["role"] and viewer_id == actor_id:
            info["role"] = str(part["role"])
        return info

    def _display_actor_label(
        self,
        room: sqlite3.Row,
        participants: dict[str, sqlite3.Row],
        actor_id: str,
    ) -> str:
        part = participants[actor_id]
        revealed = (not bool(room["anonymous"])) or str(room["phase"]) == "finalized"
        if revealed:
            model = f" ({part['model']})" if part["model"] else ""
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

    def create_room(
        self,
        *,
        title: str,
        topic: str,
        participants: list[ParticipantSpec],
        mode: RoomMode = "design_signoff",
        context_paths: list[str] | None = None,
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

        cleaned_paths = [p.strip() for p in (context_paths or []) if p.strip()]
        effective_rubric = (
            [r.strip() for r in rubric if r.strip()]
            if rubric is not None
            else list(DEFAULT_RUBRICS[mode])
        )
        if not effective_rubric:
            effective_rubric = list(DEFAULT_RUBRICS[mode])

        room_id = f"rm_{secrets.token_hex(6)}"
        now = time.time()

        # Randomize seat labels when anonymous so seat order does not leak participant order.
        ordered = list(participants)
        if anonymous:
            random.SystemRandom().shuffle(ordered)
        seat_assignments = [(spec, _seat_label(idx)) for idx, spec in enumerate(ordered)]

        with self._transaction(write=True) as conn:
            conn.execute(
                """
                INSERT INTO rooms (
                    id, title, topic, mode, context_paths_json, rubric_json,
                    anonymous, phase, max_rounds, seq, claim_counter, created_at
                ) VALUES (?, ?, ?, ?, ?, ?, ?, 'blind', ?, 0, 0, ?)
                """,
                (
                    room_id,
                    clean_title,
                    clean_topic,
                    mode,
                    json.dumps(cleaned_paths, ensure_ascii=False),
                    json.dumps(effective_rubric, ensure_ascii=False),
                    1 if anonymous else 0,
                    max_rounds,
                    now,
                ),
            )
            for spec, seat in seat_assignments:
                conn.execute(
                    """
                    INSERT INTO participants (
                        room_id, participant_id, seat, role, model
                    ) VALUES (?, ?, ?, ?, ?)
                    """,
                    (room_id, spec.id, seat, spec.role, spec.model),
                )

        return {
            "room_id": room_id,
            "title": clean_title,
            "mode": mode,
            "phase": "blind",
            "anonymous": anonymous,
            "max_rounds": max_rounds,
            "rubric": effective_rubric,
            "context_paths": cleaned_paths,
            "participants": [
                {
                    "participant_id": spec.id,
                    "seat": seat,
                    "role": spec.role,
                    "model": spec.model,
                }
                for spec, seat in sorted(seat_assignments, key=lambda x: x[1])
            ],
            "next_step": (
                "Dispatch each participant independently (do NOT share other participants' claims "
                "or seat mappings). Instruct each to call room_brief(room_id, participant_id), "
                "investigate independently, then call room_commit_blind(...)."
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
                        COUNT(*) AS total,
                        SUM(blind_committed) AS blind_done,
                        SUM(cross_exam_done) AS exam_done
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
                        "participants_total": int(counts["total"]),
                        "blind_committed": int(counts["blind_done"] or 0),
                        "cross_exam_done": int(counts["exam_done"] or 0),
                        "claim_count": int(claim_cnt["cnt"]),
                        "signoff_status": verdict["signoff_status"] if verdict else None,
                        "created_at": float(room["created_at"]),
                    }
                )
            return results

    def get_brief(self, *, room_id: str, participant_id: str) -> dict[str, Any]:
        with self._transaction(write=False) as conn:
            room = self._get_room(conn, room_id)
            participants = self._get_participants(conn, room_id)
            me = self._require_participant(participants, participant_id, room_id)

            total = len(participants)
            committed = sum(int(p["blind_committed"]) for p in participants.values())
            exam_done = sum(int(p["cross_exam_done"]) for p in participants.values())
            phase = str(room["phase"])

            if phase == "blind":
                if int(me["blind_committed"]):
                    instruction = (
                        "Your blind review is committed. The board remains LOCKED until all "
                        f"{total} participants commit ({committed}/{total} done). Stop here and "
                        "wait for the orchestrator to start the cross-examination round."
                    )
                else:
                    instruction = (
                        "PHASE 1 (BLIND COMMIT): Investigate independently using your own tools "
                        "(inspect code, run commands/repros, trace failure paths). Do NOT guess or "
                        "reference other seats. Every claim MUST include concrete grounding "
                        "(code_ref, scenario_trace, cmd_output, quantitative, or constraint_ref) "
                        "and choose the right track (correctness / architecture / quick_win). "
                        "When ready, call room_commit_blind(...) and end your turn."
                    )
            elif phase == "cross_exam":
                if int(me["cross_exam_done"]):
                    instruction = (
                        "You have already marked cross-examination complete. If new challenges "
                        "target your claims, you may still respond via room_act(...)."
                    )
                else:
                    instruction = (
                        "PHASE 2 (ADVERSARIAL CROSS-EXAM): Call room_board(room_id, participant_id) "
                        "and room_claim_detail(...) to inspect ALL peer claims — especially P0/P1 "
                        "and unexamined claims so no valid finding is silently dropped. "
                        "ANTI-SYCOPHANCY RULES: (1) Only CONCEDE your own claim if concrete "
                        "counter-evidence disproves the FACT; if the fact stands and only priority "
                        "changes, use REFINE (severity/track) instead of CONCEDE! (2) Every "
                        "CHALLENGE and VERIFY must cite fresh grounding from your own inspection. "
                        "(3) Use MARK_TRADEOFF for genuine premise/value forks instead of forcing "
                        "fake agreement. (4) Use room_add_claim for newly uncovered second-order "
                        "findings. Finish with room_complete_cross_exam(...)."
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
                "context_paths": json.loads(room["context_paths_json"]),
                "rubric": json.loads(room["rubric_json"]),
                "your_seat": str(me["seat"]),
                "your_role": str(me["role"]),
                "your_blind_committed": bool(me["blind_committed"]),
                "your_cross_exam_done": bool(me["cross_exam_done"]),
                "progress": {
                    "participants_total": total,
                    "blind_committed": committed,
                    "cross_exam_done": exam_done,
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
    ) -> dict[str, Any]:
        clean_summary = summary.strip()
        if len(clean_summary) < 5:
            raise DeliberationError("INVALID_INPUT", "summary must be at least 5 characters.")
        if not claims:
            raise DeliberationError(
                "EMPTY_CLAIMS",
                "At least one grounded claim is required to commit a blind review.",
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
                        original_severity, track, original_track, effort, title,
                        statement, grounding_json, options_json, mitigation,
                        origin_phase, status, created_seq, updated_seq, created_at
                    ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, 'blind', 'open', ?, ?, ?)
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
                """
                UPDATE participants
                SET blind_committed = 1, blind_score = ?, blind_summary = ?, blind_committed_at = ?
                WHERE room_id = ? AND participant_id = ?
                """,
                (score, clean_summary, now, room_id, participant_id),
            )

            committed_count = sum(int(p["blind_committed"]) for p in participants.values()) + 1
            total_count = len(participants)
            unlocked = committed_count >= total_count
            new_phase: RoomPhase = "cross_exam" if unlocked else "blind"

            conn.execute(
                """
                UPDATE rooms
                SET seq = ?, claim_counter = ?, phase = ?,
                    unlocked_at = CASE WHEN ? THEN ? ELSE unlocked_at END
                WHERE id = ?
                """,
                (seq, claim_counter, new_phase, 1 if unlocked else 0, now, room_id),
            )

        return {
            "room_id": room_id,
            "your_seat": str(me["seat"]),
            "committed_claims": assigned_ids,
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
            conn.execute(
                """
                UPDATE rooms
                SET phase = 'cross_exam', unlocked_at = ?, unlock_reason = ?
                WHERE id = ?
                """,
                (now, clean_reason, room_id),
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
            if participant_id is not None:
                self._require_participant(participants, participant_id, room_id)

            phase = str(room["phase"])
            total = len(participants)
            committed = sum(int(p["blind_committed"]) for p in participants.values())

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

            actions_by_claim = self._load_claim_actions(conn, room_id)
            claim_rows = conn.execute(
                "SELECT * FROM claims WHERE room_id = ? AND updated_seq > ? ORDER BY created_seq",
                (room_id, since_seq),
            ).fetchall()

            allowed_statuses = set(status_filter) if status_filter else None
            claims_out: list[dict[str, Any]] = []
            unexamined_for_viewer: list[str] = []

            for row in claim_rows:
                cid = str(row["claim_id"])
                author_id = str(row["author_participant_id"])
                acts = actions_by_claim.get(cid, [])
                status, challengers, verifiers, tradeoffs, peer_reviewers = compute_claim_status(
                    author_id, acts
                )
                if (
                    participant_id is not None
                    and author_id != participant_id
                    and participant_id not in peer_reviewers
                    and status != "retracted"
                ):
                    unexamined_for_viewer.append(cid)

                if allowed_statuses is not None and status not in allowed_statuses:
                    continue
                grounding = json.loads(row["grounding_json"])
                claims_out.append(
                    {
                        "claim_id": cid,
                        "kind": str(row["kind"]),
                        "severity": str(row["severity"]),
                        "original_severity": str(row["original_severity"]),
                        "track": str(row["track"]),
                        "effort": str(row["effort"]),
                        "status": status,
                        "title": str(row["title"]),
                        "statement": str(row["statement"]),
                        "author": self._display_actor(
                            room, participants, author_id, participant_id
                        ),
                        "grounding_refs": [f"{g['type']}:{g['ref']}" for g in grounding],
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

            claims_out.sort(
                key=lambda c: (
                    0 if c["status"] == "contested" else (1 if c["peer_review_count"] == 0 else 2),
                    SEVERITY_ORDER.get(c["severity"], 9),
                    TRACK_ORDER.get(c["track"], 9),
                    c["claim_id"],
                )
            )

            seat_summaries: list[dict[str, Any]] = []
            for part in participants.values():
                if not int(part["blind_committed"]):
                    continue
                entry: dict[str, Any] = {
                    "actor": self._display_actor(
                        room, participants, str(part["participant_id"]), participant_id
                    ),
                    "blind_score": part["blind_score"],
                    "blind_summary": part["blind_summary"],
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
                "seq": int(room["seq"]),
                "since_seq": since_seq,
                "seat_summaries": seat_summaries,
                "claims": claims_out,
                "progress": {
                    "participants_total": total,
                    "blind_committed": committed,
                    "cross_exam_done": sum(
                        int(p["cross_exam_done"]) for p in participants.values()
                    ),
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
                status, challengers, verifiers, tradeoffs, _ = compute_claim_status(
                    str(row["author_participant_id"]), acts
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
                        "status": status,
                        "title": str(row["title"]),
                        "statement": str(row["statement"]),
                        "author": self._display_actor(
                            room, participants, str(row["author_participant_id"]), participant_id
                        ),
                        "grounding": json.loads(row["grounding_json"]),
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
                                "note": str(a["note"]),
                                "grounding": a["grounding"],
                                "refuted_by_action_id": a["refuted_by_action_id"],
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

    def act_on_claim(
        self,
        *,
        room_id: str,
        participant_id: str,
        claim_id: str,
        action: ActionType,
        note: str,
        grounding: list[Grounding] | None = None,
        refuted_by_action_id: int | None = None,
        proposed_severity: Severity | None = None,
        proposed_track: Track | None = None,
        updated_mitigation: str | None = None,
    ) -> dict[str, Any]:
        clean_note = note.strip()
        if len(clean_note) < 5:
            raise DeliberationError("INVALID_INPUT", "note must be at least 5 characters.")
        anchors = grounding or []
        if action in ("CHALLENGE", "VERIFY") and not anchors:
            raise DeliberationError(
                "GROUNDING_REQUIRED",
                f"Action '{action}' requires at least one concrete grounding anchor "
                "(code_ref, scenario_trace, cmd_output, quantitative, or constraint_ref).",
            )

        now = time.time()
        with self._transaction(write=True) as conn:
            room = self._get_room(conn, room_id)
            if str(room["phase"]) != "cross_exam":
                raise DeliberationError(
                    "PHASE_MISMATCH",
                    f"Cannot act on claims while room is in phase '{room['phase']}'.",
                )
            participants = self._get_participants(conn, room_id)
            self._require_participant(participants, participant_id, room_id)

            claim = conn.execute(
                "SELECT * FROM claims WHERE room_id = ? AND claim_id = ?",
                (room_id, claim_id),
            ).fetchone()
            if claim is None:
                raise DeliberationError(
                    "CLAIM_NOT_FOUND",
                    f"Claim '{claim_id}' does not exist in room '{room_id}'.",
                )

            author_id = str(claim["author_participant_id"])
            existing_acts = self._load_claim_actions(conn, room_id, claim_id).get(claim_id, [])
            _, existing_challengers, _, _, _ = compute_claim_status(author_id, existing_acts)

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

            # Anti-over-concession guard: prevent polite self-retraction without factual refutation.
            if action == "CONCEDE":
                if participant_id == author_id:
                    valid_challenge_ids = {
                        int(a["id"])
                        for a in existing_acts
                        if str(a["action"]) == "CHALLENGE"
                        and str(a["actor_participant_id"]) != author_id
                    }
                    has_valid_refutation_ref = (
                        refuted_by_action_id is not None
                        and refuted_by_action_id in valid_challenge_ids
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

            seq = int(room["seq"]) + 1
            conn.execute(
                """
                INSERT INTO actions (
                    room_id, claim_id, actor_participant_id, action, note,
                    grounding_json, refuted_by_action_id, proposed_severity,
                    proposed_track, updated_mitigation, seq, created_at
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    room_id,
                    claim_id,
                    participant_id,
                    action,
                    clean_note,
                    json.dumps([g.model_dump() for g in anchors], ensure_ascii=False),
                    refuted_by_action_id,
                    proposed_severity,
                    proposed_track,
                    updated_mitigation.strip() if updated_mitigation is not None else None,
                    seq,
                    now,
                ),
            )

            all_acts = self._load_claim_actions(conn, room_id, claim_id).get(claim_id, [])
            new_status, challengers, verifiers, tradeoffs, _ = compute_claim_status(
                author_id, all_acts
            )

            new_severity = str(claim["severity"])
            new_track = str(claim["track"])
            new_mitigation = str(claim["mitigation"])
            if action == "REFINE" and participant_id == author_id:
                if proposed_severity is not None:
                    new_severity = proposed_severity
                if proposed_track is not None:
                    new_track = proposed_track
                if updated_mitigation is not None and updated_mitigation.strip():
                    new_mitigation = updated_mitigation.strip()

            conn.execute(
                """
                UPDATE claims
                SET status = ?, severity = ?, track = ?, mitigation = ?, updated_seq = ?
                WHERE room_id = ? AND claim_id = ?
                """,
                (new_status, new_severity, new_track, new_mitigation, seq, room_id, claim_id),
            )
            conn.execute("UPDATE rooms SET seq = ? WHERE id = ?", (seq, room_id))

        return {
            "room_id": room_id,
            "claim_id": claim_id,
            "action": action,
            "new_status": new_status,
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
            me = self._require_participant(participants, participant_id, room_id)

            seq = int(room["seq"]) + 1
            claim_counter = int(room["claim_counter"]) + 1
            cid = f"C{claim_counter}"
            conn.execute(
                """
                INSERT INTO claims (
                    room_id, claim_id, author_participant_id, kind, severity,
                    original_severity, track, original_track, effort, title,
                    statement, grounding_json, options_json, mitigation,
                    origin_phase, status, created_seq, updated_seq, created_at
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, 'cross_exam', 'open', ?, ?, ?)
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
    ) -> dict[str, Any]:
        clean_summary = summary.strip()
        if len(clean_summary) < 5:
            raise DeliberationError("INVALID_INPUT", "summary must be at least 5 characters.")
        if revised_score is not None and not (0.0 <= revised_score <= 10.0):
            raise DeliberationError("INVALID_SCORE", "revised_score must be between 0 and 10.")

        now = time.time()
        priorities = [p.strip() for p in (top_priorities or []) if p.strip()]
        with self._transaction(write=True) as conn:
            room = self._get_room(conn, room_id)
            if str(room["phase"]) != "cross_exam":
                raise DeliberationError(
                    "PHASE_MISMATCH",
                    f"Cannot complete cross-exam in phase '{room['phase']}'.",
                )
            participants = self._get_participants(conn, room_id)
            me = self._require_participant(participants, participant_id, room_id)

            # Check whether this participant examined any peer claims (if peer claims exist).
            peer_claims = conn.execute(
                """
                SELECT claim_id, severity, status FROM claims
                WHERE room_id = ? AND author_participant_id != ? AND status != 'retracted'
                """,
                (room_id, participant_id),
            ).fetchall()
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
            if peer_claims and not acted_peer_claims:
                raise DeliberationError(
                    "NO_PEER_EXAMINATION",
                    "You have not acted on any peer claim yet. Inspect peer claims via "
                    "room_board / room_claim_detail and record at least one grounded action "
                    "(VERIFY, CHALLENGE, or MARK_TRADEOFF) before completing cross-examination.",
                )

            unexamined_high = [
                str(r["claim_id"])
                for r in peer_claims
                if str(r["severity"]) in ("P0", "P1")
                and str(r["claim_id"]) not in acted_peer_claims
            ]

            seq = int(room["seq"]) + 1
            conn.execute(
                """
                UPDATE participants
                SET cross_exam_done = 1,
                    cross_exam_score = ?,
                    cross_exam_summary = ?,
                    cross_exam_priorities_json = ?,
                    cross_exam_done_at = ?
                WHERE room_id = ? AND participant_id = ?
                """,
                (
                    revised_score,
                    clean_summary,
                    json.dumps(priorities, ensure_ascii=False),
                    now,
                    room_id,
                    participant_id,
                ),
            )
            conn.execute("UPDATE rooms SET seq = ? WHERE id = ?", (seq, room_id))

            refreshed = self._get_participants(conn, room_id)
            committed_total = sum(int(p["blind_committed"]) for p in refreshed.values())
            done_count = sum(int(p["cross_exam_done"]) for p in refreshed.values())
            ready = done_count >= committed_total

        return {
            "room_id": room_id,
            "your_seat": str(me["seat"]),
            "peer_claims_examined": len(acted_peer_claims),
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
            actions_by_claim = self._load_claim_actions(conn, room_id)
            claim_rows = conn.execute(
                "SELECT * FROM claims WHERE room_id = ? ORDER BY created_seq",
                (room_id,),
            ).fetchall()

            # Claim Conservation Gate: do not silently swallow unexamined P0/P1 claims!
            unexamined_high: list[str] = []
            for row in claim_rows:
                cid = str(row["claim_id"])
                acts = actions_by_claim.get(cid, [])
                status, _, _, _, peer_reviewers = compute_claim_status(
                    str(row["author_participant_id"]), acts
                )
                if str(row["severity"]) in ("P0", "P1") and status == "open" and not peer_reviewers:
                    unexamined_high.append(cid)

            if unexamined_high and not allow_unexamined:
                raise DeliberationError(
                    "UNEXAMINED_HIGH_SEVERITY_CLAIMS",
                    f"Cannot finalize while P0/P1 claims {unexamined_high} have zero peer review "
                    "(anti-dropping guard). Have at least one peer VERIFY, CHALLENGE, or "
                    "MARK_TRADEOFF them, or call room_finalize(allow_unexamined=True) to explicitly "
                    "record them as preserved minority findings.",
                )

            # Mark phase finalized first so helper labels reveal true identities.
            conn.execute(
                "UPDATE rooms SET phase = 'finalized', finalized_at = ? WHERE id = ?",
                (now, room_id),
            )
            room = self._get_room(conn, room_id)

            enriched_claims: list[dict[str, Any]] = []
            for row in claim_rows:
                cid = str(row["claim_id"])
                acts = actions_by_claim.get(cid, [])
                status, challengers, verifiers, tradeoffs, peer_reviewers = compute_claim_status(
                    str(row["author_participant_id"]), acts
                )
                conn.execute(
                    "UPDATE claims SET status = ? WHERE room_id = ? AND claim_id = ?",
                    (status, room_id, cid),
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
                        "status": status,
                        "title": str(row["title"]),
                        "statement": str(row["statement"]),
                        "author": self._display_actor(
                            room, participants, str(row["author_participant_id"])
                        ),
                        "grounding": json.loads(row["grounding_json"]),
                        "options": json.loads(row["options_json"]),
                        "mitigation": str(row["mitigation"]),
                        "origin_phase": str(row["origin_phase"]),
                        "peer_review_count": len(peer_reviewers),
                        "unilateral": len(peer_reviewers) == 0 and status != "retracted",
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
                                "note": str(a["note"]),
                                "grounding": a["grounding"],
                                "refuted_by_action_id": a["refuted_by_action_id"],
                                "proposed_severity": a["proposed_severity"],
                                "proposed_track": a["proposed_track"],
                            }
                            for a in acts
                        ],
                    }
                )

            enriched_claims.sort(
                key=lambda c: (
                    SEVERITY_ORDER.get(c["severity"], 9),
                    TRACK_ORDER.get(c["track"], 9),
                    c["claim_id"],
                )
            )

            blocking_p0 = [
                c
                for c in enriched_claims
                if c["severity"] == "P0"
                and c["status"] != "retracted"
                and (c["status"] == "contested" or (c["kind"] == "RISK" and not c["mitigation"]))
            ]
            verified_p0_with_mitigation = [
                c
                for c in enriched_claims
                if c["severity"] == "P0"
                and c["status"] in ("verified", "open")
                and c["kind"] == "RISK"
                and bool(c["mitigation"])
            ]
            unresolved_p1 = [
                c for c in enriched_claims if c["severity"] == "P1" and c["status"] == "contested"
            ]
            human_tradeoffs = [c for c in enriched_claims if c["status"] == "tradeoff"]
            quick_wins = [
                c
                for c in enriched_claims
                if c["track"] == "quick_win" and c["status"] != "retracted"
            ]
            preserved_minority = [c for c in enriched_claims if c["unilateral"]]

            if blocking_p0:
                signoff_status: SignoffStatus = "NO_GO"
            elif verified_p0_with_mitigation or unresolved_p1 or human_tradeoffs:
                signoff_status = "CONDITIONAL_GO"
            else:
                signoff_status = "GO"

            reveal_map = [
                {
                    "seat": str(p["seat"]),
                    "participant_id": str(p["participant_id"]),
                    "model": str(p["model"]),
                    "role": str(p["role"]),
                    "blind_committed": bool(p["blind_committed"]),
                    "blind_score": p["blind_score"],
                    "cross_exam_done": bool(p["cross_exam_done"]),
                    "cross_exam_score": p["cross_exam_score"],
                    "cross_exam_summary": p["cross_exam_summary"],
                    "top_priorities": (
                        json.loads(p["cross_exam_priorities_json"])
                        if p["cross_exam_priorities_json"]
                        else []
                    ),
                }
                for p in participants.values()
            ]

            counts_by_status: dict[str, int] = {}
            counts_by_track: dict[str, int] = {}
            for c in enriched_claims:
                counts_by_status[c["status"]] = counts_by_status.get(c["status"], 0) + 1
                counts_by_track[c["track"]] = counts_by_track.get(c["track"], 0) + 1

            markdown_report = _render_markdown_report(
                room=room,
                signoff_status=signoff_status,
                reveal_map=reveal_map,
                claims=enriched_claims,
                blocking_p0=blocking_p0,
                human_tradeoffs=human_tradeoffs,
                quick_wins=quick_wins,
                preserved_minority=preserved_minority,
                chair_notes=chair_notes.strip(),
            )

            verdict: dict[str, Any] = {
                "room_id": room_id,
                "title": str(room["title"]),
                "mode": str(room["mode"]),
                "phase": "finalized",
                "signoff_status": signoff_status,
                "counts_by_status": counts_by_status,
                "counts_by_track": counts_by_track,
                "blocking_claim_ids": [c["claim_id"] for c in blocking_p0],
                "human_tradeoff_claim_ids": [c["claim_id"] for c in human_tradeoffs],
                "quick_win_claim_ids": [c["claim_id"] for c in quick_wins],
                "preserved_minority_claim_ids": [c["claim_id"] for c in preserved_minority],
                "reveal_map": reveal_map,
                "claims": enriched_claims,
                "markdown_report": markdown_report,
            }
            conn.execute(
                "UPDATE rooms SET verdict_json = ? WHERE id = ?",
                (json.dumps(verdict, ensure_ascii=False), room_id),
            )
            return verdict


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
    chair_notes: str,
) -> str:
    lines: list[str] = [
        f"# Deliberation Verdict: {room['title']}",
        "",
        f"- **Room ID**: `{room['id']}`",
        f"- **Mode**: `{room['mode']}`",
        f"- **Sign-off Gate**: **{signoff_status}**",
        "",
        "## 1. Seat Reveal & Score Evolution",
        "",
        "| Seat | Participant | Model | Role | Blind Score | Post-Exam Score |",
        "|---|---|---|---|---:|---:|",
    ]
    for p in reveal_map:
        b_score = f"{p['blind_score']:.1f}" if p["blind_score"] is not None else "-"
        c_score = f"{p['cross_exam_score']:.1f}" if p["cross_exam_score"] is not None else "-"
        lines.append(
            f"| {p['seat']} | `{p['participant_id']}` | {p['model'] or '-'} | "
            f"{p['role'] or '-'} | {b_score} | {c_score} |"
        )

    # Full Disposition Ledger: guarantees zero silent dropping of ANY submitted claim!
    lines.extend(
        [
            "",
            "## 2. Full Claim Disposition Ledger (Zero-Dropping Accounting)",
            "",
            "| ID | Author | Kind | Track | Effort | Severity (Orig→Final) | Status | Peer Reviews | Title |",
            "|---|---|---|---|---|---|---|---:|---|",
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
        lines.append(
            f"| {c['claim_id']} | {who} | `{c['kind']}` | `{c['track']}` | `{c['effort']}` | "
            f"`{sev}` | `{c['status']}` | {c['peer_review_count']} | {c['title']} |"
        )

    def _append_claim_block(heading: str, subset: list[dict[str, Any]]) -> None:
        lines.extend(["", f"## {heading}", ""])
        if not subset:
            lines.append("_None._")
            return
        for c in subset:
            author = c["author"]
            who = f"{author['seat']} ({author.get('participant_id', '')})"
            lines.append(
                f"### [{c['claim_id']}] `{c['severity']}` · `{c['track']}` · `{c['kind']}` · "
                f"`{c['status']}` (effort `{c['effort']}`) — {c['title']}"
            )
            lines.append(f"- **Author**: {who} (`{c['origin_phase']}`)")
            lines.append(f"- **Statement**: {c['statement']}")
            refs = "; ".join(f"`{g['type']}` `{g['ref']}`: {g['detail']}" for g in c["grounding"])
            lines.append(f"- **Grounding**: {refs}")
            if c["options"]:
                opts = "; ".join(
                    f"{'**' if o['recommended'] else ''}{o['option']}"
                    f"{'**' if o['recommended'] else ''} (+{o['pros']} / -{o['cons']})"
                    for o in c["options"]
                )
                lines.append(f"- **Options**: {opts}")
            if c["mitigation"]:
                lines.append(f"- **Mitigation / Action**: {c['mitigation']}")
            if c["verifiers"]:
                lines.append(f"- **Verified by**: {', '.join(c['verifiers'])}")
            if c["active_challengers"]:
                lines.append(f"- **Unresolved Challenges**: {', '.join(c['active_challengers'])}")
            for act in c["actions"]:
                ref_note = (
                    f" [refuted_by=#{act['refuted_by_action_id']}]"
                    if act["refuted_by_action_id"] is not None
                    else ""
                )
                lines.append(
                    f"  - `#{act['id']} {act['action']}` by {act['actor']}{ref_note}: {act['note']}"
                )
            lines.append("")

    _append_claim_block("3. Blocking Items (Must Resolve Before Go)", blocking_p0)

    verified_main = [
        c
        for c in claims
        if c["status"] == "verified" and c["track"] in ("correctness", "architecture")
    ]
    _append_claim_block("4. Verified Consensus (Correctness & Architecture Tracks)", verified_main)

    _append_claim_block("5. Quick Wins Track (Low-Risk, Do Not Bury in P2)", quick_wins)

    contested = [c for c in claims if c["status"] == "contested" and c not in blocking_p0]
    _append_claim_block("6. Remaining Contested Claims", contested)

    _append_claim_block("7. Trade-offs Requiring Human Decision", human_tradeoffs)

    _append_claim_block(
        "8. Preserved Unilateral / Minority Findings (Unexamined by Peers)", preserved_minority
    )

    assumptions = [c for c in claims if c["kind"] == "ASSUMPTION" and c["status"] != "retracted"]
    _append_claim_block("9. Explicit Assumptions & Guardrails", assumptions)

    retracted = [c for c in claims if c["status"] == "retracted"]
    _append_claim_block("10. Retracted / Factually Disproven Claims", retracted)

    if chair_notes:
        lines.extend(["", "## 11. Chair Notes", "", chair_notes])

    return "\n".join(lines).strip() + "\n"
