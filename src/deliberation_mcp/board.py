"""Minimal multi-LLM discussion board engine with optional blind commit, anonymity, and live presence."""

from __future__ import annotations

import json
import math
import random
import secrets
import sqlite3
import time
from collections.abc import Mapping, Sequence
from pathlib import Path
from typing import Any, Literal

from pydantic import BaseModel, Field, field_validator

from deliberation_mcp.db import default_db_path, init_schema, transaction

RoomPhase = Literal["blind", "open", "closed"]
ReplyStance = Literal["comment", "agree", "challenge", "refine", "question", "withdraw", "merge_into"]
PointStatus = Literal["open", "agreed", "contested", "withdrawn", "merged"]

_STANCE_LABELS: dict[str, str] = {
    "agree": "赞同",
    "challenge": "质疑",
    "refine": "补充",
    "question": "提问",
    "withdraw": "撤回",
    "merge_into": "合并",
    "comment": "回复",
}

_EFFORT_ORDER: dict[str, int] = {
    "low": 10,
    "medium": 20,
    "high": 30,
    "xhigh": 40,
    "max": 50,
    "default": 60,
}

_OVERREACTION_TAGS: frozenset[str] = frozenset(
    {
        "over_engineering",
        "over-engineering",
        "overengineering",
        "over_defensive",
        "over-defensive",
        "overdefensive",
        "overreaction",
        "over_reaction",
        "over-reaction",
        "过度设计",
        "过度防御",
        "过度反应",
    }
)

_FACTUAL_ERROR_TAGS: frozenset[str] = frozenset(
    {
        "factual_error",
        "factual-error",
        "retracted",
        "refuted",
        "事实错误",
        "证伪",
        "撤回",
    }
)

_BLIND_OVERLAP_TAGS: frozenset[str] = frozenset(
    {
        "blind_overlap",
        "blind-overlap",
        "duplicate",
        "盲审命中",
        "盲审重叠",
        "独立盲审",
    }
)


def _wilson_ci_95(successes: int, total: int) -> list[float] | None:
    if total <= 0:
        return None
    z = 1.96
    p = max(0.0, min(1.0, successes / total))
    z2 = z * z
    denom = 1.0 + z2 / total
    center = (p + z2 / (2.0 * total)) / denom
    half = (z * math.sqrt((p * (1.0 - p) + z2 / (4.0 * total)) / total)) / denom
    return [round(max(0.0, center - half) * 100.0, 1), round(min(1.0, center + half) * 100.0, 1)]


class BoardError(ValueError):
    """Structured domain error surfaced cleanly to MCP callers."""

    def __init__(self, code: str, message: str) -> None:
        super().__init__(f"{code}: {message}")
        self.code = code
        self.message = message


