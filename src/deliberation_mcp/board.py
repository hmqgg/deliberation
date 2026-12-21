"""Minimal multi-LLM discussion board engine with optional blind commit, anonymity, and live presence."""

from __future__ import annotations

import json
import random
import secrets
import sqlite3
import time
from collections.abc import Callable, Iterator, Mapping, Sequence
from pathlib import Path
from typing import Any, Literal, Self

from pydantic import BaseModel, ConfigDict, Field, ValidationError, field_validator, model_validator

from deliberation_mcp import stats
from deliberation_mcp.db import default_db_path, init_schema, transaction
from deliberation_mcp.review import Coverage, Review

RoomPhase = Literal["blind", "open", "closed"]
ReplyStance = Literal["comment", "agree", "challenge", "refine", "question", "withdraw", "merge_into"]
PointStatus = Literal["open", "agreed", "contested", "withdrawn", "merged"]

_NATO_CALLSIGNS = (
    "ALFA", "BRAVO", "CHARLIE", "DELTA", "ECHO", "FOXTROT", "GOLF", "HOTEL", "INDIA",
    "JULIETT", "KILO", "LIMA", "MIKE", "NOVEMBER", "OSCAR", "PAPA", "QUEBEC", "ROMEO",
    "SIERRA", "TANGO", "UNIFORM", "VICTOR", "WHISKEY", "X-RAY", "YANKEE", "ZULU",
)


class BoardError(ValueError):
    """Structured domain error surfaced cleanly to MCP callers."""

    def __init__(self, code: str, message: str) -> None:
        super().__init__(f"{code}: {message}")
        self.code = code
        self.message = message


def _parse_input[T: BaseModel](model: type[T], value: object) -> T:
    try:
        return model.model_validate(value)
    except ValidationError as err:
        error = err.errors()[0]
        field = ".".join(map(str, (model.__name__, *error["loc"])))
        raise BoardError("INVALID_INPUT", f"{field}: {error['msg']}") from err


class ParticipantInput(BaseModel):
    """Participant metadata registered when opening a room."""

    model_config = ConfigDict(str_strip_whitespace=True, revalidate_instances="always")

    model: str = Field(
        min_length=1,
        description="Exact model ID used for dispatch, including any version. No shorthand or placeholders.",
    )
    id: str | None = Field(
        default=None, min_length=1, description="Omit for a random NATO callsign. IDs must be unique ignoring case."
    )
    effort: str = Field(default="", description="Optional reasoning effort label.")

    @model_validator(mode="after")
    def _normalize_model_effort(self) -> Self:
        self.model, self.effort = stats.normalize_model_effort(self.model, self.effort)
        return self


class PostItem(BaseModel):
    """A lightweight discussion point posted to the board."""

    body: str = Field(description="Concise Markdown content (include file refs or evidence inline).")
    title: str = Field(default="", description="Optional short headline (auto-derived if omitted).")
    kind: str = Field(default="", description="Optional freeform tag (e.g. issue, proposal, question, decision).")
    refs: list[str] = Field(default_factory=list, description="Optional pointers like 'src/foo.py:42'.")

    @field_validator("body")
    @classmethod
    def _non_empty_body(cls, value: str) -> str:
        cleaned = value.strip()
        if not cleaned:
            raise ValueError("item.body must not be empty")
        return cleaned

    @field_validator("title", "kind")
    @classmethod
    def _trim_opt(cls, value: str) -> str:
        return value.strip()

    @field_validator("refs")
    @classmethod
    def _clean_refs(cls, value: list[str]) -> list[str]:
        return [r.strip() for r in value if r and r.strip()]


class ReplyItem(BaseModel):
    """A threaded reply or stance reaction on an existing point."""

    target_id: str = Field(description="Point ID to reply to (e.g. 'P1').")
    body: str = Field(description="Concise Markdown reply.")
    stance: ReplyStance = Field(
        default="comment",
        description="comment | agree | challenge | refine | question | withdraw | merge_into.",
    )
    merge_target_id: str | None = Field(
        default=None,
        description="Canonical point ID when stance='merge_into' (author-only).",
    )
    refs: list[str] = Field(default_factory=list, description="Optional evidence pointers.")

    @field_validator("target_id", "body")
    @classmethod
    def _non_empty(cls, value: str) -> str:
        cleaned = value.strip()
        if not cleaned:
            raise ValueError("field must not be empty")
        return cleaned

    @field_validator("merge_target_id")
    @classmethod
    def _trim_merge_target(cls, value: str | None) -> str | None:
        if value is None:
            return None
        cleaned = value.strip()
        return cleaned or None

    @field_validator("refs")
    @classmethod
    def _clean_refs(cls, value: list[str]) -> list[str]:
        return [r.strip() for r in value if r and r.strip()]


def _seat_label(index: int) -> str:
    return f"Seat-{chr(ord('A') + index)}" if index < 26 else f"Seat-{index + 1}"


def _assign_participants(
    specs: Sequence[ParticipantInput], *, anonymous: bool
) -> list[dict[str, str]]:
    # Reserve all custom IDs first. The viewer displays them in uppercase.
    reserved: set[str] = set()
    for spec in specs:
        if spec.id is None:
            continue
        key = spec.id.upper()
        if key in reserved:
            raise BoardError("DUPLICATE_PARTICIPANT", f"Duplicate participant '{spec.id}'.")
        reserved.add(key)

    pool = [name for name in _NATO_CALLSIGNS if name not in reserved]
    needed = len(specs) - len(reserved)
    if needed > len(pool):
        extra = needed - len(pool)
        raise BoardError(
            "CALLSIGN_POOL_EXHAUSTED",
            f"Only {len(pool)} callsigns available. Supply {extra} more custom "
            f"{'ID' if extra == 1 else 'IDs'} outside the NATO alphabet.",
        )
    rng = random.SystemRandom()
    callsigns = iter(rng.sample(pool, needed))
    # Shuffle seat labels independently, keeping the dispatch roster in request order.
    seats = [_seat_label(i) for i in range(len(specs))]
    if anonymous:
        rng.shuffle(seats)
    return [
        {
            "participant_id": spec.id or next(callsigns),
            "seat": seat,
            "model": spec.model,
            "effort": spec.effort,
        }
        for spec, seat in zip(specs, seats, strict=True)
    ]


def _auto_title(body: str, title: str = "") -> str:
    if title:
        return title
    first_line = next((line.strip().lstrip("#-* ") for line in body.splitlines() if line.strip()), "")
    if len(first_line) <= 72:
        return first_line or "(untitled)"
    return first_line[:71].rstrip() + "…"


def _resolve_merge_target(point_id: str, merge_map: Mapping[str, str]) -> str:
    cur = point_id
    seen = {cur}
    while cur in merge_map:
        nxt = merge_map[cur]
        if nxt in seen:
            break
        seen.add(nxt)
        cur = nxt
    return cur


def _land_standing_challenges(
    standing: Mapping[str, str],
    landed: dict[str, set[str]],
    only_target: str | None = None,
) -> None:
    for challenger, target in standing.items():
        if only_target is None or target == only_target:
            landed.setdefault(challenger, set()).add(target)


def _outcomes(
    tags: list[str],
    candidates: Mapping[str, str],
    *,
    blind_authors: int,
    validate_for: str | None = None,
) -> dict[str, Any]:
    """Decode merge evidence and explicit outcomes. Unrecognized legacy tags stay freeform."""
    if not tags and blind_authors < 2:
        return {}
    keys = {tag.strip().lower() for tag in tags}
    outcome: dict[str, Any] = {}
    overlap = blind_authors >= 2 or bool(keys & stats._BLIND_OVERLAP_TAGS)
    if "no_blind_overlap" in keys and (not blind_authors or overlap):
        if validate_for:
            raise BoardError(
                "INVALID_INPUT",
                f"{validate_for}: no_blind_overlap requires a blind point without overlap evidence.",
            )
    elif blind_authors and (overlap or "no_blind_overlap" in keys):
        outcome["blind_overlap"] = overlap

    adopted = bool(keys & {"adopted", "adopted_with_changes", "采纳", "采纳修订", "部分采纳"})
    declined = bool(keys & {"not_adopted", "未采纳"})
    if adopted != declined:
        outcome["adopted"] = adopted
    elif adopted and validate_for:
        raise BoardError("INVALID_INPUT", f"{validate_for}: conflicting adoption tags.")

    credited = {
        t.removeprefix("corrected_by:").strip().upper()
        for t in keys if t.startswith("corrected_by:")
    }
    if credited and ("no_correction" in keys or not credited.issubset(candidates)):
        if validate_for:
            raise BoardError(
                "INVALID_INPUT",
                f"{validate_for}: credit a peer challenge, question, refinement or comment "
                "on this point before withdrawal (e.g. corrected_by:R3), or use no_correction.",
            )
    elif credited or "no_correction" in keys:
        outcome["corrected_by"] = [rid for rid in candidates if rid in credited]
    return outcome


