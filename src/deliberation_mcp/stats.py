"""Read-only model statistics over the board's derived point and stance data."""

from __future__ import annotations

import math
import re
import sqlite3
from collections import Counter, defaultdict
from collections.abc import Iterable, Mapping, Sequence
from dataclasses import dataclass
from typing import Any

type StatsRoom = tuple[
    sqlite3.Row, dict[str, sqlite3.Row], list[sqlite3.Row], dict[str, dict[str, Any]]
]

_EFFORT_ORDER: dict[str, int] = {
    "none": 0,
    "minimal": 5,
    "low": 10,
    "medium": 20,
    "high": 30,
    "xhigh": 40,
    "max": 50,
    "ultra": 52,
    "ultrathink": 54,
    "default": 60,
}

_KNOWN_EFFORTS: frozenset[str] = frozenset(
    {
        *_EFFORT_ORDER,
        "min",
        "med",
        "x-high",
        "extra-high",
        "extra_high",
    }
)

_TRAILING_PAREN_RE = re.compile(r"^(.+?)\s*[(\uff08]([^()\uff08\uff09]+)[)\uff09]\s*$")


def normalize_model_effort(model: str, effort: str = "") -> tuple[str, str]:
    """Split a trailing parenthesized effort label out of `model` when `effort` is empty or matches."""
    clean_model = model.strip()
    clean_effort = effort.strip()
    match = _TRAILING_PAREN_RE.match(clean_model)
    if match:
        base = match.group(1).strip()
        tag = match.group(2).strip().lower()
        if base and tag in _KNOWN_EFFORTS:
            if not clean_effort:
                return base, tag
            if clean_effort.lower() == tag:
                return base, clean_effort
    return clean_model, clean_effort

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