class ParticipantInput(BaseModel):
    """Participant metadata registered when opening a room."""

    id: str = Field(description="Unique participant ID.")
    model: str = Field(default="", description="Optional model name (revealed on close).")
    effort: str = Field(default="", description="Optional reasoning effort label.")

    @field_validator("id")
    @classmethod
    def _non_empty_id(cls, value: str) -> str:
        cleaned = value.strip()
        if not cleaned:
            raise ValueError("participant.id must not be empty")
        return cleaned

    @field_validator("model", "effort")
    @classmethod
    def _trim(cls, value: str) -> str:
        return value.strip()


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
    ) -> tuple[list[dict[str, Any]], dict[str, dict[str, Any]]]:
        """Pure derivation separating historical blind provenance from latest stance per participant."""
        active_ids = {pid for pid, p in participants.items() if p["excluded_at"] is None}
        points_raw: list[sqlite3.Row] = []
        replies_by_parent: dict[str, list[sqlite3.Row]] = {}
        merge_direct: dict[str, str] = {}

        for row in entries:
            if row["parent_id"] is None:
                points_raw.append(row)
            else:
                pid = str(row["parent_id"])
                replies_by_parent.setdefault(pid, []).append(row)
                if str(row["stance"]) == "merge_into" and row["target_id"]:
                    merge_direct[pid] = str(row["target_id"])

        point_by_id = {str(p["id"]): p for p in points_raw}
        merged_children: dict[str, list[sqlite3.Row]] = {}
        for p in points_raw:
            cid = str(p["id"])
            if cid in merge_direct:
                canon = _resolve_merge_target(cid, merge_direct)
                if canon in point_by_id and canon != cid:
                    merged_children.setdefault(canon, []).append(p)

        points_out: list[dict[str, Any]] = []
        point_index: dict[str, dict[str, Any]] = {}

        for p in points_raw:
            pid = str(p["id"])
            author_id = str(p["author_id"])
            merged_into = (
                _resolve_merge_target(pid, merge_direct) if pid in merge_direct else None
            )
            children = merged_children.get(pid, [])
            child_ids = [str(ch["id"]) for ch in children]

            # Separate historical origin (independent blind hits) from current live stances.
            blind_authors: set[str] = set()
            if merged_into is None and str(p["origin_phase"]) == "blind":
                blind_authors.add(author_id)
            for ch in children:
                if str(ch["origin_phase"]) == "blind":
                    blind_authors.add(str(ch["author_id"]))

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

            author_withdrawn = False
            latest_stance: dict[str, str] = {}
            if merged_into is None:
                if author_id in active_ids:
                    latest_stance[author_id] = "agree"
                for ch in children:
                    ch_author = str(ch["author_id"])
                    if ch_author in active_ids and ch_author != author_id:
                        latest_stance[ch_author] = "agree"

                for rep, _from_id in combined_replies:
                    actor = str(rep["author_id"])
                    if actor not in active_ids:
                        continue
                    st = str(rep["stance"])
                    if actor == author_id:
                        if st == "withdraw":
                            author_withdrawn = True
                            latest_stance.pop(actor, None)
                    else:
                        if st in ("agree", "challenge", "question"):
                            latest_stance[actor] = st
                        elif st == "withdraw":
                            latest_stance.pop(actor, None)

            agree_ids = sorted(a for a, s in latest_stance.items() if s == "agree")
            challenge_ids = sorted(a for a, s in latest_stance.items() if s == "challenge")
            question_ids = sorted(a for a, s in latest_stance.items() if s == "question")
            decided_ids = set(agree_ids) | set(challenge_ids) | set(question_ids)
            pending_ids = (
                sorted(active_ids - decided_ids)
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

            entry_obj: dict[str, Any] = {
                "id": pid,
                "title": str(p["title"]),
                "kind": str(p["kind"]),
                "body": str(p["body"]),
                "refs": json.loads(p["refs_json"] or "[]"),
                "tags": json.loads(p["tags_json"] or "[]"),
                "origin_phase": str(p["origin_phase"]),
                "author": self._actor_obj(room, participants, author_id, viewer_id, reveal=reveal),
                "author_label": self._actor_label(room, participants, author_id, reveal=reveal),
                "status": status,
                "merged_into": merged_into,
                "merged_from": child_ids,
                "independent_blind_hits": len(blind_authors),
                "stances": {
                    "agree": [self._actor_label(room, participants, a, reveal=reveal) for a in agree_ids],
                    "challenge": [self._actor_label(room, participants, a, reveal=reveal) for a in challenge_ids],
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
            point_index[pid] = entry_obj

        return points_out, point_index

    def _unread_mentions_for(
        self,
        participant_id: str,
        last_read_seq: int,
        entries: Sequence[sqlite3.Row],
        room: sqlite3.Row,
        participants: Mapping[str, sqlite3.Row],
        *,
        reveal: bool = False,
    ) -> list[dict[str, Any]]:
        if str(room["phase"]) == "blind":
            return []
        my_points = {
            str(e["id"])
            for e in entries
            if e["parent_id"] is None and str(e["author_id"]) == participant_id
        }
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
        *,
        viewer_id: str | None = None,
        reveal: bool = False,
    ) -> list[dict[str, Any]]:
        phase = str(room["phase"])
        unlocked_seq = int(room["unlocked_seq"] or 0)
        posts_by_actor: dict[str, int] = {}
        replies_by_actor: dict[str, int] = {}
        open_replies_by_actor: dict[str, int] = {}
        for e in entries:
            aid = str(e["author_id"])
            if e["parent_id"] is None:
                posts_by_actor[aid] = posts_by_actor.get(aid, 0) + 1
            else:
                replies_by_actor[aid] = replies_by_actor.get(aid, 0) + 1
                if str(e["origin_phase"]) == "open":
                    open_replies_by_actor[aid] = open_replies_by_actor.get(aid, 0) + 1

        out: list[dict[str, Any]] = []
        for pid, p in participants.items():
            excluded = p["excluded_at"] is not None
            blind_done = bool(p["blind_done"])
            done = bool(p["done"])
            unread = self._unread_mentions_for(
                pid, int(p["last_read_seq"] or 0), entries, room, participants, reveal=reveal
            )

            if excluded:
                state, label = "excluded", "已跳过"
            elif phase == "closed":
                state, label = "closed", "已结案"
            elif phase == "blind":
                if blind_done:
                    state, label = "blind_submitted", "已交盲审"
                elif p["first_read_at"] is not None:
                    state, label = "researching", "正在调研"
                else:
                    state, label = "waiting", "等待进入"
            else:
                if done and unread:
                    state, label = "needs_reply", f"有 {len(unread)} 条新质疑待看"
                elif done:
                    state, label = "done", "已表态完成"
                elif open_replies_by_actor.get(pid, 0) > 0 or (
                    p["last_read_at"] is not None
                    and int(p["last_read_seq"] or 0) >= unlocked_seq
                ):
                    state, label = "discussing", "讨论交锋中"
                else:
                    state, label = "waiting", "等待审阅"

            actor = self._actor_obj(room, participants, pid, viewer_id, reveal=reveal)
            show_details = reveal or phase != "blind" or viewer_id == pid
            raw_action = str(p["last_action"] or "")
            visible_action = (
                raw_action
                if show_details
                else ("已交盲审" if blind_done else ("正在调研" if p["first_read_at"] is not None else "等待进入"))
            )
            out.append(
                {
                    "seat": actor["seat"],
                    "participant_id": actor.get("participant_id"),
                    "model": actor.get("model", ""),
                    "effort": actor.get("effort", ""),
                    "is_self": actor["is_self"],
                    "state": state,
                    "state_label": label,
                    "last_action": visible_action,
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
        participants: Sequence[str | ParticipantInput | Mapping[str, Any]],
        blind: bool = True,
        anonymous: bool = True,
        guidelines: str = "",
    ) -> dict[str, Any]:
        clean_title = title.strip()
        clean_topic = topic.strip()
        clean_guidelines = guidelines.strip()
        if not clean_title:
            raise BoardError("INVALID_INPUT", "title must not be empty.")
        if not clean_topic:
            raise BoardError("INVALID_INPUT", "topic must not be empty.")

        parsed: list[ParticipantInput] = []
        seen: set[str] = set()
        for raw in participants:
            spec = (
                ParticipantInput(id=raw)
                if isinstance(raw, str)
                else (
                    raw
                    if isinstance(raw, ParticipantInput)
                    else ParticipantInput.model_validate(raw)
                )
            )
            if spec.id in seen:
                raise BoardError("DUPLICATE_PARTICIPANT", f"Duplicate participant '{spec.id}'.")
            seen.add(spec.id)
            parsed.append(spec)
        if len(parsed) < 2:
            raise BoardError("INSUFFICIENT_PARTICIPANTS", "At least 2 participants are required.")

        room_id = f"rm_{secrets.token_hex(6)}"
        now = time.time()
        phase: RoomPhase = "blind" if blind else "open"

        ordered = list(parsed)
        if anonymous:
            random.SystemRandom().shuffle(ordered)
        assigned = [(spec, _seat_label(idx)) for idx, spec in enumerate(ordered)]

        with transaction(self.db_path, write=True) as conn:
            conn.execute(
                """
                INSERT INTO rooms (
                    id, title, topic, guidelines, blind, anonymous, phase,
                    seq, presence_seq, point_counter, reply_counter,
                    created_at, unlocked_at, unlocked_seq
                ) VALUES (?, ?, ?, ?, ?, ?, ?, 0, 0, 0, 0, ?, ?, 0)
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
                ),
            )
            for spec, seat in assigned:
                conn.execute(
                    """
                    INSERT INTO participants (room_id, participant_id, seat, model, effort)
                    VALUES (?, ?, ?, ?, ?)
                    """,
                    (room_id, spec.id, seat, spec.model, spec.effort),
                )

        return {
            "room_id": room_id,
            "title": clean_title,
            "phase": phase,
            "blind": blind,
            "anonymous": anonymous,
            "participants": [
                {
                    "participant_id": spec.id,
                    "seat": seat,
                    "model": spec.model,
                    "effort": spec.effort,
                }
                for spec, seat in sorted(assigned, key=lambda x: x[1])
            ],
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

    def get_room_marker(self, room_id: str) -> tuple[int, str, int] | None:
        """Lightweight marker polled by SSE viewer (covers both content seq and live presence)."""
        with transaction(self.db_path, write=False) as conn:
            row = conn.execute(
                "SELECT seq, phase, presence_seq FROM rooms WHERE id = ?",
                (room_id,),
            ).fetchone()
            if row is None:
                return None
            return int(row["seq"]), str(row["phase"]), int(row["presence_seq"] or 0)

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

            me: sqlite3.Row | None = None
            unread_before_read: list[dict[str, Any]] = []
            if participant_id is not None:
                me = self._require_participant(participants, participant_id, room_id)
                unread_before_read = self._unread_mentions_for(
                    participant_id,
                    int(me["last_read_seq"] or 0),
                    entries,
                    room,
                    participants,
                )
                if phase != "closed" and me["excluded_at"] is None:
                    new_last_read_seq = (
                        max(int(me["last_read_seq"] or 0), int(room["seq"]))
                        if phase != "blind"
                        else int(me["last_read_seq"] or 0)
                    )
                    last_action = str(me["last_action"] or "")
                    if phase == "blind" and not int(me["blind_done"]) and not last_action:
                        last_action = "已读题，正在调研"
                    elif phase == "open" and not int(me["done"]) and (
                        not last_action
                        or last_action.startswith("已读题")
                        or last_action.startswith("已交盲审")
                    ):
                        last_action = "正在阅读讨论板"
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
            part_status = self._participant_progress(
                room, participants, entries, viewer_id=participant_id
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
                    "seq": int(room["seq"]),
                    "progress": progress,
                    "participants": part_status,
                }
                if participant_id is not None:
                    out["your_seat"] = str(participants[participant_id]["seat"])
                    out["your_posts"] = your_posts
                return out

            unlocked_seq = int(room["unlocked_seq"] or 0)
            cursor_reset = bool(0 < since_seq < unlocked_seq)
            effective_since = 0 if cursor_reset else max(0, since_seq)
            points, point_index = self._derive_board_state(
                room, participants, entries, viewer_id=participant_id
            )

            base: dict[str, Any] = {
                "room_id": room_id,
                "title": str(room["title"]),
                "topic": str(room["topic"]),
                "guidelines": str(room["guidelines"] or ""),
                "phase": phase,
                "locked": False,
                "blind": bool(room["blind"]),
                "anonymous": bool(room["anonymous"]),
                "seq": int(room["seq"]),
                "since_seq": since_seq,
                "cursor_reset": cursor_reset,
                "progress": progress,
                "participants": part_status,
            }
            if participant_id is not None:
                base["your_seat"] = str(participants[participant_id]["seat"])
                base["needs_your_reply"] = unread_before_read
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

            return base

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
        parsed_items = [
            it if isinstance(it, PostItem) else PostItem.model_validate(it)
            for it in (items or [])
        ]
        clean_summary = summary.strip()
        clean_msg_id = client_msg_id.strip() if client_msg_id and client_msg_id.strip() else None
        now = time.time()

        with transaction(self.db_path, write=True) as conn:
            room = self._get_room(conn, room_id)
            phase = str(room["phase"])
            if phase == "closed":
                raise BoardError("ROOM_CLOSED", f"Room '{room_id}' is already closed.")
            participants = self._get_participants(conn, room_id)
            me = self._require_active(participants, participant_id, room_id)

            if clean_msg_id is not None:
                existing = conn.execute(
                    """
                    SELECT id, seq FROM entries
                    WHERE room_id = ? AND author_id = ?
                      AND (client_msg_id = ? OR client_msg_id LIKE ?)
                    ORDER BY seq
                    """,
                    (room_id, participant_id, clean_msg_id, f"{clean_msg_id}#%"),
                ).fetchall()
                if existing:
                    return {
                        "room_id": room_id,
                        "your_seat": str(me["seat"]),
                        "created_ids": [str(r["id"]) for r in existing],
                        "phase": str(room["phase"]),
                        "unlocked": str(room["phase"]) == "open",
                        "deduplicated": True,
                        "seq": int(room["seq"]),
                    }

            if phase == "blind" and int(me["blind_done"]):
                raise BoardError(
                    "ALREADY_COMMITTED",
                    f"Participant '{participant_id}' already submitted blind round; wait for unlock.",
                )

            seq = int(room["seq"])
            point_counter = int(room["point_counter"])
            created_ids: list[str] = []

            for idx, item in enumerate(parsed_items):
                seq += 1
                point_counter += 1
                pid = f"P{point_counter}"
                created_ids.append(pid)
                entry_msg_id = (
                    f"{clean_msg_id}#{idx}"
                    if clean_msg_id is not None and len(parsed_items) > 1
                    else clean_msg_id
                )
                conn.execute(
                    """
                    INSERT INTO entries (
                        id, room_id, parent_id, author_id, kind, stance, target_id,
                        title, body, refs_json, origin_phase, client_msg_id, seq, created_at
                    ) VALUES (?, ?, NULL, ?, ?, '', NULL, ?, ?, ?, ?, ?, ?, ?)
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
                        entry_msg_id,
                        seq,
                        now,
                    ),
                )

            if not parsed_items:
                seq += 1

            unlocked = False
            new_phase = phase
            if phase == "blind":
                action_text = (
                    f"已交盲审（{len(created_ids)} 条）"
                    if created_ids
                    else "已交盲审（暂无补充）"
                )
                conn.execute(
                    """
                    UPDATE participants
                    SET blind_done = 1,
                        blind_summary = ?,
                        first_read_at = COALESCE(first_read_at, ?),
                        last_active_at = ?,
                        last_action = ?
                    WHERE room_id = ? AND participant_id = ?
                    """,
                    (clean_summary, now, now, action_text, room_id, participant_id),
                )
                active_parts = [p for p in participants.values() if p["excluded_at"] is None]
                blind_count = sum(int(p["blind_done"]) for p in active_parts) + 1
                if blind_count >= len(active_parts):
                    new_phase = "open"
                    unlocked = True
            else:
                action_text = (
                    "已表态完成"
                    if done
                    else (f"新增 {len(created_ids)} 条观点" if created_ids else "已更新立场")
                )
                conn.execute(
                    """
                    UPDATE participants
                    SET done = CASE WHEN ? THEN 1 ELSE done END,
                        final_summary = CASE WHEN ? != '' THEN ? ELSE final_summary END,
                        first_read_at = COALESCE(first_read_at, ?),
                        last_read_seq = MAX(last_read_seq, ?),
                        last_active_at = ?,
                        last_action = ?
                    WHERE room_id = ? AND participant_id = ?
                    """,
                    (
                        1 if done else 0,
                        clean_summary,
                        clean_summary,
                        now,
                        seq,
                        now,
                        action_text,
                        room_id,
                        participant_id,
                    ),
                )

            conn.execute(
                """
                UPDATE rooms
                SET seq = ?, point_counter = ?, phase = ?, presence_seq = presence_seq + 1,
                    unlocked_at = CASE WHEN ? THEN ? ELSE unlocked_at END,
                    unlocked_seq = CASE WHEN ? THEN ? ELSE unlocked_seq END
                WHERE id = ?
                """,
                (
                    seq,
                    point_counter,
                    new_phase,
                    1 if unlocked else 0,
                    now,
                    1 if unlocked else 0,
                    seq,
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
            "progress": {
                "participants_total": len(active_refreshed),
                "blind_done": sum(int(p["blind_done"]) for p in active_refreshed),
                "done": sum(int(p["done"]) for p in active_refreshed),
            },
            "seq": seq,
        }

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
        parsed = [
            r if isinstance(r, ReplyItem) else ReplyItem.model_validate(r)
            for r in (replies or [])
        ]
        clean_summary = summary.strip()
        clean_msg_id = client_msg_id.strip() if client_msg_id and client_msg_id.strip() else None
        if not parsed and not done and not clean_summary:
            raise BoardError("INVALID_INPUT", "Provide at least one reply, summary, or done=True.")

        now = time.time()
        with transaction(self.db_path, write=True) as conn:
            room = self._get_room(conn, room_id)
            phase = str(room["phase"])
            if phase != "open":
                raise BoardError(
                    "PHASE_MISMATCH",
                    f"Replies are only allowed while room is 'open' (current: '{phase}').",
                )
            participants = self._get_participants(conn, room_id)
            me = self._require_active(participants, participant_id, room_id)

            if clean_msg_id is not None:
                existing = conn.execute(
                    """
                    SELECT id, seq FROM entries
                    WHERE room_id = ? AND author_id = ?
                      AND (client_msg_id = ? OR client_msg_id LIKE ?)
                    ORDER BY seq
                    """,
                    (room_id, participant_id, clean_msg_id, f"{clean_msg_id}#%"),
                ).fetchall()
                if existing:
                    return {
                        "room_id": room_id,
                        "your_seat": str(me["seat"]),
                        "created_ids": [str(r["id"]) for r in existing],
                        "done": bool(me["done"]),
                        "deduplicated": True,
                        "seq": int(room["seq"]),
                    }

            point_rows = conn.execute(
                "SELECT id, author_id FROM entries WHERE room_id = ? AND parent_id IS NULL",
                (room_id,),
            ).fetchall()
            point_authors = {str(r["id"]): str(r["author_id"]) for r in point_rows}

            merge_rows = conn.execute(
                """
                SELECT parent_id, target_id FROM entries
                WHERE room_id = ? AND stance = 'merge_into' AND target_id IS NOT NULL
                """,
                (room_id,),
            ).fetchall()
            merge_map = {str(r["parent_id"]): str(r["target_id"]) for r in merge_rows}

            seq = int(room["seq"])
            reply_counter = int(room["reply_counter"])
            created_ids: list[str] = []
            last_action_desc = ""

            for idx, item in enumerate(parsed):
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

                seq += 1
                reply_counter += 1
                rid = f"R{reply_counter}"
                created_ids.append(rid)
                entry_msg_id = (
                    f"{clean_msg_id}#{idx}"
                    if clean_msg_id is not None and len(parsed) > 1
                    else clean_msg_id
                )
                conn.execute(
                    """
                    INSERT INTO entries (
                        id, room_id, parent_id, author_id, kind, stance, target_id,
                        title, body, refs_json, origin_phase, client_msg_id, seq, created_at
                    ) VALUES (?, ?, ?, ?, '', ?, ?, '', ?, ?, 'open', ?, ?, ?)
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
                        entry_msg_id,
                        seq,
                        now,
                    ),
                )
                verb = _STANCE_LABELS.get(item.stance, "回复")
                last_action_desc = f"{verb}了 {item.target_id}"

            if not parsed:
                seq += 1

            if done:
                last_action_desc = "已表态完成"
            elif not last_action_desc:
                last_action_desc = "已更新小结"

            conn.execute(
                """
                UPDATE participants
                SET done = CASE WHEN ? THEN 1 ELSE done END,
                    final_summary = CASE WHEN ? != '' THEN ? ELSE final_summary END,
                    first_read_at = COALESCE(first_read_at, ?),
                    last_read_seq = MAX(last_read_seq, ?),
                    last_active_at = ?,
                    last_action = ?
                WHERE room_id = ? AND participant_id = ?
                """,
                (
                    1 if done else 0,
                    clean_summary,
                    clean_summary,
                    now,
                    seq,
                    now,
                    last_action_desc,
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
            "done": done or bool(me["done"]),
            "progress": {
                "participants_total": len(active_refreshed),
                "done": done_cnt,
                "all_done": done_cnt >= len(active_refreshed),
            },
            "seq": seq,
        }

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
                        SET excluded_at = ?, last_action = '提前解锁已跳过'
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
    ) -> dict[str, Any]:
        """Close the room, reveal participant identities, optionally attach settlement point tags, and return a digest."""
        now = time.time()
        clean_decision = decision.strip()
        clean_summary = summary.strip()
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
                        closed_at = ?,
                        seq = ?,
                        presence_seq = presence_seq + 1
                    WHERE id = ?
                    """,
                    (clean_decision, clean_summary, now, seq, room_id),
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
            points, _ = self._derive_board_state(room, participants, entries, reveal=True)
            part_progress = self._participant_progress(room, participants, entries, reveal=True)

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
                counts = f"agree {len(st['agree'])} / challenge {len(st['challenge'])}"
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
            points, _ = self._derive_board_state(room, participants, entries, reveal=True)
            part_progress = self._participant_progress(room, participants, entries, reveal=True)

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
                        "verb": _STANCE_LABELS.get(stance, "回复") if is_reply else "提出",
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
            "recent_activity": recent,
        }

    def get_model_stats(
        self,
        *,
        limit_rooms: int = 200,
        min_sample_threshold: int = 5,
    ) -> dict[str, Any]:
        """Aggregate calibrated cross-room per-model metrics (and effort breakdown) purely from SQLite."""
        clamped = max(1, min(limit_rooms, 1000))
        threshold = max(1, int(min_sample_threshold))
        buckets: dict[tuple[str, str], dict[str, Any]] = {}

        def _bucket(model: str, effort: str) -> dict[str, Any]:
            key = (model, effort)
            if key not in buckets:
                buckets[key] = {
                    "model": model,
                    "reasoning_effort": effort,
                    "_rooms": set(),
                    "total_points": 0,
                    "reviewed_points": 0,
                    "agreed_points": 0,
                    "contested_points": 0,
                    "withdrawn_points": 0,
                    "overreaction_points": 0,
                    "peer_agrees_received": 0,
                    "peer_agrees_possible": 0,
                    "blind_points": 0,
                    "blind_matched_points": 0,
                    "blind_hits": 0,
                    "challenges_issued": 0,
                    "challenges_upheld": 0,
                    "challenge_replies_issued": 0,
                    "refines_issued": 0,
                    "agrees_issued": 0,
                    "replies_total": 0,
                    "_tags": {},
                }
            return buckets[key]

        total_points_all = 0
        total_reviewed_all = 0
        total_agreed_all = 0
        total_contested_all = 0
        total_withdrawn_all = 0
        total_overreaction_all = 0

        with transaction(self.db_path, write=False) as conn:
            rooms = conn.execute(
                "SELECT * FROM rooms WHERE phase != 'blind' ORDER BY created_at DESC LIMIT ?",
                (clamped,),
            ).fetchall()

            for room in rooms:
                rid = str(room["id"])
                participants = self._get_participants(conn, rid)
                entries = self._load_entries(conn, rid)
                points, point_index = self._derive_board_state(
                    room, participants, entries, reveal=True
                )

                active_ids = {
                    pid for pid, part in participants.items() if part["excluded_at"] is None
                }
                ident: dict[str, tuple[str, str]] = {}
                for pid, part in participants.items():
                    model = str(part["model"] or "").strip() or pid
                    effort = str(part["effort"] or "").strip().lower() or "default"
                    ident[pid] = (model, effort)
                    if part["excluded_at"] is None:
                        _bucket(model, effort)["_rooms"].add(rid)

                point_author: dict[str, str] = {}
                replies_by_parent: dict[str, list[sqlite3.Row]] = {}
                for e in entries:
                    aid = str(e["author_id"])
                    if e["parent_id"] is None:
                        point_author[str(e["id"])] = aid
                    else:
                        replies_by_parent.setdefault(str(e["parent_id"]), []).append(e)
                        if aid in ident:
                            rb = _bucket(*ident[aid])
                            rb["replies_total"] += 1
                            rst = str(e["stance"] or "")
                            if rst == "agree":
                                rb["agrees_issued"] += 1
                            elif rst == "refine":
                                rb["refines_issued"] += 1
                            elif rst == "challenge":
                                rb["challenge_replies_issued"] += 1

                for p in points:
                    pid_key = str(p["id"])
                    author_id = point_author.get(pid_key)
                    if author_id is None or author_id not in ident:
                        continue
                    b = _bucket(*ident[author_id])
                    b["total_points"] += 1
                    total_points_all += 1
                    if str(p["origin_phase"]) == "blind":
                        b["blind_points"] += 1

                    pt_tags = [str(t).strip() for t in p.get("tags", []) if str(t).strip()]
                    pt_tags_lower = {tag.lower() for tag in pt_tags}
                    has_factual_error = bool(pt_tags_lower & _FACTUAL_ERROR_TAGS)
                    has_blind_overlap = bool(pt_tags_lower & _BLIND_OVERLAP_TAGS)
                    if pt_tags:
                        tmap: dict[str, int] = b["_tags"]
                        for tag in pt_tags:
                            tmap[tag] = tmap.get(tag, 0) + 1
                        if pt_tags_lower & _OVERREACTION_TAGS:
                            b["overreaction_points"] += 1
                            total_overreaction_all += 1

                    status = str(p["status"])
                    is_refuted = status == "withdrawn" or has_factual_error
                    merged_into = p.get("merged_into")
                    if merged_into is not None:
                        canon = point_index.get(str(merged_into))
                        canon_author = point_author.get(str(merged_into))
                        canon_refuted = (
                            canon is not None
                            and (
                                str(canon["status"]) == "withdrawn"
                                or bool(
                                    {str(t).strip().lower() for t in canon.get("tags", [])}
                                    & _FACTUAL_ERROR_TAGS
                                )
                            )
                        )
                        if (
                            canon is not None
                            and canon_author is not None
                            and canon_author != author_id
                            and not canon_refuted
                        ):
                            b["reviewed_points"] += 1
                            b["agreed_points"] += 1
                            possible_peers = len(active_ids - {author_id})
                            if possible_peers > 0:
                                author_seat = str(participants[author_id]["seat"])
                                canon_peer_agrees = sum(
                                    1
                                    for lbl in canon.get("stances", {}).get("agree", [])
                                    if str(lbl).split(" ")[0] != author_seat
                                )
                                b["peer_agrees_received"] += min(canon_peer_agrees, possible_peers)
                                b["peer_agrees_possible"] += possible_peers
                            total_reviewed_all += 1
                            total_agreed_all += 1
                            if (
                                str(p["origin_phase"]) == "blind"
                                and str(canon["origin_phase"]) == "blind"
                            ):
                                b["blind_hits"] += 1
                                b["blind_matched_points"] += 1
                        continue

                    # Canonical point
                    explicit_blind_hits = (
                        max(0, int(p.get("independent_blind_hits") or 0) - 1)
                        if not is_refuted and str(p["origin_phase"]) == "blind"
                        else 0
                    )
                    if explicit_blind_hits > 0:
                        b["blind_hits"] += explicit_blind_hits
                        b["blind_matched_points"] += 1
                    elif has_blind_overlap and not is_refuted and str(p["origin_phase"]) == "blind":
                        b["blind_hits"] += 1
                        b["blind_matched_points"] += 1

                    peer_actors: set[str] = set()
                    for ch_id in p.get("merged_from", []):
                        ch_author = point_author.get(str(ch_id))
                        if ch_author and ch_author != author_id:
                            peer_actors.add(ch_author)

                    # Gather chronological replies on canonical point + merged children
                    all_reps: list[sqlite3.Row] = list(replies_by_parent.get(pid_key, []))
                    for ch_id in p.get("merged_from", []):
                        for r in replies_by_parent.get(str(ch_id), []):
                            if str(r["stance"]) != "merge_into":
                                all_reps.append(r)
                    all_reps.sort(key=lambda r: int(r["seq"]))

                    challenged_by: set[str] = set()
                    active_challengers: set[str] = set()
                    for r in all_reps:
                        r_actor = str(r["author_id"])
                        if r_actor == author_id:
                            continue
                        peer_actors.add(r_actor)
                        r_stance = str(r["stance"])
                        if r_stance == "challenge":
                            challenged_by.add(r_actor)
                            active_challengers.add(r_actor)
                        elif r_stance in ("agree", "withdraw"):
                            active_challengers.discard(r_actor)

                    if peer_actors:
                        b["reviewed_points"] += 1
                        total_reviewed_all += 1
                        possible_peers = len(active_ids - {author_id})
                        if possible_peers > 0:
                            author_seat = str(participants[author_id]["seat"])
                            peer_agrees = sum(
                                1
                                for lbl in p.get("stances", {}).get("agree", [])
                                if str(lbl).split(" ")[0] != author_seat
                            )
                            b["peer_agrees_received"] += min(peer_agrees, possible_peers)
                            b["peer_agrees_possible"] += possible_peers
                        if is_refuted:
                            b["withdrawn_points"] += 1
                            total_withdrawn_all += 1
                        elif status == "contested":
                            b["contested_points"] += 1
                            total_contested_all += 1
                        elif status == "agreed":
                            b["agreed_points"] += 1
                            total_agreed_all += 1

                    for challenger_id in challenged_by:
                        if challenger_id not in ident:
                            continue
                        cb = _bucket(*ident[challenger_id])
                        cb["challenges_issued"] += 1
                        if is_refuted and challenger_id in active_challengers:
                            cb["challenges_upheld"] += 1

        grouped: dict[str, list[dict[str, Any]]] = {}
        for b in buckets.values():
            grouped.setdefault(str(b["model"]), []).append(b)

        additive = (
            "total_points",
            "reviewed_points",
            "agreed_points",
            "contested_points",
            "withdrawn_points",
            "overreaction_points",
            "peer_agrees_received",
            "peer_agrees_possible",
            "blind_points",
            "blind_matched_points",
            "blind_hits",
            "challenges_issued",
            "challenges_upheld",
            "challenge_replies_issued",
            "refines_issued",
            "agrees_issued",
            "replies_total",
        )

        def _finalize_metrics(
            totals: Mapping[str, int], rooms_cnt: int, tags_map: Mapping[str, int]
        ) -> dict[str, Any]:
            tot = totals["total_points"]
            rev = totals["reviewed_points"]
            agr = totals["agreed_points"]
            con = totals["contested_points"]
            wdr = totals["withdrawn_points"]
            ovr = totals["overreaction_points"]
            bpts = totals["blind_points"]
            bmatch = totals["blind_matched_points"]
            poss = totals["peer_agrees_possible"]
            disputed = con + wdr
            iss = totals["challenges_issued"]
            uph = totals["challenges_upheld"]
            reps = totals["replies_total"]
            return {
                "rooms_participated": rooms_cnt,
                "sufficient_sample": rev >= threshold,
                **{k: totals[k] for k in additive},
                "disputed_points": disputed,
                "agreement_rate": round((agr / rev) * 100.0, 1) if rev > 0 else None,
                "agreement_rate_ci": _wilson_ci_95(agr, rev),
                "contested_rate": round((disputed / rev) * 100.0, 1) if rev > 0 else None,
                "contested_rate_ci": _wilson_ci_95(disputed, rev),
                "overreaction_rate": round((ovr / tot) * 100.0, 1) if tot > 0 else None,
                "overreaction_rate_ci": _wilson_ci_95(ovr, tot),
                "blind_hit_rate": round((bmatch / bpts) * 100.0, 1) if bpts > 0 else None,
                "peer_approval_rate": (
                    round((totals["peer_agrees_received"] / poss) * 100.0, 1) if poss > 0 else None
                ),
                "challenge_rate": round((totals["challenge_replies_issued"] / reps) * 100.0, 1) if reps > 0 else None,
                "refine_rate": round((totals["refines_issued"] / reps) * 100.0, 1) if reps > 0 else None,
                "agree_rate_given": round((totals["agrees_issued"] / reps) * 100.0, 1) if reps > 0 else None,
                "withdrawal_rate": round((wdr / rev) * 100.0, 1) if rev > 0 else None,
                "withdrawal_rate_ci": _wilson_ci_95(wdr, rev),
                "challenge_upheld_rate": round((uph / iss) * 100.0, 1) if iss > 0 else None,
                "challenge_upheld_rate_ci": _wilson_ci_95(uph, iss),
                "tags_received": dict(sorted(tags_map.items(), key=lambda kv: (-kv[1], kv[0]))),
            }

        models_out: list[dict[str, Any]] = []
        for model_name, model_buckets in grouped.items():
            model_buckets.sort(
                key=lambda item: (
                    _EFFORT_ORDER.get(str(item["reasoning_effort"]), 55),
                    str(item["reasoning_effort"]),
                )
            )
            model_rooms: set[str] = set()
            effort_rows: list[dict[str, Any]] = []
            totals: dict[str, int] = {k: 0 for k in additive}
            model_tags: dict[str, int] = {}

            for b in model_buckets:
                model_rooms.update(b["_rooms"])
                bt = {k: int(b[k]) for k in additive}
                for k in additive:
                    totals[k] += bt[k]
                b_tags: dict[str, int] = b["_tags"]
                for tk, tv in b_tags.items():
                    model_tags[tk] = model_tags.get(tk, 0) + tv
                effort_rows.append(
                    {
                        "reasoning_effort": str(b["reasoning_effort"]),
                        **_finalize_metrics(bt, len(b["_rooms"]), b_tags),
                    }
                )

            models_out.append(
                {
                    "model": model_name,
                    **_finalize_metrics(totals, len(model_rooms), model_tags),
                    "reasoning_efforts": effort_rows,
                }
            )

        models_out.sort(
            key=lambda m: (
                not bool(m["sufficient_sample"]),
                -(float(m["agreement_rate"]) if m["agreement_rate"] is not None else -1.0),
                float(m["contested_rate"]) if m["contested_rate"] is not None else 101.0,
                float(m["overreaction_rate"]) if m["overreaction_rate"] is not None else 101.0,
                -(float(m["peer_approval_rate"]) if m["peer_approval_rate"] is not None else -1.0),
                -int(m["challenges_issued"]),
                -int(m["reviewed_points"]),
                str(m["model"]),
            )
        )

        total_disputed_all = total_contested_all + total_withdrawn_all
        return {
            "rooms_scanned": len(rooms),
            "min_sample_threshold": threshold,
            "total_points": total_points_all,
            "total_reviewed_points": total_reviewed_all,
            "total_agreed_points": total_agreed_all,
            "total_contested_points": total_contested_all,
            "total_withdrawn_points": total_withdrawn_all,
            "total_overreaction_points": total_overreaction_all,
            "overall_agreement_rate_pct": (
                round((total_agreed_all / total_reviewed_all) * 100.0, 1)
                if total_reviewed_all > 0
                else 0.0
            ),
            "overall_contested_rate_pct": (
                round((total_disputed_all / total_reviewed_all) * 100.0, 1)
                if total_reviewed_all > 0
                else 0.0
            ),
            "overall_overreaction_rate_pct": (
                round((total_overreaction_all / total_points_all) * 100.0, 1)
                if total_points_all > 0
                else 0.0
            ),
            "overall_withdrawal_rate_pct": (
                round((total_withdrawn_all / total_reviewed_all) * 100.0, 1)
                if total_reviewed_all > 0
                else 0.0
            ),
            "models": models_out,
        }
