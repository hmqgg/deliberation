"""Evidence links for a chair's review of a public discussion snapshot."""

from __future__ import annotations

import re
from collections.abc import Mapping
from typing import Any

from pydantic import BaseModel, ConfigDict, Field


class Review(BaseModel):
    """The chair selects evidence after reading the actual replies."""

    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True)

    seq: int = Field(ge=0, description="Sequence of the final full room_read.")
    evidence: dict[str, str] = Field(
        default_factory=dict,
        description="Point to peer reply and objection to later response, e.g. P1 → R2, R2 → R5.",
    )
    unresolved: dict[str, str] = Field(
        default_factory=dict, description="Objection reply ID to reason it remains unresolved."
    )


class Coverage:
    """Index eligible replies once per canonical thread, using seats even in anonymous rooms."""

    def __init__(self, points: Mapping[str, dict[str, Any]]) -> None:
        active = {pid: p for pid, p in points.items() if p["status"] not in ("merged", "withdrawn")}
        self.candidates: dict[str, list[str]] = {}
        self.objections: dict[str, str] = {}
        self._replies: dict[str, tuple[str, dict[str, Any]]] = {}

        for pid, point in active.items():
            self.objections.update((rid, pid) for rid in point["objection_ids"])
            for reply in point["replies"]:
                rid = reply["id"]
                self._replies[rid] = (pid, reply)
                if not self._eligible(reply):
                    continue
                # Only exact, explicit refs link threads. A mention in prose can be an example.
                source = reply.get("from_point_id", pid)
                for ref in (source, *reply["refs"]):
                    target = points.get(ref)
                    if not target or reply["seq"] <= target["seq"]:
                        continue
                    canonical = target["merged_into"] or ref
                    if canonical not in active or reply["seq"] <= active[canonical]["seq"]:
                        continue
                    seat = reply["author"]["seat"]
                    if seat in (target["author"]["seat"], active[canonical]["author"]["seat"]):
                        continue
                    # Multiple references can resolve to the same merged thread.
                    ids = self.candidates.setdefault(canonical, [])
                    if not ids or ids[-1] != rid:
                        ids.append(rid)

        self.missing = [pid for pid in active if pid not in self.candidates]

    @staticmethod
    def _eligible(reply: dict[str, Any]) -> bool:
        # A vote or question alone offers no separate evidence. The chair still
        # checks substance, including for comments, refinements and challenges.
        stance = reply["stance"]
        return stance in ("comment", "refine", "challenge") or (
            stance in ("agree", "question")
            and any(not re.fullmatch(r"[PR][0-9]+", ref) for ref in reply["refs"])
        )

    def as_dict(self) -> dict[str, Any]:
        return {
            "missing": self.missing,
            "candidates": self.candidates,
            "objections": self.objections,
        }

    def _objection(self, rid: str) -> tuple[str, dict[str, Any]]:
        # A material counterexample can also be raised in a refinement or comment.
        entry = self._replies.get(rid)
        if not entry or entry[1]["stance"] not in ("question", "challenge", "comment", "refine"):
            raise ValueError(f"{rid} is not an objection on an active point.")
        return entry

    def validate(self, review: Review) -> list[str]:
        """Reject misattributed links, then return IDs still needing the chair's attention."""
        for rid, reason in review.unresolved.items():
            self._objection(rid)
            if not reason or rid in review.evidence:
                raise ValueError(f"{rid} needs one response or a nonempty reason.")

        for source, response_id in review.evidence.items():
            if source.startswith("P"):
                if response_id not in self.candidates.get(source, ()):
                    raise ValueError(f"{response_id} is not a peer review candidate for {source}.")
                continue
            pid, objection = self._objection(source)
            if response_id not in self._replies:
                raise ValueError(f"Unknown response {response_id} for {source}.")
            target, response = self._replies[response_id]
            if (
                response["seq"] <= objection["seq"]
                or response["author"]["seat"] == objection["author"]["seat"]
                or (target != pid and source not in response["refs"])
                or not self._eligible(response)
            ):
                raise ValueError(
                    f"{response_id} is not a later response from another seat to {source}."
                )

        missing = [pid for pid in self.candidates if pid not in review.evidence]
        missing.extend(
            rid
            for rid in self.objections
            if rid not in review.evidence and rid not in review.unresolved
        )
        return self.missing + missing