_COUNTS = (
    "total_points",
    "reviewed_points",
    "agreed_points",
    "adopted_points",
    "adoption_assessed_points",
    "effective_corrections",
    "correction_assessed_points",
    "contested_points",
    "withdrawn_points",
    "author_withdrawn_points",
    "factual_error_tagged_points",
    "overreaction_points",
    "peer_agrees_received",
    "peer_agrees_possible",
    "blind_points",
    "blind_overlap_points",
    "blind_overlap_assessed_points",
    "blind_matched_points",
    "blind_hits",
    "challenges_issued",
    "challenges_upheld",
    "challenge_replies_issued",
    "refines_issued",
    "agrees_issued",
    "replies_total",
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


def _percentage(count: int, total: int) -> float | None:
    return round((count / total) * 100.0, 1) if total else None


type _Group = tuple[str, str | None]  # None combines all efforts of a model.


@dataclass
class _Comparison:
    rooms: int = 0
    reviewed: int = 0
    support: float = 0.0
    peer_support: float = 0.0
    contested: float = 0.0
    peer_contested: float = 0.0

    def add_room(self, own: Counter[str], others: Counter[str]) -> None:
        reviewed, peers = own.total(), others.total()
        self.rooms += 1
        self.reviewed += reviewed
        self.support += own["agreed"] / reviewed
        self.peer_support += others["agreed"] / peers
        self.contested += (own["contested"] + own["withdrawn"]) / reviewed
        self.peer_contested += (others["contested"] + others["withdrawn"]) / peers

    def metrics(self) -> dict[str, Any]:
        def mean(total: float) -> float | None:
            return round(100 * total / self.rooms, 1) if self.rooms else None

        return {
            "comparable_rooms": self.rooms,
            "comparable_reviewed_points": self.reviewed,
            "relative_support_pp": mean(self.support - self.peer_support),
            "matched_support_rate": mean(self.support),
            "matched_peer_support_rate": mean(self.peer_support),
            "relative_contested_pp": mean(self.contested - self.peer_contested),
            "matched_contested_rate": mean(self.contested),
            "matched_peer_contested_rate": mean(self.peer_contested),
        }


def _compare_room(
    comparisons: defaultdict[_Group, _Comparison],
    outcomes: Mapping[_Group, Counter[str]],
) -> bool:
    """Give each comparable room one vote. A model never competes with its own seats."""
    models = [counts for (_, effort), counts in outcomes.items() if effort is None]
    if len(models) < 2:
        return False
    total: Counter[str] = Counter()
    for counts in models:
        total.update(counts)
    for key, own in outcomes.items():
        comparisons[key].add_room(own, total - outcomes[key[0], None])
    return True


def _seat_durations(
    room: sqlite3.Row,
    participants: Mapping[str, sqlite3.Row],
    entries: Sequence[sqlite3.Row],
) -> dict[str, float]:
    """Return each active seat's first-pass duration in seconds for within-room normalization."""
    room_created_at = float(room["created_at"])
    unlocked_at = float(room["unlocked_at"]) if room["unlocked_at"] is not None else None
    blind_room = bool(room["blind"])
    active = {pid: p for pid, p in participants.items() if p["excluded_at"] is None}

    blind_end_by_actor: dict[str, float] = {}
    first_entry_by_actor: dict[str, float] = {}
    for entry in entries:
        aid = str(entry["author_id"])
        ts = float(entry["created_at"])
        if entry["origin_phase"] == "blind":
            prev = blind_end_by_actor.get(aid)
            if prev is None or ts > prev:
                blind_end_by_actor[aid] = ts
        prev_first = first_entry_by_actor.get(aid)
        if prev_first is None or ts < prev_first:
            first_entry_by_actor[aid] = ts

    use_blind = blind_room and any(int(p["blind_done"]) for p in active.values())
    durations: dict[str, float] = {}
    for pid, part in active.items():
        if use_blind:
            if not int(part["blind_done"]):
                continue
            raw_end = (
                part["blind_submitted_at"] if "blind_submitted_at" in part.keys() else None
            )
            end = float(raw_end) if raw_end is not None else blind_end_by_actor.get(pid)
            fallback_start = room_created_at
        else:
            end = first_entry_by_actor.get(pid)
            fallback_start = (
                unlocked_at
                if unlocked_at is not None and end is not None and unlocked_at < end
                else room_created_at
            )
        if end is None:
            continue
        raw_start = part["first_read_at"]
        start = (
            float(raw_start)
            if raw_start is not None and float(raw_start) < end
            else fallback_start
        )
        dur = end - start
        if dur > 0 and math.isfinite(dur):
            durations[pid] = dur
    return durations


def _finalize_metrics(
    totals: Mapping[str, int],
    rooms_cnt: int,
    tags_map: Mapping[str, int],
    threshold: int,
    comparison: _Comparison,
    timing: tuple[int, float, float] = (0, 0.0, 0.0),
) -> dict[str, Any]:
    tot = totals["total_points"]
    rev = totals["reviewed_points"]
    agr = totals["agreed_points"]
    con = totals["contested_points"]
    wdr = totals["withdrawn_points"]
    awdr = totals["author_withdrawn_points"]
    ferr = totals["factual_error_tagged_points"]
    ovr = totals["overreaction_points"]
    bpts = totals["blind_points"]
    bmatch = totals["blind_matched_points"]
    poss = totals["peer_agrees_possible"]
    disputed = con + wdr
    iss = totals["challenges_issued"]
    uph = totals["challenges_upheld"]
    reps = totals["replies_total"]
    dur_samples, log_rel_sum, dur_sec_sum = timing
    return {
        "rooms_participated": rooms_cnt,
        "sufficient_sample": rev >= threshold,
        **totals,
        **comparison.metrics(),
        "adoption_rate": _percentage(totals["adopted_points"], totals["adoption_assessed_points"]),
        "effective_correction_rate": _percentage(
            totals["effective_corrections"], totals["correction_assessed_points"]
        ),
        "disputed_points": disputed,
        "agreement_rate": _percentage(agr, rev),
        "agreement_rate_ci": _wilson_ci_95(agr, rev),
        "contested_rate": _percentage(disputed, rev),
        "contested_rate_ci": _wilson_ci_95(disputed, rev),
        "overreaction_rate": _percentage(ovr, tot),
        "overreaction_rate_ci": _wilson_ci_95(ovr, tot),
        "blind_hit_rate": _percentage(bmatch, bpts),
        "blind_overlap_rate": _percentage(
            totals["blind_overlap_points"], totals["blind_overlap_assessed_points"]
        ),
        "peer_approval_rate": _percentage(totals["peer_agrees_received"], poss),
        "challenge_rate": _percentage(totals["challenge_replies_issued"], reps),
        "refine_rate": _percentage(totals["refines_issued"], reps),
        "agree_rate_given": _percentage(totals["agrees_issued"], reps),
        "withdrawal_rate": _percentage(wdr, rev),
        "withdrawal_rate_ci": _wilson_ci_95(wdr, rev),
        "author_withdrawal_rate": _percentage(awdr, tot),
        "author_withdrawal_rate_ci": _wilson_ci_95(awdr, tot),
        "factual_error_rate": _percentage(ferr, tot),
        "factual_error_rate_ci": _wilson_ci_95(ferr, tot),
        "challenge_upheld_rate": _percentage(uph, iss),
        "challenge_upheld_rate_ci": _wilson_ci_95(uph, iss),
        "duration_samples": dur_samples,
        "relative_duration": (
            round(math.exp(log_rel_sum / dur_samples), 2) if dur_samples > 0 else None
        ),
        "avg_duration_seconds": (
            round(dur_sec_sum / dur_samples, 1) if dur_samples > 0 else None
        ),
        "tags_received": dict(sorted(tags_map.items(), key=lambda kv: (-kv[1], kv[0]))),
    }


def get_model_stats(rooms: Iterable[StatsRoom], min_sample_threshold: int) -> dict[str, Any]:
    """Aggregate one closed room at a time from a consistent board snapshot."""
    threshold = max(1, int(min_sample_threshold))
    buckets: dict[tuple[str, str], dict[str, Any]] = {}
    comparisons: defaultdict[_Group, _Comparison] = defaultdict(_Comparison)

    def _bucket(model: str, effort: str) -> dict[str, Any]:
        key = (model, effort)
        if key not in buckets:
            buckets[key] = {
                "model": model,
                "reasoning_effort": effort,
                "_rooms": set(),
                **dict.fromkeys(_COUNTS, 0),
                "_duration_samples": 0,
                "_log_rel_duration_sum": 0.0,
                "_duration_seconds_sum": 0.0,
                "_tags": {},
            }
        return buckets[key]

    rooms_scanned = 0
    timed_rooms = 0
    comparable_rooms = 0
    for room, participants, entries, point_index in rooms:
        rid = str(room["id"])
        rooms_scanned += 1
        room_outcomes: defaultdict[_Group, Counter[str]] = defaultdict(Counter)
        active_ids = {
            pid for pid, part in participants.items() if part["excluded_at"] is None
        }
        ident: dict[str, tuple[str, str]] = {}
        for pid, part in participants.items():
            model, raw_effort = normalize_model_effort(
                str(part["model"] or ""), str(part["effort"] or "")
            )
            effort = raw_effort.lower() or "default"
            ident[pid] = (model, effort)
            if part["excluded_at"] is None:
                _bucket(model, effort)["_rooms"].add(rid)

        seat_durs = _seat_durations(room, participants, entries)
        if len(seat_durs) >= 2:
            timed_rooms += 1
            log_room_mean = sum(math.log(d) for d in seat_durs.values()) / len(seat_durs)
            for pid, dur in seat_durs.items():
                if pid not in ident:
                    continue
                tb = _bucket(*ident[pid])
                tb["_duration_samples"] += 1
                tb["_log_rel_duration_sum"] += math.log(dur) - log_room_mean
                tb["_duration_seconds_sum"] += dur

        # Reply mix counts only active seats' replies to someone else's point.
        for p in point_index.values():
            for actor, rst in p["peer_replies"]:
                rb = _bucket(*ident[actor])
                rb["replies_total"] += 1
                if rst == "agree":
                    rb["agrees_issued"] += 1
                elif rst == "refine":
                    rb["refines_issued"] += 1
                elif rst == "challenge":
                    rb["challenge_replies_issued"] += 1

        tags_by_point = {
            pid: {str(tag).strip().lower() for tag in p["tags"]}
            for pid, p in point_index.items()
        }
        refuted_ids = {
            pid
            for pid, p in point_index.items()
            if p["status"] == "withdrawn" or tags_by_point[pid] & _FACTUAL_ERROR_TAGS
        }
        for pid, p in point_index.items():
            author_id = p["author_id"]
            b = _bucket(*ident[author_id])
            b["total_points"] += 1

            # Settlement evidence belongs to the exact point and can coexist with dissent.
            if "adopted" in p:
                b["adoption_assessed_points"] += 1
                b["adopted_points"] += int(p["adopted"])
            if "corrected_by" in p:
                candidates = p["correction_candidates"]
                credited = {candidates[reply] for reply in p["corrected_by"]}
                for actor in set(candidates.values()):
                    reviewer = _bucket(*ident[actor])
                    reviewer["correction_assessed_points"] += 1
                    reviewer["effective_corrections"] += int(actor in credited)

            blind_point = p["origin_phase"] == "blind"
            if blind_point:
                b["blind_points"] += 1
                if "blind_overlap" in p:
                    b["blind_overlap_assessed_points"] += 1
                    b["blind_overlap_points"] += int(p["blind_overlap"])

            pt_tags = [str(t).strip() for t in p.get("tags", []) if str(t).strip()]
            pt_tags_lower = tags_by_point[pid]
            if pt_tags:
                tmap: dict[str, int] = b["_tags"]
                for tag in pt_tags:
                    tmap[tag] = tmap.get(tag, 0) + 1
                if pt_tags_lower & _OVERREACTION_TAGS:
                    b["overreaction_points"] += 1

            b["author_withdrawn_points"] += int(p["status"] == "withdrawn")
            b["factual_error_tagged_points"] += int(bool(pt_tags_lower & _FACTUAL_ERROR_TAGS))
            # Historical settlement metrics combine withdrawals and error-tagged points.
            is_refuted = pid in refuted_ids
            merged_into = p["merged_into"]
            if merged_into is not None:
                canon = point_index.get(merged_into)
                if canon is None:
                    continue
                if is_refuted or tags_by_point[merged_into] & _FACTUAL_ERROR_TAGS:
                    status = "withdrawn"
                elif canon["status"] == "withdrawn":
                    continue  # The canonical author's own withdrawal does not settle the child.
                elif author_id in canon["challenge_ids"]:
                    status = "contested"
                else:
                    status = canon["status"]
                reviewed = canon["author_id"] != author_id
                blind_hits = int(canon["independent_blind_hits"] >= 2 and not p["author_withdrawn"])
            else:
                canon = p
                status = "withdrawn" if is_refuted else p["status"]
                reviewed = p["peer_reviewed"]
                blind_hits = max(
                    p["independent_blind_hits"] - 1,
                    int(bool(pt_tags_lower & _BLIND_OVERLAP_TAGS)),
                )
                for challenger_id in p["ever_challenged_ids"]:
                    cb = _bucket(*ident[challenger_id])
                    cb["challenges_issued"] += 1
                    # Upheld when a challenge that stood until answered hit a refuted claim:
                    # this point, or the merged child it was aimed at.
                    landed = p["landed_challenges"].get(challenger_id, set())
                    if landed and (is_refuted or not landed.isdisjoint(refuted_ids)):
                        cb["challenges_upheld"] += 1

            if blind_point and blind_hits and status != "withdrawn":
                b["blind_hits"] += blind_hits
                b["blind_matched_points"] += 1

            if not reviewed:
                continue
            b["reviewed_points"] += 1
            model, effort = ident[author_id]
            if model and author_id in active_ids:
                for key in ((model, None), (model, effort)):
                    room_outcomes[key][status] += 1

            # A refuted point earns no endorsement, even if peers agreed with its correction.
            if status != "withdrawn":
                b["peer_agrees_received"] += len(canon["agree_ids"] - {author_id})
            b["peer_agrees_possible"] += len(active_ids - {author_id})
            if status == "withdrawn":
                b["withdrawn_points"] += 1
            elif status == "contested":
                b["contested_points"] += 1
            elif status == "agreed":
                b["agreed_points"] += 1

        comparable_rooms += _compare_room(comparisons, room_outcomes)

    grouped: dict[str, list[dict[str, Any]]] = {}
    for b in buckets.values():
        # Legacy seats without a model count toward board totals only.
        if b["model"]:
            grouped.setdefault(str(b["model"]), []).append(b)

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
        totals: dict[str, int] = {k: 0 for k in _COUNTS}
        model_tags: dict[str, int] = {}
        model_dur_samples = 0
        model_log_rel_sum = 0.0
        model_dur_sec_sum = 0.0

        for b in model_buckets:
            model_rooms.update(b["_rooms"])
            bt = {k: int(b[k]) for k in _COUNTS}
            for k in _COUNTS:
                totals[k] += bt[k]
            b_tags: dict[str, int] = b["_tags"]
            for tk, tv in b_tags.items():
                model_tags[tk] = model_tags.get(tk, 0) + tv
            b_timing = (
                int(b["_duration_samples"]),
                float(b["_log_rel_duration_sum"]),
                float(b["_duration_seconds_sum"]),
            )
            model_dur_samples += b_timing[0]
            model_log_rel_sum += b_timing[1]
            model_dur_sec_sum += b_timing[2]
            effort_rows.append(
                {
                    "reasoning_effort": str(b["reasoning_effort"]),
                    **_finalize_metrics(
                        bt, len(b["_rooms"]), b_tags, threshold,
                        comparisons[model_name, b["reasoning_effort"]], b_timing,
                    ),
                }
            )

        models_out.append(
            {
                "model": model_name,
                **_finalize_metrics(
                    totals,
                    len(model_rooms),
                    model_tags,
                    threshold,
                    comparisons[model_name, None],
                    (model_dur_samples, model_log_rel_sum, model_dur_sec_sum),
                ),
                "reasoning_efforts": effort_rows,
            }
        )

    models_out.sort(
        key=lambda m: (
            m["relative_support_pp"] is None,
            m["comparable_reviewed_points"] < threshold,
            -(m["relative_support_pp"] or 0.0),
            -m["comparable_rooms"],
            -m["comparable_reviewed_points"],
            str(m["model"]),
        )
    )

    overall = {key: sum(b[key] for b in buckets.values()) for key in _COUNTS}
    reviewed = overall["reviewed_points"]
    points = overall["total_points"]
    disputed = overall["contested_points"] + overall["withdrawn_points"]
    return {
        "rooms_scanned": rooms_scanned,
        "comparable_rooms": comparable_rooms,
        "timed_rooms": timed_rooms,
        "min_sample_threshold": threshold,
        **{f"total_{key}": overall[key] for key in (
            "reviewed_points", "agreed_points", "contested_points", "withdrawn_points",
            "author_withdrawn_points", "factual_error_tagged_points", "overreaction_points",
        )},
        "total_points": points,
        "overall_agreement_rate_pct": _percentage(overall["agreed_points"], reviewed) or 0.0,
        "overall_contested_rate_pct": _percentage(disputed, reviewed) or 0.0,
        "overall_overreaction_rate_pct": _percentage(overall["overreaction_points"], points) or 0.0,
        "overall_withdrawal_rate_pct": _percentage(overall["withdrawn_points"], reviewed) or 0.0,
        "overall_author_withdrawal_rate_pct": (
            _percentage(overall["author_withdrawn_points"], points) or 0.0
        ),
        "overall_factual_error_rate_pct": (
            _percentage(overall["factual_error_tagged_points"], points) or 0.0
        ),
        "models": models_out,
    }