def _read_cursor(room: sqlite3.Row, since_seq: int, seat: sqlite3.Row | None) -> int:
    """An active seat can replay older reads, but a write receipt cannot skip peer entries."""
    cursor = max(0, since_seq)
    if room["phase"] == "open" and seat is not None and seat["excluded_at"] is None:
        cursor = min(cursor, int(seat["last_read_seq"]))
    # Unlock, closing and later tag edits change the snapshot without adding entries.
    snapshot_seq = room["seq"] if room["phase"] == "closed" else room["unlocked_seq"]
    return 0 if cursor < snapshot_seq else cursor


class DiscussionBoard:
    """Process-safe SQLite WAL blackboard for heterogeneous LLM discussions."""

    def __init__(self, db_path: Path | str | None = None) -> None:
        self.db_path = Path(db_path).expanduser() if db_path is not None else default_db_path()
        self.db_path.parent.mkdir(parents=True, exist_ok=True)
        init_schema(self.db_path)

    def _get_room(self, conn: sqlite3.Connection, room_id: str) -> sqlite3.Row:
        row = conn.execute("SELECT * FROM rooms WHERE id = ?", (room_id,)).fetchone()
        if row is None:
            raise BoardError("ROOM_NOT_FOUND", f"Room '{room_id}' does not exist.")
        return row

    def _get_participants(self, conn: sqlite3.Connection, room_id: str) -> dict[str, sqlite3.Row]:
        rows = conn.execute(
            "SELECT * FROM participants WHERE room_id = ? ORDER BY seat",
            (room_id,),
        ).fetchall()
        return {str(r["participant_id"]): r for r in rows}

    def _require_participant(
        self, participants: Mapping[str, sqlite3.Row], participant_id: str, room_id: str
    ) -> sqlite3.Row:
        row = participants.get(participant_id)
        if row is None:
            raise BoardError(
                "UNKNOWN_PARTICIPANT",
                f"Participant '{participant_id}' is not in room '{room_id}'.",
            )
        return row

    def _require_active(
        self, participants: Mapping[str, sqlite3.Row], participant_id: str, room_id: str
    ) -> sqlite3.Row:
        row = self._require_participant(participants, participant_id, room_id)
        if row["excluded_at"] is not None:
            raise BoardError(
                "PARTICIPANT_EXCLUDED",
                f"Participant '{participant_id}' was skipped on early unlock.",
            )
        return row

    def _actor_label(
        self,
        room: sqlite3.Row,
        participants: Mapping[str, sqlite3.Row],
        actor_id: str,
        *,
        reveal: bool = False,
    ) -> str:
        part = participants.get(actor_id)
        if part is None:
            return actor_id
        show_real = reveal or (not bool(room["anonymous"])) or str(room["phase"]) == "closed"
        if not show_real:
            return str(part["seat"])
        model = str(part["model"] or "")
        effort = str(part["effort"] or "")
        suffix = f"{model} · {effort}" if model and effort else (model or effort)
        if suffix:
            return f"{part['seat']} [{part['participant_id']} ({suffix})]"
        return f"{part['seat']} [{part['participant_id']}]"

    def _actor_obj(
        self,
        room: sqlite3.Row,
        participants: Mapping[str, sqlite3.Row],
        actor_id: str,
        viewer_id: str | None = None,
        *,
        reveal: bool = False,
    ) -> dict[str, Any]:
        part = participants[actor_id]
        show_real = reveal or (not bool(room["anonymous"])) or str(room["phase"]) == "closed"
        obj: dict[str, Any] = {
            "seat": str(part["seat"]),
            "is_self": viewer_id is not None and actor_id == viewer_id,
        }
        if show_real:
            obj["participant_id"] = str(part["participant_id"])
            if part["model"]:
                obj["model"] = str(part["model"])
            if part["effort"]:
                obj["effort"] = str(part["effort"])
        return obj

    def _load_entries(self, conn: sqlite3.Connection, room_id: str) -> list[sqlite3.Row]:
        return list(
            conn.execute(
                "SELECT * FROM entries WHERE room_id = ? ORDER BY seq",
                (room_id,),
            ).fetchall()
        )

    def _derive_board_state(
        self,
        room: sqlite3.Row,
        participants: Mapping[str, sqlite3.Row],
        entries: Sequence[sqlite3.Row],
        *,
        viewer_id: str | None = None,
        reveal: bool = False,
        validate_tags: Mapping[str, list[str]] | None = None,
    ) -> tuple[list[dict[str, Any]], dict[str, dict[str, Any]]]:
        """Pure derivation separating historical blind provenance from latest stance per participant."""
        active_ids = {pid for pid, p in participants.items() if p["excluded_at"] is None}
        point_by_id: dict[str, sqlite3.Row] = {}
        replies_by_parent: dict[str, list[sqlite3.Row]] = {}
        merge_direct: dict[str, str] = {}
        peer_reply_ids: set[str] = set()
        correction_candidates: dict[str, dict[str, str]] = {}
        withdrawn_points: set[str] = set()

        for row in entries:
            if row["parent_id"] is None:
                point_by_id[str(row["id"])] = row
                continue
            pid = str(row["parent_id"])
            replies_by_parent.setdefault(pid, []).append(row)
            if str(row["stance"]) == "merge_into":
                if row["target_id"]:
                    merge_direct[pid] = str(row["target_id"])
                continue
            # Judge authorship when the reply was written, before any later merge.
            canonical = _resolve_merge_target(pid, merge_direct)
            if row["author_id"] != point_by_id[canonical]["author_id"]:
                peer_reply_ids.add(str(row["id"]))
                if (
                    row["stance"] in ("challenge", "question", "refine", "comment")
                    and row["author_id"] in active_ids
                    and row["author_id"] != point_by_id[pid]["author_id"]
                    and pid not in withdrawn_points
                    and canonical not in withdrawn_points
                ):
                    correction_candidates.setdefault(pid, {})[str(row["id"])] = str(row["author_id"])
            if row["stance"] == "withdraw" and row["author_id"] == point_by_id[pid]["author_id"]:
                withdrawn_points.add(pid)

        # Historical independent submissions are unaffected by later stances or withdrawal.
        merged_children: dict[str, list[sqlite3.Row]] = {}
        blind_authors: dict[str, set[str]] = {}
        for cid, p in point_by_id.items():
            canon = _resolve_merge_target(cid, merge_direct)
            if canon in point_by_id and canon != cid:
                merged_children.setdefault(canon, []).append(p)
            if p["origin_phase"] == "blind":
                blind_authors.setdefault(canon, set()).add(str(p["author_id"]))

        points_out: list[dict[str, Any]] = []
        point_index: dict[str, dict[str, Any]] = {}

        for pid, p in point_by_id.items():
            author_id = str(p["author_id"])
            merged_into = (
                _resolve_merge_target(pid, merge_direct) if pid in merge_direct else None
            )
            children = merged_children.get(pid, [])
            child_ids = [str(ch["id"]) for ch in children]

            # Replay own replies + merged child replies chronologically so challenges cannot be laundered
            # and a co-author who later challenges replaces their initial agreement.
            combined_replies: list[tuple[sqlite3.Row, str | None]] = [
                (r, None) for r in replies_by_parent.get(pid, [])
            ]
            for ch in children:
                ch_id = str(ch["id"])
                for r in replies_by_parent.get(ch_id, []):
                    if str(r["stance"]) != "merge_into":
                        combined_replies.append((r, ch_id))
            combined_replies.sort(key=lambda pair: int(pair[0]["seq"]))

            author_withdrawn = pid in withdrawn_points
            peer_reviewed = False
            ever_challenged_ids: set[str] = set()
            # Challenger -> point IDs whose challenge still stood when that point's author
            # answered it (or at settlement), so a later polite "agree" keeps the credit.
            landed_challenges: dict[str, set[str]] = {}
            standing_challenges: dict[str, str] = {}
            peer_replies: list[tuple[str, str]] = []
            latest_stance: dict[str, str] = {}
            # One seat can raise several distinct issues before clearing its stance.
            objections: dict[str, list[str]] = {}

            if merged_into is None:
                if author_id in active_ids and not author_withdrawn:
                    latest_stance[author_id] = "agree"
                for ch in children:
                    ch_author = str(ch["author_id"])
                    if ch_author in active_ids and ch_author != author_id:
                        latest_stance[ch_author] = "agree"
                        peer_reviewed = True

                settled = False
                for rep, from_id in combined_replies:
                    actor = str(rep["author_id"])
                    if actor not in active_ids:
                        continue
                    st = str(rep["stance"])
                    is_peer = str(rep["id"]) in peer_reply_ids
                    if is_peer:
                        peer_replies.append((actor, st))
                    if settled:
                        continue  # The author's withdrawal is terminal; later stances react to it.
                    if is_peer:
                        if st == "challenge":
                            ever_challenged_ids.add(actor)
                            standing_challenges[actor] = from_id or pid
                        elif st in ("agree", "question", "withdraw"):
                            standing_challenges.pop(actor, None)
                    else:
                        _land_standing_challenges(standing_challenges, landed_challenges, from_id)
                    # A peer may later become the canonical author through a merge.
                    # Keep their earlier objections until they clear them explicitly.
                    if is_peer and st in ("challenge", "question"):
                        objections.setdefault(actor, []).append(str(rep["id"]))
                    elif st in ("agree", "withdraw"):
                        objections.pop(actor, None)
                    if actor == author_id:
                        settled = st == "withdraw" and from_id is None
                        continue
                    peer_reviewed = True
                    if st in ("agree", "challenge", "question"):
                        latest_stance[actor] = st
                    elif st == "withdraw":
                        latest_stance.pop(actor, None)
                _land_standing_challenges(standing_challenges, landed_challenges)

            agree_ids = {a for a, s in latest_stance.items() if s == "agree"}
            challenge_ids = {a for a, s in latest_stance.items() if s == "challenge"}
            question_ids = sorted(a for a, s in latest_stance.items() if s == "question")
            pending_ids = (
                sorted(active_ids.difference(latest_stance))
                if merged_into is None and not author_withdrawn
                else []
            )

            status: PointStatus
            if merged_into is not None:
                status = "merged"
            elif author_withdrawn:
                status = "withdrawn"
            elif challenge_ids:
                status = "contested"
            elif any(a != author_id for a in agree_ids):
                status = "agreed"
            else:
                status = "open"

            # Merging a child into this point changes it too (merged_from / blind hits / stances).
            merge_seqs = [
                int(r["seq"])
                for ch in children
                for r in replies_by_parent.get(str(ch["id"]), [])
                if str(r["stance"]) == "merge_into"
            ]

            formatted_replies: list[dict[str, Any]] = []
            for rep, from_id in combined_replies:
                rep_item: dict[str, Any] = {
                    "id": str(rep["id"]),
                    "author": self._actor_obj(
                        room, participants, str(rep["author_id"]), viewer_id, reveal=reveal
                    ),
                    "author_label": self._actor_label(
                        room, participants, str(rep["author_id"]), reveal=reveal
                    ),
                    "stance": str(rep["stance"]),
                    "body": str(rep["body"]),
                    "refs": json.loads(rep["refs_json"] or "[]"),
                    "seq": int(rep["seq"]),
                    "created_at": float(rep["created_at"]),
                }
                if rep["target_id"]:
                    rep_item["merge_target_id"] = str(rep["target_id"])
                if from_id is not None:
                    rep_item["from_point_id"] = from_id
                formatted_replies.append(rep_item)

            tags = json.loads(p["tags_json"] or "[]")
            candidates = correction_candidates.get(pid, {})
            validate_for = pid if validate_tags and pid in validate_tags else None
            origins = len(blind_authors.get(merged_into or pid, ())) if p["origin_phase"] == "blind" else 0
            entry_obj: dict[str, Any] = {
                "id": pid,
                "title": str(p["title"]),
                "kind": str(p["kind"]),
                "body": str(p["body"]),
                "refs": json.loads(p["refs_json"] or "[]"),
                "tags": tags,
                **_outcomes(tags, candidates, blind_authors=origins, validate_for=validate_for),
                "origin_phase": str(p["origin_phase"]),
                "author": self._actor_obj(room, participants, author_id, viewer_id, reveal=reveal),
                "author_label": self._actor_label(room, participants, author_id, reveal=reveal),
                "status": status,
                "merged_into": merged_into,
                "merged_from": child_ids,
                "independent_blind_hits": len(blind_authors.get(pid, ())),
                "stances": {
                    "agree": [self._actor_label(room, participants, a, reveal=reveal) for a in sorted(agree_ids)],
                    "challenge": [self._actor_label(room, participants, a, reveal=reveal) for a in sorted(challenge_ids)],
                    "question": [self._actor_label(room, participants, a, reveal=reveal) for a in question_ids],
                    "pending": [self._actor_label(room, participants, a, reveal=reveal) for a in pending_ids],
                },
                "replies": formatted_replies,
                "seq": int(p["seq"]),
                "updated_seq": max(
                    [int(p["seq"]), *(int(r["seq"]) for r in formatted_replies), *merge_seqs]
                ),
                "created_at": float(p["created_at"]),
            }
            points_out.append(entry_obj)
            # Public stances use display labels. The index also carries the IDs for statistics.
            point_index[pid] = {
                **entry_obj,
                "author_id": author_id,
                "author_withdrawn": author_withdrawn,
                "agree_ids": agree_ids,
                "challenge_ids": challenge_ids,
                "objection_ids": [rid for ids in objections.values() for rid in ids],
                "ever_challenged_ids": ever_challenged_ids,
                "landed_challenges": landed_challenges,
                "peer_replies": peer_replies,
                "peer_reviewed": peer_reviewed,
                "correction_candidates": candidates,
            }

        return points_out, point_index

    def _unread_mentions_for(
        self,
        participant_id: str,
        last_read_seq: int,
        entries: Sequence[sqlite3.Row],
        point_index: Mapping[str, dict[str, Any]],
        room: sqlite3.Row,
        participants: Mapping[str, sqlite3.Row],
        *,
        reveal: bool = False,
    ) -> list[dict[str, Any]]:
        if str(room["phase"]) == "blind":
            return []
        my_points: set[str] = set()
        for entry in entries:
            if entry["parent_id"] is None and str(entry["author_id"]) == participant_id:
                point_id = str(entry["id"])
                my_points.add(point_id)
                my_points.update(point_index[point_id]["merged_from"])
        if not my_points:
            return []
        mentions: list[dict[str, Any]] = []
        for e in entries:
            if e["parent_id"] is None:
                continue
            parent_id = str(e["parent_id"])
            if (
                parent_id in my_points
                and str(e["author_id"]) != participant_id
                and int(e["seq"]) > last_read_seq
                and str(e["stance"]) in ("challenge", "question")
            ):
                mentions.append(
                    {
                        "entry_id": str(e["id"]),
                        "point_id": parent_id,
                        "stance": str(e["stance"]),
                        "author": self._actor_label(
                            room, participants, str(e["author_id"]), reveal=reveal
                        ),
                        "body": str(e["body"]),
                        "seq": int(e["seq"]),
                    }
                )
        return mentions

    def _participant_progress(
        self,
        room: sqlite3.Row,
        participants: Mapping[str, sqlite3.Row],
        entries: Sequence[sqlite3.Row],
        point_index: Mapping[str, dict[str, Any]],
        *,
        viewer_id: str | None = None,
        reveal: bool = False,
    ) -> list[dict[str, Any]]:
        phase = str(room["phase"])
        unlocked_seq = int(room["unlocked_seq"] or 0)
        posts_by_actor: dict[str, int] = {}
        replies_by_actor: dict[str, int] = {}
        open_authors: set[str] = set()
        for e in entries:
            aid = str(e["author_id"])
            if e["parent_id"] is None:
                posts_by_actor[aid] = posts_by_actor.get(aid, 0) + 1
            else:
                replies_by_actor[aid] = replies_by_actor.get(aid, 0) + 1
            if e["origin_phase"] == "open":
                open_authors.add(aid)

        out: list[dict[str, Any]] = []
        for pid, p in participants.items():
            excluded = p["excluded_at"] is not None
            blind_done = bool(p["blind_done"])
            done = bool(p["done"])
            unread = self._unread_mentions_for(
                pid, int(p["last_read_seq"] or 0), entries, point_index, room, participants,
                reveal=reveal,
            )

            if excluded:
                state = "excluded"
            elif phase == "closed":
                state = "closed"
            elif phase == "blind":
                if blind_done:
                    state = "blind_submitted"
                elif p["first_read_at"] is not None:
                    state = "researching"
                else:
                    state = "waiting"
            else:
                if unread:
                    state = "needs_reply"
                elif done:
                    state = "done"
                elif pid in open_authors or (
                    p["last_read_at"] is not None
                    and int(p["last_read_seq"] or 0) >= unlocked_seq
                ):
                    state = "discussing"
                else:
                    state = "waiting"

            actor = self._actor_obj(room, participants, pid, viewer_id, reveal=reveal)
            show_details = reveal or phase != "blind" or viewer_id == pid
            out.append(
                {
                    "seat": actor["seat"],
                    "participant_id": actor.get("participant_id"),
                    "model": actor.get("model", ""),
                    "effort": actor.get("effort", ""),
                    "is_self": actor["is_self"],
                    "state": state,
                    "last_action": str(p["last_action"]) if show_details else state,
                    "blind_done": blind_done,
                    "done": done,
                    "excluded": excluded,
                    "post_count": posts_by_actor.get(pid, 0) if show_details else 0,
                    "reply_count": replies_by_actor.get(pid, 0) if show_details else 0,
                    "unread_mentions_count": len(unread) if show_details else 0,
                    "blind_summary": str(p["blind_summary"] or "") if show_details else "",
                    "final_summary": str(p["final_summary"] or "") if show_details else "",
                    "first_read_at": p["first_read_at"],
                    "last_active_at": p["last_active_at"],
                }
            )
        return out

    def open_room(
        self,
        *,
        title: str,
        topic: str,
        participants: Sequence[ParticipantInput | Mapping[str, Any]],
        blind: bool = True,
        anonymous: bool = True,
        guidelines: str = "",
        require_review: bool = False,
    ) -> dict[str, Any]:
        clean_title = title.strip()
        clean_topic = topic.strip()
        clean_guidelines = guidelines.strip()
        if not clean_title:
            raise BoardError("INVALID_INPUT", "title must not be empty.")
        if not clean_topic:
            raise BoardError("INVALID_INPUT", "topic must not be empty.")

        parsed = [_parse_input(ParticipantInput, raw) for raw in participants]
        if len(parsed) < 2:
            raise BoardError("INSUFFICIENT_PARTICIPANTS", "At least 2 participants are required.")
        assigned = _assign_participants(parsed, anonymous=anonymous)

        room_id = f"rm_{secrets.token_hex(6)}"
        now = time.time()
        phase: RoomPhase = "blind" if blind else "open"

        with transaction(self.db_path, write=True) as conn:
            conn.execute(
                """
                INSERT INTO rooms (
                    id, title, topic, guidelines, blind, anonymous, phase,
                    seq, presence_seq, point_counter, reply_counter,
                    created_at, unlocked_at, unlocked_seq, require_review
                ) VALUES (?, ?, ?, ?, ?, ?, ?, 0, 0, 0, 0, ?, ?, 0, ?)
                """,
                (
                    room_id,
                    clean_title,
                    clean_topic,
                    clean_guidelines,
                    1 if blind else 0,
                    1 if anonymous else 0,
                    phase,
                    now,
                    None if blind else now,
                    require_review,
                ),
            )
            conn.executemany(
                """
                INSERT INTO participants (room_id, participant_id, seat, model, effort)
                VALUES (:room_id, :participant_id, :seat, :model, :effort)
                """,
                ({"room_id": room_id, **participant} for participant in assigned),
            )

        return {
            "room_id": room_id,
            "title": clean_title,
            "phase": phase,
            "blind": blind,
            "anonymous": anonymous,
            "require_review": require_review,
            "participants": assigned,
        }

    def list_rooms(self, *, limit: int = 20) -> list[dict[str, Any]]:
        clamped = max(1, min(limit, 100))
        with transaction(self.db_path, write=False) as conn:
            rows = conn.execute(
                "SELECT * FROM rooms ORDER BY created_at DESC LIMIT ?",
                (clamped,),
            ).fetchall()
            results: list[dict[str, Any]] = []
            for room in rows:
                rid = str(room["id"])
                counts = conn.execute(
                    """
                    SELECT
                        SUM(CASE WHEN excluded_at IS NULL THEN 1 ELSE 0 END) AS active_total,
                        SUM(CASE WHEN excluded_at IS NULL THEN blind_done ELSE 0 END) AS blind_done,
                        SUM(CASE WHEN excluded_at IS NULL THEN done ELSE 0 END) AS done_cnt
                    FROM participants WHERE room_id = ?
                    """,
                    (rid,),
                ).fetchone()
                ecnt = conn.execute(
                    """
                    SELECT
                        SUM(CASE WHEN parent_id IS NULL THEN 1 ELSE 0 END) AS points,
                        SUM(CASE WHEN parent_id IS NOT NULL THEN 1 ELSE 0 END) AS replies
                    FROM entries WHERE room_id = ?
                    """,
                    (rid,),
                ).fetchone()
                results.append(
                    {
                        "room_id": rid,
                        "title": str(room["title"]),
                        "phase": str(room["phase"]),
                        "blind": bool(room["blind"]),
                        "anonymous": bool(room["anonymous"]),
                        "seq": int(room["seq"]),
                        "participants_total": int(counts["active_total"] or 0),
                        "blind_done": int(counts["blind_done"] or 0),
                        "done": int(counts["done_cnt"] or 0),
                        "point_count": int(ecnt["points"] or 0),
                        "reply_count": int(ecnt["replies"] or 0),
                        "decision": str(room["decision"] or ""),
                        "created_at": float(room["created_at"]),
                    }
                )
            return results

    def get_room_marker(
        self, room_id: str, participant_id: str | None = None
    ) -> tuple[int, str, int] | None:
        """Read the content and presence marker, optionally checking the reader's seat."""
        with transaction(self.db_path, write=False) as conn:
            row = conn.execute(
                "SELECT seq, phase, presence_seq FROM rooms WHERE id = ?",
                (room_id,),
            ).fetchone()
            if row is None:
                return None
            if participant_id is not None:
                participants = self._get_participants(conn, room_id)
                self._require_participant(participants, participant_id, room_id)
            return int(row["seq"]), str(row["phase"]), int(row["presence_seq"] or 0)

    def poll_read(
        self, room_id: str, participant_id: str | None, since_seq: int
    ) -> tuple[int, str, bool]:
        """Check whether a long read should return, without advancing presence or read positions."""
        with transaction(self.db_path, write=False) as conn:
            room = self._get_room(conn, room_id)
            seq, phase = int(room["seq"]), str(room["phase"])
            seats: dict[str, sqlite3.Row] = {}
            me = None
            if participant_id is not None:
                seats = {
                    row["participant_id"]: row
                    for row in conn.execute(
                        "SELECT participant_id, last_read_seq, done, excluded_at FROM participants "
                        "WHERE room_id = ?",
                        (room_id,),
                    )
                }
                me = self._require_participant(seats, participant_id, room_id)
            if phase != "open":
                return seq, phase, phase == "closed"
            cursor = _read_cursor(room, since_seq, me)
            if seq <= cursor:
                return seq, phase, False
            if not cursor or me is None or not me["done"] or me["excluded_at"] is not None:
                return seq, phase, True

            # A passed seat needs peer content or the final pass. Preserve the full delta on wake.
            if all(p["done"] for p in seats.values() if p["excluded_at"] is None):
                return seq, phase, True
            peer = conn.execute(
                "SELECT 1 FROM entries WHERE room_id = ? AND seq > ? AND author_id != ? LIMIT 1",
                (room_id, cursor, participant_id),
            ).fetchone()
            return seq, phase, peer is not None

    def read_room(
        self,
        *,
        room_id: str,
        participant_id: str | None = None,
        since_seq: int = 0,
    ) -> dict[str, Any]:
        now = time.time()
        with transaction(self.db_path, write=participant_id is not None) as conn:
            room = self._get_room(conn, room_id)
            participants = self._get_participants(conn, room_id)
            phase = str(room["phase"])
            entries = self._load_entries(conn, room_id)

            me = None
            previous_read_seq = 0
            if participant_id is not None:
                me = self._require_participant(participants, participant_id, room_id)
                previous_read_seq = int(me["last_read_seq"] or 0)
                if phase != "closed" and me["excluded_at"] is None:
                    new_last_read_seq = (
                        max(previous_read_seq, int(room["seq"]))
                        if phase != "blind"
                        else previous_read_seq
                    )
                    last_action = str(me["last_action"] or "")
                    if phase == "blind" and not int(me["blind_done"]) and not last_action:
                        last_action = "reading_topic"
                    elif phase == "open" and not me["done"] and last_action in (
                        "", "reading_topic", "blind_submitted",
                    ):
                        last_action = "reading_board"
                    conn.execute(
                        """
                        UPDATE participants
                        SET first_read_at = COALESCE(first_read_at, ?),
                            last_read_at = ?,
                            last_read_seq = ?,
                            last_active_at = ?,
                            last_action = ?
                        WHERE room_id = ? AND participant_id = ?
                        """,
                        (now, now, new_last_read_seq, now, last_action, room_id, participant_id),
                    )
                    conn.execute(
                        "UPDATE rooms SET presence_seq = presence_seq + 1 WHERE id = ?",
                        (room_id,),
                    )
                    participants = self._get_participants(conn, room_id)
                    room = self._get_room(conn, room_id)

            active_parts = [p for p in participants.values() if p["excluded_at"] is None]
            progress = {
                "participants_total": len(active_parts),
                "blind_done": sum(int(p["blind_done"]) for p in active_parts),
                "done": sum(int(p["done"]) for p in active_parts),
            }
            points, point_index = (
                self._derive_board_state(room, participants, entries, viewer_id=participant_id)
                if phase != "blind"
                else ([], {})
            )
            part_status = self._participant_progress(
                room, participants, entries, point_index, viewer_id=participant_id
            )

            if phase == "blind":
                your_posts: list[dict[str, Any]] = []
                if participant_id is not None:
                    your_posts = [
                        {
                            "id": str(e["id"]),
                            "title": str(e["title"]),
                            "kind": str(e["kind"]),
                            "body": str(e["body"]),
                            "refs": json.loads(e["refs_json"] or "[]"),
                            "seq": int(e["seq"]),
                        }
                        for e in entries
                        if e["parent_id"] is None and str(e["author_id"]) == participant_id
                    ]
                out: dict[str, Any] = {
                    "room_id": room_id,
                    "title": str(room["title"]),
                    "topic": str(room["topic"]),
                    "guidelines": str(room["guidelines"] or ""),
                    "phase": "blind",
                    "locked": True,
                    "blind": bool(room["blind"]),
                    "anonymous": bool(room["anonymous"]),
                    "require_review": bool(room["require_review"]),
                    "seq": int(room["seq"]),
                    "progress": progress,
                    "participants": part_status,
                }
                if participant_id is not None:
                    out["your_seat"] = str(participants[participant_id]["seat"])
                    out["your_posts"] = your_posts
                return out

            # 'me' is the seat row from before this read updated presence.
            effective_since = _read_cursor(room, since_seq, me)

            base: dict[str, Any] = {
                "room_id": room_id,
                "title": str(room["title"]),
                "topic": str(room["topic"]),
                "guidelines": str(room["guidelines"] or ""),
                "phase": phase,
                "locked": False,
                "blind": bool(room["blind"]),
                "anonymous": bool(room["anonymous"]),
                "require_review": bool(room["require_review"]),
                "seq": int(room["seq"]),
                "since_seq": effective_since or since_seq,
                "cursor_reset": since_seq > 0 and effective_since == 0,
                "progress": progress,
                "participants": part_status,
            }
            if participant_id is not None:
                base["your_seat"] = str(participants[participant_id]["seat"])
                base["needs_your_reply"] = self._unread_mentions_for(
                    participant_id, previous_read_seq, entries, point_index, room, participants
                )
            if phase == "closed":
                base["decision"] = str(room["decision"] or "")
                base["summary"] = str(room["summary"] or "")

            if effective_since > 0:
                new_entries: list[dict[str, Any]] = []
                touched_point_ids: set[str] = set()
                for e in entries:
                    if int(e["seq"]) <= effective_since:
                        continue
                    item: dict[str, Any] = {
                        "id": str(e["id"]),
                        "parent_id": str(e["parent_id"]) if e["parent_id"] else None,
                        "author": self._actor_obj(
                            room, participants, str(e["author_id"]), participant_id
                        ),
                        "author_label": self._actor_label(room, participants, str(e["author_id"])),
                        "kind": str(e["kind"]),
                        "stance": str(e["stance"]),
                        "title": str(e["title"]),
                        "body": str(e["body"]),
                        "refs": json.loads(e["refs_json"] or "[]"),
                        "seq": int(e["seq"]),
                        "created_at": float(e["created_at"]),
                    }
                    if e["target_id"]:
                        item["merge_target_id"] = str(e["target_id"])
                    new_entries.append(item)
                    touched_point_ids.add(
                        str(e["parent_id"]) if e["parent_id"] else str(e["id"])
                    )
                # Expand touched points to their whole merge group, both as it stands now and as it
                # stood at the cursor (so a re-target also refreshes the previous canonical point).
                merge_before = {
                    str(e["parent_id"]): str(e["target_id"])
                    for e in entries
                    if e["parent_id"]
                    and e["target_id"]
                    and str(e["stance"]) == "merge_into"
                    and int(e["seq"]) <= effective_since
                }
                changed_ids: set[str] = set()
                for tid in touched_point_ids:
                    changed_ids.add(tid)
                    now_canon = (point_index.get(tid) or {}).get("merged_into") or tid
                    for canon in (now_canon, _resolve_merge_target(tid, merge_before)):
                        changed_ids.add(canon)
                        changed_ids.update((point_index.get(canon) or {}).get("merged_from", []))
                base["new_entries"] = new_entries
                base["changed_points"] = [
                    {
                        "id": p["id"],
                        "title": p["title"],
                        "status": p["status"],
                        "merged_into": p["merged_into"],
                        "merged_from": p["merged_from"],
                        "independent_blind_hits": p["independent_blind_hits"],
                        "stances": p["stances"],
                        "updated_seq": p["updated_seq"],
                    }
                    for pid in sorted(changed_ids)
                    if (p := point_index.get(pid)) is not None
                ]
            else:
                base["points"] = points
                base["coverage"] = Coverage(point_index).as_dict()
                if room["review_json"]:
                    base["review"] = json.loads(room["review_json"])

            return base

    def _write_with_receipt(
        self,
        tool: str,
        room_id: str,
        participant_id: str,
        client_msg_id: str | None,
        write: Callable[[sqlite3.Connection], dict[str, Any]],
    ) -> dict[str, Any]:
        with transaction(self.db_path, write=True) as conn:
            msg_id = (client_msg_id or "").strip()
            if not msg_id:
                return write(conn)

            key = (room_id, participant_id, tool, msg_id)
            row = conn.execute(
                """
                SELECT response_json FROM op_receipts
                WHERE room_id = ? AND participant_id = ? AND tool = ? AND client_msg_id = ?
                """,
                key,
            ).fetchone()
            if row is not None:
                return {**json.loads(row["response_json"]), "deduplicated": True}

            response = write(conn)
            conn.execute(
                """
                INSERT INTO op_receipts (room_id, participant_id, tool, client_msg_id, response_json, created_at)
                VALUES (?, ?, ?, ?, ?, ?)
                """,
                (*key, json.dumps(response, ensure_ascii=False), time.time()),
            )
            return response

    def _settle_done(
        self,
        conn: sqlite3.Connection,
        room_id: str,
        me: sqlite3.Row,
        *,
        done: bool,
        wrote: bool,
    ) -> bool:
        """`done` means "read everything, nothing more for now".

        A new entry clears every other active seat's `done`. A `done=True` request counts
        only once the caller has read the newest entry by another seat.
        """
        participant_id = str(me["participant_id"])
        if wrote:
            conn.execute(
                """
                UPDATE participants SET done = 0
                WHERE room_id = ? AND participant_id != ? AND excluded_at IS NULL
                """,
                (room_id, participant_id),
            )
        if not done:
            return False
        newest_peer_seq = conn.execute(
            "SELECT COALESCE(MAX(seq), 0) FROM entries WHERE room_id = ? AND author_id != ?",
            (room_id, participant_id),
        ).fetchone()[0]
        return int(me["last_read_seq"] or 0) >= int(newest_peer_seq)

    def post(
        self,
        *,
        room_id: str,
        participant_id: str,
        items: Sequence[PostItem | Mapping[str, Any]] | None = None,
        summary: str = "",
        done: bool = False,
        client_msg_id: str | None = None,
    ) -> dict[str, Any]:
        parsed_items = [_parse_input(PostItem, item) for item in items or ()]
        clean_summary = summary.strip()

        def write(conn: sqlite3.Connection) -> dict[str, Any]:
            now = time.time()
            room = self._get_room(conn, room_id)
            phase = str(room["phase"])
            if phase == "closed":
                raise BoardError("ROOM_CLOSED", f"Room '{room_id}' is already closed.")
            participants = self._get_participants(conn, room_id)
            me = self._require_active(participants, participant_id, room_id)

            if phase == "blind" and int(me["blind_done"]):
                raise BoardError(
                    "ALREADY_COMMITTED",
                    f"Participant '{participant_id}' already submitted blind round; wait for unlock.",
                )

            write_seq = int(room["seq"])
            point_counter = int(room["point_counter"])
            created_ids: list[str] = []

            for item in parsed_items:
                write_seq += 1
                point_counter += 1
                pid = f"P{point_counter}"
                created_ids.append(pid)
                conn.execute(
                    """
                    INSERT INTO entries (
                        id, room_id, parent_id, author_id, kind, stance, target_id,
                        title, body, refs_json, origin_phase, seq, created_at
                    ) VALUES (?, ?, NULL, ?, ?, '', NULL, ?, ?, ?, ?, ?, ?)
                    """,
                    (
                        pid,
                        room_id,
                        participant_id,
                        item.kind,
                        _auto_title(item.body, item.title),
                        item.body,
                        json.dumps(item.refs, ensure_ascii=False),
                        phase,
                        write_seq,
                        now,
                    ),
                )

            if not parsed_items:
                write_seq += 1

            unlocked = False
            new_phase = phase
            if phase == "blind":
                conn.execute(
                    """
                    UPDATE participants
                    SET blind_done = 1,
                        blind_submitted_at = ?,
                        blind_summary = ?,
                        first_read_at = COALESCE(first_read_at, ?),
                        last_active_at = ?,
                        last_action = 'blind_submitted'
                    WHERE room_id = ? AND participant_id = ?
                    """,
                    (now, clean_summary, now, now, room_id, participant_id),
                )
                active_parts = [p for p in participants.values() if p["excluded_at"] is None]
                blind_count = sum(int(p["blind_done"]) for p in active_parts) + 1
                if blind_count >= len(active_parts):
                    new_phase = "open"
                    unlocked = True
            else:
                settled = self._settle_done(conn, room_id, me, done=done, wrote=bool(created_ids))
                if settled:
                    action = "done"
                elif created_ids:
                    action = "posted"
                else:
                    action = "summary_updated" if clean_summary else str(me["last_action"] or "")
                conn.execute(
                    """
                    UPDATE participants
                    SET done = CASE WHEN ? THEN 1 ELSE done END,
                        final_summary = CASE WHEN ? != '' THEN ? ELSE final_summary END,
                        first_read_at = COALESCE(first_read_at, ?),
                        last_active_at = ?,
                        last_action = ?
                    WHERE room_id = ? AND participant_id = ?
                    """,
                    (
                        1 if settled else 0,
                        clean_summary,
                        clean_summary,
                        now,
                        now,
                        action,
                        room_id,
                        participant_id,
                    ),
                )

            # Unlock is a separate board change after the last blind submission.
            room_seq = write_seq + 1 if unlocked else write_seq
            conn.execute(
                """
                UPDATE rooms
                SET seq = ?, point_counter = ?, phase = ?, presence_seq = presence_seq + 1,
                    unlocked_at = CASE WHEN ? THEN ? ELSE unlocked_at END,
                    unlocked_seq = CASE WHEN ? THEN ? ELSE unlocked_seq END
                WHERE id = ?
                """,
                (
                    room_seq,
                    point_counter,
                    new_phase,
                    1 if unlocked else 0,
                    now,
                    1 if unlocked else 0,
                    room_seq,
                    room_id,
                ),
            )

            refreshed = self._get_participants(conn, room_id)
            active_refreshed = [p for p in refreshed.values() if p["excluded_at"] is None]

            return {
                "room_id": room_id,
                "your_seat": str(me["seat"]),
                "created_ids": created_ids,
                "phase": new_phase,
                "unlocked": unlocked or new_phase == "open",
                "done": bool(refreshed[participant_id]["done"]),
                "progress": {
                    "participants_total": len(active_refreshed),
                    "blind_done": sum(int(p["blind_done"]) for p in active_refreshed),
                    "done": sum(int(p["done"]) for p in active_refreshed),
                },
                "seq": write_seq,
            }

        return self._write_with_receipt("room_post", room_id, participant_id, client_msg_id, write)

    def reply(
        self,
        *,
        room_id: str,
        participant_id: str,
        replies: Sequence[ReplyItem | Mapping[str, Any]] | None = None,
        done: bool = False,
        summary: str = "",
        client_msg_id: str | None = None,
    ) -> dict[str, Any]:
        parsed = [_parse_input(ReplyItem, item) for item in replies or ()]
        clean_summary = summary.strip()
        if not parsed and not done and not clean_summary:
            raise BoardError("INVALID_INPUT", "Provide at least one reply, summary, or done=True.")

        def write(conn: sqlite3.Connection) -> dict[str, Any]:
            now = time.time()
            room = self._get_room(conn, room_id)
            phase = str(room["phase"])
            if phase != "open":
                raise BoardError(
                    "PHASE_MISMATCH",
                    f"Replies are only allowed while room is 'open' (current: '{phase}').",
                )
            participants = self._get_participants(conn, room_id)
            me = self._require_active(participants, participant_id, room_id)

            point_rows = conn.execute(
                "SELECT id, author_id FROM entries WHERE room_id = ? AND parent_id IS NULL",
                (room_id,),
            ).fetchall()
            point_authors = {str(r["id"]): str(r["author_id"]) for r in point_rows}

            merge_rows = conn.execute(
                """
                SELECT parent_id, target_id FROM entries
                WHERE room_id = ? AND stance = 'merge_into' AND target_id IS NOT NULL
                ORDER BY seq
                """,
                (room_id,),
            ).fetchall()
            merge_map = {str(r["parent_id"]): str(r["target_id"]) for r in merge_rows}

            seq = int(room["seq"])
            reply_counter = int(room["reply_counter"])
            created_ids: list[str] = []

            for item in parsed:
                if item.target_id not in point_authors:
                    raise BoardError(
                        "POINT_NOT_FOUND",
                        f"Point '{item.target_id}' does not exist in room '{room_id}'.",
                    )
                target_author = point_authors[item.target_id]
                merge_target: str | None = None
                if item.stance == "merge_into":
                    if target_author != participant_id:
                        raise BoardError(
                            "MERGE_AUTHOR_ONLY",
                            f"Only the author of '{item.target_id}' may merge it into another point.",
                        )
                    if not item.merge_target_id or item.merge_target_id == item.target_id:
                        raise BoardError(
                            "INVALID_MERGE_TARGET",
                            "merge_into requires a distinct merge_target_id.",
                        )
                    if item.merge_target_id not in point_authors:
                        raise BoardError(
                            "POINT_NOT_FOUND",
                            f"Merge target '{item.merge_target_id}' does not exist.",
                        )
                    resolved = _resolve_merge_target(item.merge_target_id, merge_map)
                    if resolved == item.target_id:
                        raise BoardError("INVALID_MERGE_TARGET", "Circular merge is not allowed.")
                    merge_target = resolved
                    merge_map[item.target_id] = resolved
                elif item.stance in ("challenge", "question"):
                    canonical_id = _resolve_merge_target(item.target_id, merge_map)
                    if point_authors[canonical_id] == participant_id:
                        raise BoardError(
                            "SELF_REVIEW",
                            f"You authored '{canonical_id}'. Use withdraw or refine on that point, "
                            "or post a new point.",
                        )

                seq += 1
                reply_counter += 1
                rid = f"R{reply_counter}"
                created_ids.append(rid)
                conn.execute(
                    """
                    INSERT INTO entries (
                        id, room_id, parent_id, author_id, kind, stance, target_id,
                        title, body, refs_json, origin_phase, seq, created_at
                    ) VALUES (?, ?, ?, ?, '', ?, ?, '', ?, ?, 'open', ?, ?)
                    """,
                    (
                        rid,
                        room_id,
                        item.target_id,
                        participant_id,
                        item.stance,
                        merge_target,
                        item.body,
                        json.dumps(item.refs, ensure_ascii=False),
                        seq,
                        now,
                    ),
                )

            if not parsed:
                seq += 1

            settled = self._settle_done(conn, room_id, me, done=done, wrote=bool(created_ids))
            if settled:
                action = "done"
            elif parsed:
                action = f"replied:{parsed[-1].target_id}"
            else:
                action = "summary_updated" if clean_summary else str(me["last_action"] or "")

            conn.execute(
                """
                UPDATE participants
                SET done = CASE WHEN ? THEN 1 ELSE done END,
                    final_summary = CASE WHEN ? != '' THEN ? ELSE final_summary END,
                    first_read_at = COALESCE(first_read_at, ?),
                    last_active_at = ?,
                    last_action = ?
                WHERE room_id = ? AND participant_id = ?
                """,
                (
                    1 if settled else 0,
                    clean_summary,
                    clean_summary,
                    now,
                    now,
                    action,
                    room_id,
                    participant_id,
                ),
            )
            conn.execute(
                """
                UPDATE rooms
                SET seq = ?, reply_counter = ?, presence_seq = presence_seq + 1
                WHERE id = ?
                """,
                (seq, reply_counter, room_id),
            )

            refreshed = self._get_participants(conn, room_id)
            active_refreshed = [p for p in refreshed.values() if p["excluded_at"] is None]
            done_cnt = sum(int(p["done"]) for p in active_refreshed)

            return {
                "room_id": room_id,
                "your_seat": str(me["seat"]),
                "created_ids": created_ids,
                "phase": phase,
                "done": bool(refreshed[participant_id]["done"]),
                "progress": {
                    "participants_total": len(active_refreshed),
                    "done": done_cnt,
                    "all_done": done_cnt >= len(active_refreshed),
                },
                "seq": seq,
            }

        return self._write_with_receipt("room_reply", room_id, participant_id, client_msg_id, write)

    def unlock_room(self, *, room_id: str) -> dict[str, Any]:
        """Unlock a blind room early into open discussion (skips uncommitted seats if >=1 submitted)."""
        now = time.time()
        with transaction(self.db_path, write=True) as conn:
            room = self._get_room(conn, room_id)
            if str(room["phase"]) != "blind":
                raise BoardError(
                    "PHASE_MISMATCH",
                    f"Room '{room_id}' is already in phase '{room['phase']}'.",
                )
            participants = self._get_participants(conn, room_id)
            committed = [p for p in participants.values() if int(p["blind_done"])]
            skipped: list[str] = []
            if committed:
                for p in participants.values():
                    if not int(p["blind_done"]):
                        skipped.append(str(p["participant_id"]))
                if skipped:
                    conn.execute(
                        """
                        UPDATE participants
                        SET excluded_at = ?, last_action = 'unlocked_skipped'
                        WHERE room_id = ? AND blind_done = 0 AND excluded_at IS NULL
                        """,
                        (now, room_id),
                    )
            seq = int(room["seq"]) + 1
            conn.execute(
                """
                UPDATE rooms
                SET phase = 'open', seq = ?, presence_seq = presence_seq + 1,
                    unlocked_at = ?, unlocked_seq = ?
                WHERE id = ?
                """,
                (seq, now, seq, room_id),
            )
        return {
            "room_id": room_id,
            "phase": "open",
            "committed_count": len(committed),
            "skipped_participants": skipped,
            "seq": seq,
        }

    def close_room(
        self,
        *,
        room_id: str,
        decision: str = "",
        summary: str = "",
        point_tags: Mapping[str, Sequence[str]] | None = None,
        review: Review | Mapping[str, Any] | None = None,
    ) -> dict[str, Any]:
        """Close the room, reveal participant identities, optionally attach settlement point tags, and return a digest."""
        now = time.time()
        clean_decision = decision.strip()
        clean_summary = summary.strip()
        checked = _parse_input(Review, review) if review is not None else None
        clean_point_tags: dict[str, list[str]] | None = None
        if point_tags is not None:
            clean_point_tags = {}
            for raw_pid, raw_tags in point_tags.items():
                pid_clean = str(raw_pid).strip()
                if not pid_clean:
                    continue
                deduped: list[str] = []
                seen_t: set[str] = set()
                for t in raw_tags:
                    ct = str(t).strip()
                    if ct and ct.lower() not in seen_t:
                        seen_t.add(ct.lower())
                        deduped.append(ct)
                clean_point_tags[pid_clean] = deduped

        with transaction(self.db_path, write=True) as conn:
            room = self._get_room(conn, room_id)
            if room["phase"] == "closed":
                if checked is not None:
                    if not room["review_json"] or checked.model_dump() != json.loads(room["review_json"]):
                        raise BoardError("ROOM_CLOSED", "A closed room's review cannot be replaced.")
                    # A lost close receipt can be retried without advancing the sequence.
                    if clean_decision == room["decision"]:
                        clean_decision = ""
                    if clean_summary == room["summary"]:
                        clean_summary = ""
            elif checked is not None:
                if room["phase"] != "open":
                    raise BoardError("PHASE_MISMATCH", "Review requires the public board.")
                if checked.seq != room["seq"]:
                    raise BoardError("STALE_REVIEW", "The board changed. Read the latest full snapshot.")
            elif room["require_review"]:
                raise BoardError("REVIEW_REQUIRED", "Read the public board and provide review evidence.")

            if clean_point_tags:
                existing_points = {
                    str(r["id"])
                    for r in conn.execute(
                        "SELECT id FROM entries WHERE room_id = ? AND parent_id IS NULL",
                        (room_id,),
                    ).fetchall()
                }
                for pid_clean in clean_point_tags:
                    if pid_clean not in existing_points:
                        raise BoardError(
                            "POINT_NOT_FOUND",
                            f"Point '{pid_clean}' does not exist in room '{room_id}'.",
                        )
                for pid_clean, tags_list in clean_point_tags.items():
                    conn.execute(
                        "UPDATE entries SET tags_json = ? WHERE room_id = ? AND id = ? AND parent_id IS NULL",
                        (json.dumps(tags_list, ensure_ascii=False), room_id, pid_clean),
                    )

            if str(room["phase"]) != "closed":
                seq = int(room["seq"]) + 1
                conn.execute(
                    """
                    UPDATE rooms
                    SET phase = 'closed',
                        decision = ?,
                        summary = ?,
                        review_json = ?,
                        closed_at = ?,
                        seq = ?,
                        presence_seq = presence_seq + 1
                    WHERE id = ?
                    """,
                    (
                        clean_decision, clean_summary, checked.model_dump_json() if checked else None,
                        now, seq, room_id,
                    ),
                )
                room = self._get_room(conn, room_id)
            elif clean_decision or clean_summary or clean_point_tags:
                seq = int(room["seq"]) + 1
                conn.execute(
                    """
                    UPDATE rooms
                    SET decision = CASE WHEN ? != '' THEN ? ELSE decision END,
                        summary = CASE WHEN ? != '' THEN ? ELSE summary END,
                        seq = ?,
                        presence_seq = presence_seq + 1
                    WHERE id = ?
                    """,
                    (clean_decision, clean_decision, clean_summary, clean_summary, seq, room_id),
                )
                room = self._get_room(conn, room_id)

            participants = self._get_participants(conn, room_id)
            entries = self._load_entries(conn, room_id)
            points, point_index = self._derive_board_state(
                room, participants, entries, reveal=True, validate_tags=clean_point_tags
            )
            coverage = Coverage(point_index)
            # Validate in this same write transaction, including any optional tags.
            # A failed check rolls back the close without revealing seat identities.
            if checked is not None:
                try:
                    gaps = coverage.validate(checked)
                except ValueError as exc:
                    raise BoardError("INVALID_REVIEW", str(exc)) from exc
                if gaps:
                    raise BoardError("REVIEW_INCOMPLETE", "Missing evidence: " + ", ".join(gaps))
            part_progress = self._participant_progress(
                room, participants, entries, point_index, reveal=True
            )

        def _brief(p: dict[str, Any]) -> dict[str, Any]:
            return {
                "id": p["id"],
                "title": p["title"],
                "kind": p["kind"],
                "author": p["author_label"],
                "status": p["status"],
                "tags": p["tags"],
                "independent_blind_hits": p["independent_blind_hits"],
                "stances": p["stances"],
                "merged_into": p["merged_into"],
                "merged_from": p["merged_from"],
                "reply_count": len(p["replies"]),
            }

        agreed = [_brief(p) for p in points if p["status"] == "agreed"]
        contested = [_brief(p) for p in points if p["status"] == "contested"]
        open_pts = [_brief(p) for p in points if p["status"] == "open"]
        inactive = [_brief(p) for p in points if p["status"] in ("withdrawn", "merged")]

        md_lines = [
            f"# {room['title']}",
            "",
            f"- Room: `{room_id}` | Mode: `{'blind' if room['blind'] else 'open'}` | Anonymous: `{bool(room['anonymous'])}`",
        ]
        if room["decision"]:
            md_lines.append(f"- Decision: {room['decision']}")
        if room["summary"]:
            md_lines.extend(["", "## Summary", "", str(room["summary"])])

        recorded = json.loads(room["review_json"]) if room["review_json"] else None
        if recorded:
            md_lines.extend(["", "## Review", ""])
            for source, evidence in recorded["evidence"].items():
                md_lines.append(f"- `{source}` → `{evidence}`")
            for objection, reason in recorded["unresolved"].items():
                md_lines.append(f"- `{objection}` unresolved — {reason}")
        elif coverage.missing or coverage.objections:
            md_lines.extend(["", "## Discussion coverage", ""])
            if coverage.missing:
                md_lines.append("- No peer review candidate: " + ", ".join(coverage.missing))
            if coverage.objections:
                md_lines.append("- Standing challenges and questions: " + ", ".join(coverage.objections))

        md_lines.extend(["", "## Participants", ""])
        for p in part_progress:
            model_txt = f" ({p['model']}{' · ' + p['effort'] if p['effort'] else ''})" if p["model"] else ""
            note = p["final_summary"] or p["blind_summary"]
            note_suffix = f" — {note}" if note else ""
            md_lines.append(
                f"- **{p['seat']}** `{p['participant_id']}`{model_txt}: "
                f"{p['post_count']} posts / {p['reply_count']} replies{note_suffix}"
            )

        def _append_section(heading: str, subset: list[dict[str, Any]]) -> None:
            if not subset:
                return
            md_lines.extend(["", f"## {heading}", ""])
            for item in subset:
                st = item["stances"]
                hits = f" · blind×{item['independent_blind_hits']}" if item["independent_blind_hits"] >= 2 else ""
                tags_suffix = f" · tags={','.join(item['tags'])}" if item.get("tags") else ""
                counts = (
                    f"agree {len(st['agree'])} / challenge {len(st['challenge'])}"
                    f" / question {len(st['question'])} / pending {len(st['pending'])}"
                )
                md_lines.append(
                    f"- **`{item['id']}`** {item['title']} ({item['author']} · {counts}{hits}{tags_suffix})"
                )

        _append_section("Contested", contested)
        _append_section("Agreed", agreed)
        _append_section("Open", open_pts)
        _append_section("Withdrawn / Merged", inactive)

        return {
            "room_id": room_id,
            "title": str(room["title"]),
            "phase": "closed",
            "decision": str(room["decision"] or ""),
            "summary": str(room["summary"] or ""),
            "require_review": bool(room["require_review"]),
            "coverage": coverage.as_dict(),
            **({"review": recorded} if recorded else {}),
            "participants": part_progress,
            "agreed": agreed,
            "contested": contested,
            "open": open_pts,
            "withdrawn_or_merged": inactive,
            "markdown": "\n".join(md_lines) + "\n",
            "seq": int(room["seq"]),
        }

    def get_viewer_snapshot(self, *, room_id: str) -> dict[str, Any]:
        """Read-only live snapshot for the human Blackboard Web UI."""
        with transaction(self.db_path, write=False) as conn:
            room = self._get_room(conn, room_id)
            participants = self._get_participants(conn, room_id)
            entries = self._load_entries(conn, room_id)
            points, point_index = self._derive_board_state(room, participants, entries, reveal=True)
            part_progress = self._participant_progress(
                room, participants, entries, point_index, reveal=True
            )

            recent: list[dict[str, Any]] = []
            for e in reversed(entries[-16:]):
                is_reply = e["parent_id"] is not None
                stance = str(e["stance"] or "")
                recent.append(
                    {
                        "id": str(e["id"]),
                        "parent_id": str(e["parent_id"]) if is_reply else None,
                        "actor": self._actor_label(room, participants, str(e["author_id"]), reveal=True),
                        "seat": str(participants[str(e["author_id"])]["seat"]),
                        "stance": stance,
                        "title": str(e["title"]) if not is_reply else "",
                        "preview": _auto_title(str(e["body"])),
                        "seq": int(e["seq"]),
                        "created_at": float(e["created_at"]),
                    }
                )

        # Sort points for human readability: contested -> open -> agreed -> withdrawn/merged
        order = {"contested": 0, "open": 1, "agreed": 2, "withdrawn": 3, "merged": 4}
        points.sort(key=lambda p: (order.get(p["status"], 9), p["seq"]))

        return {
            "room_id": room_id,
            "title": str(room["title"]),
            "topic": str(room["topic"]),
            "guidelines": str(room["guidelines"] or ""),
            "phase": str(room["phase"]),
            "blind": bool(room["blind"]),
            "anonymous": bool(room["anonymous"]),
            "decision": str(room["decision"] or ""),
            "summary": str(room["summary"] or ""),
            "seq": int(room["seq"]),
            "presence_seq": int(room["presence_seq"] or 0),
            "created_at": float(room["created_at"]),
            "unlocked_at": room["unlocked_at"],
            "closed_at": room["closed_at"],
            "participants": part_progress,
            "points": points,
            "require_review": bool(room["require_review"]),
            **({"coverage": Coverage(point_index).as_dict()} if room["phase"] != "blind" else {}),
            **({"review": json.loads(room["review_json"])} if room["review_json"] else {}),
            "recent_activity": recent,
        }

    def get_model_stats(
        self,
        *,
        limit_rooms: int = 200,
        min_sample_threshold: int = 5,
    ) -> dict[str, Any]:
        def closed_rooms(conn: sqlite3.Connection) -> Iterator[stats.StatsRoom]:
            rooms = conn.execute(
                "SELECT * FROM rooms WHERE phase = 'closed' ORDER BY created_at DESC LIMIT ?",
                (max(1, min(limit_rooms, 1000)),),
            )
            for room in rooms:
                rid = str(room["id"])
                participants = self._get_participants(conn, rid)
                entries = self._load_entries(conn, rid)
                _, index = self._derive_board_state(room, participants, entries, reveal=True)
                yield room, participants, entries, index

        with transaction(self.db_path, write=False) as conn:
            return stats.get_model_stats(closed_rooms(conn), min_sample_threshold)
