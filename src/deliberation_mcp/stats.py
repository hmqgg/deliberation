"""Read-only model statistics over the board's derived point and stance data."""

from __future__ import annotations

import math
import re
import sqlite3
from collections.abc import Iterable, Mapping
from typing import Any

type StatsRoom = tuple[str, dict[str, sqlite3.Row], list[sqlite3.Row], dict[str, dict[str, Any]]]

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
    "contested_points",
    "withdrawn_points",
    "author_withdrawn_points",
    "factual_error_tagged_points",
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


def _finalize_metrics(
    totals: Mapping[str, int], rooms_cnt: int, tags_map: Mapping[str, int], threshold: int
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
    return {
        "rooms_participated": rooms_cnt,
        "sufficient_sample": rev >= threshold,
        **totals,
        "disputed_points": disputed,
        "agreement_rate": _percentage(agr, rev),
        "agreement_rate_ci": _wilson_ci_95(agr, rev),
        "contested_rate": _percentage(disputed, rev),
        "contested_rate_ci": _wilson_ci_95(disputed, rev),
        "overreaction_rate": _percentage(ovr, tot),
        "overreaction_rate_ci": _wilson_ci_95(ovr, tot),
        "blind_hit_rate": _percentage(bmatch, bpts),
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
        "tags_received": dict(sorted(tags_map.items(), key=lambda kv: (-kv[1], kv[0]))),
    }


def get_model_stats(rooms: Iterable[StatsRoom], min_sample_threshold: int) -> dict[str, Any]:
    """Aggregate one closed room at a time from a consistent board snapshot."""
    threshold = max(1, int(min_sample_threshold))
    buckets: dict[tuple[str, str], dict[str, Any]] = {}

    def _bucket(model: str, effort: str) -> dict[str, Any]:
        key = (model, effort)
        if key not in buckets:
            buckets[key] = {
                "model": model,
                "reasoning_effort": effort,
                "_rooms": set(),
                **dict.fromkeys(_COUNTS, 0),
                "_tags": {},
            }
        return buckets[key]

    rooms_scanned = 0
    for rid, participants, entries, point_index in rooms:
        rooms_scanned += 1
        active_ids = {
            pid for pid, part in participants.items() if part["excluded_at"] is None
        }
        ident: dict[str, tuple[str, str]] = {}
        for pid, part in participants.items():
            raw_model, raw_effort = normalize_model_effort(
                str(part["model"] or ""), str(part["effort"] or "")
            )
            model = raw_model or pid
            effort = raw_effort.lower() or "default"
            ident[pid] = (model, effort)
            if part["excluded_at"] is None:
                _bucket(model, effort)["_rooms"].add(rid)

        for e in entries:
            aid = str(e["author_id"])
            if e["parent_id"] is None or aid not in ident:
                continue
            rb = _bucket(*ident[aid])
            rb["replies_total"] += 1
            rst = e["stance"]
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
        for pid, p in point_index.items():
            author_id = p["author_id"]
            b = _bucket(*ident[author_id])
            b["total_points"] += 1

            blind_point = p["origin_phase"] == "blind"
            if blind_point:
                b["blind_points"] += 1

            pt_tags = [str(t).strip() for t in p.get("tags", []) if str(t).strip()]
            pt_tags_lower = tags_by_point[pid]
            if pt_tags:
                tmap: dict[str, int] = b["_tags"]
                for tag in pt_tags:
                    tmap[tag] = tmap.get(tag, 0) + 1
                if pt_tags_lower & _OVERREACTION_TAGS:
                    b["overreaction_points"] += 1

            author_withdrawn = p["status"] == "withdrawn"
            error_tagged = bool(pt_tags_lower & _FACTUAL_ERROR_TAGS)
            b["author_withdrawn_points"] += int(author_withdrawn)
            b["factual_error_tagged_points"] += int(error_tagged)
            # Historical settlement metrics combine withdrawals and error-tagged points.
            is_refuted = author_withdrawn or error_tagged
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
                    if is_refuted and challenger_id in p["challenge_ids"]:
                        cb["challenges_upheld"] += 1

            if blind_point and blind_hits and status != "withdrawn":
                b["blind_hits"] += blind_hits
                b["blind_matched_points"] += 1

            if not reviewed:
                continue
            b["reviewed_points"] += 1

            b["peer_agrees_received"] += len(canon["agree_ids"] - {author_id})
            b["peer_agrees_possible"] += len(active_ids - {author_id})
            if status == "withdrawn":
                b["withdrawn_points"] += 1
            elif status == "contested":
                b["contested_points"] += 1
            elif status == "agreed":
                b["agreed_points"] += 1

    grouped: dict[str, list[dict[str, Any]]] = {}
    for b in buckets.values():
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

        for b in model_buckets:
            model_rooms.update(b["_rooms"])
            bt = {k: int(b[k]) for k in _COUNTS}
            for k in _COUNTS:
                totals[k] += bt[k]
            b_tags: dict[str, int] = b["_tags"]
            for tk, tv in b_tags.items():
                model_tags[tk] = model_tags.get(tk, 0) + tv
            effort_rows.append(
                {
                    "reasoning_effort": str(b["reasoning_effort"]),
                    **_finalize_metrics(bt, len(b["_rooms"]), b_tags, threshold),
                }
            )

        models_out.append(
            {
                "model": model_name,
                **_finalize_metrics(totals, len(model_rooms), model_tags, threshold),
                "reasoning_efforts": effort_rows,
            }
        )

    models_out.sort(
        key=lambda m: (
            not bool(m["sufficient_sample"]),
            -(float(m["agreement_rate"]) if m["agreement_rate"] is not None else -1.0),
            float(m["contested_rate"]) if m["contested_rate"] is not None else 101.0,
            -(float(m["peer_approval_rate"]) if m["peer_approval_rate"] is not None else -1.0),
            -int(m["challenges_issued"]),
            -int(m["reviewed_points"]),
            str(m["model"]),
        )
    )

    overall = {key: sum(m[key] for m in models_out) for key in _COUNTS}
    reviewed = overall["reviewed_points"]
    points = overall["total_points"]
    disputed = overall["contested_points"] + overall["withdrawn_points"]
    return {
        "rooms_scanned": rooms_scanned,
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
