"""Verdict aggregation, Borda scoring, Markdown ADR rendering, and calibrated model stats."""

from __future__ import annotations

import json
import math
import re
import sqlite3
from collections.abc import Callable, Mapping, Sequence
from typing import Any

from deliberation_mcp.models import ClaimStatus, SignoffStatus
from deliberation_mcp.state_machine import (
    ClaimView,
    derive_claim_view,
    normalize_option_choice,
    parse_stored_decision_vote,
    resolve_merge_target,
)

FIXED_BORDA_TOP_N = 8
DEFAULT_MIN_SAMPLE_THRESHOLD = 5
_WILSON_Z_95 = 1.959963984540054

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


def normalize_model_id(value: str) -> str:
    """Normalize a base model identifier for stats bucketing (trim, collapse whitespace, lowercase)."""
    return re.sub(r"\s+", " ", value.strip()).lower()


def _extract_model_effort_suffix(raw_model: str) -> tuple[str, str]:
    cleaned = re.sub(r"\s+", " ", raw_model.strip())
    if not cleaned:
        return "", ""
    for pattern in (_BRACKETED_EFFORT_RE, _DELIM_EFFORT_RE):
        match = pattern.match(cleaned)
        if match:
            base = re.sub(r"\s+", " ", match.group("base").strip())
            effort = normalize_reasoning_effort(match.group("effort"))
            if base and effort:
                return base, effort
    if not _KEEP_MODEL_SUFFIX_RE.search(cleaned):
        match = _DASH_EFFORT_RE.match(cleaned)
        if match:
            base = re.sub(r"\s+", " ", match.group("base").strip())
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
    cleaned_model = re.sub(r"\s+", " ", raw_model.strip())
    explicit_norm = normalize_reasoning_effort(explicit_effort)
    parsed_base, parsed_effort = _extract_model_effort_suffix(cleaned_model)
    if explicit_norm:
        if parsed_effort and parsed_effort == explicit_norm:
            return parsed_base, explicit_norm
        return cleaned_model, explicit_norm
    if parsed_effort:
        return parsed_base, parsed_effort
    return cleaned_model, "default"


def wilson_ci_95(successes: int, total: int) -> list[float] | None:
    """Compute Wilson 95% confidence interval as `[low_pct, high_pct]` in `[0.0, 100.0]`."""
    if total <= 0:
        return None
    clamped = max(0, min(successes, total))
    p = clamped / total
    z = _WILSON_Z_95
    z2 = z * z
    denom = 1.0 + z2 / total
    center = (p + z2 / (2.0 * total)) / denom
    half = (z / denom) * math.sqrt((p * (1.0 - p) / total) + (z2 / (4.0 * total * total)))
    low = max(0.0, center - half) * 100.0
    high = min(1.0, center + half) * 100.0
    return [round(low, 2), round(high, 2)]


def compute_borda_and_decision_votes(
    *,
    active_participants: Mapping[str, sqlite3.Row],
    merge_redirect: Mapping[str, str],
    claim_status_by_id: Mapping[str, ClaimStatus],
    claim_author_by_id: Mapping[str, str],
    claim_convergers_by_id: Mapping[str, int],
    claim_options_by_id: Mapping[str, list[dict[str, Any]]],
    title_by_id: Mapping[str, str],
    actor_label_fn: Callable[[str], str],
) -> tuple[list[dict[str, Any]], dict[str, dict[str, list[str]]], dict[str, list[dict[str, str]]]]:
    """Compute Peer-Only vs All-Seat Borda ranking and normalized DECISION vote tallies."""
    borda_all: dict[str, int] = {}
    borda_peer: dict[str, int] = {}
    borda_voters: dict[str, list[str]] = {}
    decision_tally: dict[str, dict[str, list[str]]] = {}
    decision_vote_notes: dict[str, list[dict[str, str]]] = {}

    for pid, part in active_participants.items():
        p_ids: list[str] = json.loads(part["cross_exam_priority_ids_json"] or "[]")
        resolved_ids: list[str] = []
        for raw_cid in p_ids:
            canon = resolve_merge_target(raw_cid, merge_redirect)
            if (
                canon not in claim_status_by_id
                or claim_status_by_id[canon] in ("retracted", "merged")
            ):
                continue
            if canon not in resolved_ids:
                resolved_ids.append(canon)
        voter_label = actor_label_fn(pid)
        for rank_idx, canon_cid in enumerate(resolved_ids):
            pts = max(1, FIXED_BORDA_TOP_N - rank_idx)
            borda_all[canon_cid] = borda_all.get(canon_cid, 0) + pts
            borda_voters.setdefault(canon_cid, []).append(f"{voter_label} (#{rank_idx + 1})")
            if pid != claim_author_by_id.get(canon_cid):
                borda_peer[canon_cid] = borda_peer.get(canon_cid, 0) + pts

        d_votes: dict[str, Any] = json.loads(part["cross_exam_decision_votes_json"] or "{}")
        for raw_cid, raw_vote in d_votes.items():
            canon = resolve_merge_target(raw_cid, merge_redirect)
            if (
                canon not in claim_status_by_id
                or claim_status_by_id[canon] in ("retracted", "merged")
            ):
                continue
            opt_raw, vote_note = parse_stored_decision_vote(raw_vote)
            if not opt_raw:
                continue
            opt_canon, _ = normalize_option_choice(opt_raw, claim_options_by_id.get(canon, []))
            decision_tally.setdefault(canon, {}).setdefault(opt_canon, []).append(voter_label)
            if vote_note:
                decision_vote_notes.setdefault(canon, []).append(
                    {"voter": voter_label, "option": opt_canon, "note": vote_note}
                )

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
    return borda_ranking, decision_tally, decision_vote_notes


def evaluate_signoff_gate(
    *,
    enriched_claims: Sequence[dict[str, Any]],
    claim_challenge_reasons_by_id: Mapping[str, Mapping[str, str]],
    actions_by_claim: Mapping[str, Sequence[Mapping[str, Any]]],
    reveal_map: Sequence[Mapping[str, Any]],
) -> dict[str, Any]:
    """Classify claims, compute GO/CONDITIONAL_GO/NO_GO sign-off gate, and build telemetry."""
    active_claims = [c for c in enriched_claims if c["status"] not in ("retracted", "merged")]

    def _is_scope_only_contested(claim_item: Mapping[str, Any]) -> bool:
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

    return {
        "signoff_status": signoff_status,
        "blocking_p0": blocking_p0,
        "human_tradeoffs": human_tradeoffs,
        "quick_wins": quick_wins,
        "preserved_minority": preserved_minority,
        "stalemate_claims": stalemate_claims,
        "counts_by_status": counts_by_status,
        "counts_by_track": counts_by_track,
        "telemetry": telemetry,
    }


def render_markdown_report(
    *,
    room: sqlite3.Row | Mapping[str, Any],
    signoff_status: SignoffStatus,
    reveal_map: Sequence[Mapping[str, Any]],
    claims: Sequence[Mapping[str, Any]],
    blocking_p0: Sequence[Mapping[str, Any]],
    human_tradeoffs: Sequence[Mapping[str, Any]],
    quick_wins: Sequence[Mapping[str, Any]],
    preserved_minority: Sequence[Mapping[str, Any]],
    borda_ranking: Sequence[Mapping[str, Any]],
    decision_tally: Mapping[str, Mapping[str, Sequence[str]]],
    decision_vote_notes: Mapping[str, Sequence[Mapping[str, str]]],
    incomplete_seats: Sequence[str],
    excluded_seats: Sequence[str],
    telemetry: Mapping[str, Any],
    chair_notes: str,
    title_override: str | None = None,
    threat_model_override: str | None = None,
    non_goals_override: Sequence[str] | None = None,
    lang: str = "en",
) -> str:
    """Render deterministic Markdown ADR report (English default or localized Chinese)."""
    is_zh = lang.lower().startswith("zh")
    title = title_override if title_override is not None else str(room["title"])
    threat_model = (
        threat_model_override
        if threat_model_override is not None
        else str(room["threat_model"] or "")
    )
    if non_goals_override is not None:
        non_goals = list(non_goals_override)
    else:
        raw_ng = room["non_goals_json"] if "non_goals_json" in room.keys() else "[]"
        non_goals = json.loads(raw_ng or "[]")

    if is_zh:
        hdr_title = f"# 审阅定案报告 (ADR)：{title}"
        lbl_room = "房间 ID"
        lbl_mode = "模式"
        lbl_gate = "签核结论"
        lbl_threat = "威胁模型"
        lbl_nongoals = "非目标"
        lbl_forced = "强制定案（未完成交叉质证）"
        lbl_excluded = "提前解锁时跳过席位"
        s1_title = "## 1. 席位揭晓、立场与评分演进"
        s1_cols = "| 席位 | 参与者 | 模型 | 立场 | 焦点视角 | 盲审分 | 质证后分 | 零问题声明 |"
        s2_title = "## 2. 全量主张处置台账（零静默丢弃）"
        s2_cols = "| ID | 提出方 | 类型 | 轨道 | 工作量 | 证据等级 | 共识 | 严重度 | 状态 | 标题 |"
        s3_title = "## 3. 优先级排序（Borda 计票 — 同行票 vs 全席位）"
        s3_cols = "| 排名 | 主张 | 同行 Borda | 全席位 Borda | 自投标记 | 投票明细 |"
        s4_title = "## 4. 决策选项投票"
        h_block = "5. 阻塞项（上线前必须解决）"
        h_verified = "6. 已验证共识（正确性与架构轨道）"
        h_quick = "7. 快速收益轨道（低风险，不淹没在 P2）"
        h_contested = "8. 其余争议主张"
        h_tradeoff = "9. 需人类拍板的权衡项"
        h_minority = "10. 保留的少数派/单方发现（未经同行质证）"
        h_assump = "11. 显式假设与护栏"
        h_retracted = "12. 已撤回 / 证伪主张"
        s13_title = "## 13. 反从众与审阅遥测"
        s14_title = "## 14. 主持人备注"
        none_txt = "_无。_"
        lbl_author = "提出方"
        lbl_stmt = "陈述"
        lbl_ground = "证据锚点"
        lbl_opts = "选项"
        lbl_mit = "缓解 / 下一步"
        lbl_ver = "验证方"
        lbl_chal = "未解质疑"
    else:
        hdr_title = f"# Deliberation Verdict: {title}"
        lbl_room = "Room ID"
        lbl_mode = "Mode"
        lbl_gate = "Sign-off Gate"
        lbl_threat = "Threat Model"
        lbl_nongoals = "Non-Goals"
        lbl_forced = "Forced Finalization (Incomplete Cross-Exam)"
        lbl_excluded = "Excluded on Early Unlock"
        s1_title = "## 1. Seat Reveal, Stances & Score Evolution"
        s1_cols = "| Seat | Participant | Model | Stance | Role | Blind | Post-Exam | Clean Override |"
        s2_title = "## 2. Full Claim Disposition Ledger (Zero-Dropping Accounting)"
        s2_cols = "| ID | Author | Kind | Track | Effort | Tier | Consensus | Severity | Status | Title |"
        s3_title = "## 3. Priority Ranking (Borda Count — Peer-Only vs All-Seat)"
        s3_cols = "| Rank | Claim | Peer-Only Borda | All-Seat Borda | Self-Bias Flag | Votes |"
        s4_title = "## 4. Decision Option Votes"
        h_block = "5. Blocking Items (Must Resolve Before Go)"
        h_verified = "6. Verified Consensus (Correctness & Architecture Tracks)"
        h_quick = "7. Quick Wins Track (Low-Risk, Do Not Bury in P2)"
        h_contested = "8. Remaining Contested Claims"
        h_tradeoff = "9. Trade-offs Requiring Human Decision"
        h_minority = "10. Preserved Unilateral / Minority Findings (Unexamined by Peers)"
        h_assump = "11. Explicit Assumptions & Guardrails"
        h_retracted = "12. Retracted / Factually Disproven Claims"
        s13_title = "## 13. Anti-Conformity & Deliberation Telemetry"
        s14_title = "## 14. Chair Notes"
        none_txt = "_None._"
        lbl_author = "Author"
        lbl_stmt = "Statement"
        lbl_ground = "Grounding"
        lbl_opts = "Options"
        lbl_mit = "Mitigation / Action"
        lbl_ver = "Verified by"
        lbl_chal = "Unresolved Challenges"

    lines: list[str] = [
        hdr_title,
        "",
        f"- **{lbl_room}**: `{room['id']}`",
        f"- **{lbl_mode}**: `{room['mode']}`",
        f"- **{lbl_gate}**: **{signoff_status}**",
    ]
    if threat_model:
        lines.append(f"- **{lbl_threat}**: {threat_model}")
    if non_goals:
        lines.append(f"- **{lbl_nongoals}**: {'; '.join(non_goals)}")
    if incomplete_seats:
        lines.append(
            f"- **{lbl_forced}**: {', '.join(f'`{s}`' for s in incomplete_seats)}"
        )
    if excluded_seats:
        lines.append(
            f"- **{lbl_excluded}**: {', '.join(f'`{s}`' for s in excluded_seats)}"
        )

    lines.extend(
        [
            "",
            s1_title,
            "",
            s1_cols,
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
            s2_title,
            "",
            s2_cols,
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
                s3_title,
                "",
                s3_cols,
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
        lines.extend(["", s4_title, ""])
        for cid, tally in sorted(decision_tally.items()):
            lines.append(f"### `{cid}`")
            for opt, voters in sorted(tally.items(), key=lambda x: (-len(x[1]), x[0])):
                lines.append(f"- **{opt}** ({len(voters)}): {', '.join(voters)}")
            for note_entry in decision_vote_notes.get(cid, []):
                lines.append(
                    f"  - Note ({note_entry['voter']} on **{note_entry['option']}**): "
                    f"{note_entry['note']}"
                )

    def _append_claim_block(heading: str, subset: Sequence[Mapping[str, Any]]) -> None:
        lines.extend(["", f"## {heading}", ""])
        if not subset:
            lines.append(none_txt)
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
            lines.append(f"- **{lbl_author}**: {who} (`{c['origin_phase']}`){converge_note}")
            lines.append(f"- **{lbl_stmt}**: {c['statement']}")
            refs = "; ".join(
                f"`{g['type']}[{g.get('tier', 'static')}]` `{g['ref']}`: {g['detail']}"
                for g in c["grounding"]
            )
            lines.append(f"- **{lbl_ground}**: {refs}")
            if c["options"]:
                opt_parts: list[str] = []
                for o in c["options"]:
                    marker = "**" if o.get("recommended") else ""
                    src_tag = f" [from {o['from_claim_id']}]" if o.get("from_claim_id") else ""
                    opt_parts.append(
                        f"{marker}{o['option']}{marker}{src_tag} (+{o['pros']} / -{o['cons']})"
                    )
                lines.append(f"- **{lbl_opts}**: {'; '.join(opt_parts)}")
            if c["mitigation"]:
                lines.append(f"- **{lbl_mit}**: {c['mitigation']}")
            if c["verifiers"]:
                lines.append(f"- **{lbl_ver}**: {', '.join(c['verifiers'])}")
            if c["active_challengers"]:
                lines.append(f"- **{lbl_chal}**: {', '.join(c['active_challengers'])}")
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

    _append_claim_block(h_block, blocking_p0)

    verified_main = [
        c
        for c in claims
        if c["status"] == "verified" and c["track"] in ("correctness", "architecture")
    ]
    _append_claim_block(h_verified, verified_main)
    _append_claim_block(h_quick, quick_wins)

    blocking_ids = {c["claim_id"] for c in blocking_p0}
    contested = [c for c in claims if c["status"] == "contested" and c["claim_id"] not in blocking_ids]
    _append_claim_block(h_contested, contested)
    _append_claim_block(h_tradeoff, human_tradeoffs)
    _append_claim_block(h_minority, preserved_minority)

    assumptions = [
        c
        for c in claims
        if c["kind"] == "ASSUMPTION" and c["status"] not in ("retracted", "merged")
    ]
    _append_claim_block(h_assump, assumptions)

    retracted = [c for c in claims if c["status"] == "retracted"]
    _append_claim_block(h_retracted, retracted)

    if is_zh:
        lines.extend(
            [
                "",
                s13_title,
                "",
                f"- 独立盲审收敛（合并重复项）：`{telemetry['independent_blind_merges']}`",
                f"- 有据撤回（事实证伪）：`{telemetry['grounded_retractions']}`",
                f"- 仅调整严重度/轨道而不丢弃事实：`{telemetry['refined_severity_or_track_without_dropping']}`",
                f"- 保留的少数派/单方发现：`{telemetry['preserved_minority_count']}`",
                f"- 僵局熔断升级：`{telemetry['stalemate_escalations']}`",
                f"- 过度设计 / 越界质疑：`{telemetry['over_engineering_or_scope_challenges']}`",
                f"- `live_repro` 级实证主张：`{telemetry['live_repro_verified_claims']}`",
            ]
        )
    else:
        lines.extend(
            [
                "",
                s13_title,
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
        lines.extend(["", s14_title, "", chair_notes])

    return "\n".join(lines).strip() + "\n"


def compute_model_stats(
    *,
    conn: sqlite3.Connection,
    limit_rooms: int = 200,
    min_sample_threshold: int = DEFAULT_MIN_SAMPLE_THRESHOLD,
    load_participants_fn: Callable[[sqlite3.Connection, str], dict[str, sqlite3.Row]],
    load_actions_fn: Callable[[sqlite3.Connection, str], dict[str, list[dict[str, Any]]]],
    load_merges_fn: Callable[[sqlite3.Connection, str], dict[str, list[sqlite3.Row]]],
) -> dict[str, Any]:
    """Aggregate calibrated empirical per-model review quality metrics across historical rooms."""
    clamped = max(1, min(limit_rooms, 1000))
    threshold = max(1, int(min_sample_threshold))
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
        participants = load_participants_fn(conn, rid)
        active_ids = {pid for pid, p in participants.items() if p["excluded_at"] is None}

        identity_by_pid: dict[str, tuple[str, str, str]] = {}
        for pid, p in participants.items():
            raw_model = str(p["model"] or "").strip()
            explicit_effort = str(p["reasoning_effort"] or "").strip()
            if raw_model:
                parsed_base, effort = split_model_reasoning_effort(raw_model, explicit_effort)
                base_model = normalize_model_id(parsed_base)
                raw_label = re.sub(r"\s+", " ", raw_model)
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

        actions_by_claim = load_actions_fn(conn, rid)
        merges_by_target = load_merges_fn(conn, rid)
        claim_rows = conn.execute("SELECT * FROM claims WHERE room_id = ?", (rid,)).fetchall()
        claim_by_id = {str(r["claim_id"]): r for r in claim_rows}
        merge_redirect = {
            str(r["claim_id"]): str(r["merged_into_claim_id"])
            for r in claim_rows
            if r["merged_into_claim_id"] is not None
        }
        room_max_rounds = int(room["max_claim_rounds"] or 4)

        views_by_cid: dict[str, ClaimView] = {}
        for row in claim_rows:
            cid = str(row["claim_id"])
            views_by_cid[cid] = derive_claim_view(
                claim=row,
                actions=actions_by_claim.get(cid, []),
                merged_children=merges_by_target.get(cid, []),
                active_participant_ids=active_ids,
                merge_redirect=merge_redirect,
                max_claim_rounds=room_max_rounds,
            )

        room_has_verified_high = False
        for row in claim_rows:
            cid = str(row["claim_id"])
            author_id = str(row["author_participant_id"])
            author_ident = identity_by_pid.get(author_id, (author_id, "default", author_id))
            b = _bucket(*author_ident)
            b["total_claims"] += 1

            view = views_by_cid[cid]
            b["live_repro_groundings"] += sum(
                1 for g in view.grounding if g.get("tier") == "live_repro"
            )

            merged_into = view.merged_into_claim_id
            acts = actions_by_claim.get(cid, [])

            if merged_into is not None and str(row["origin_phase"]) == "blind":
                canon_cid = resolve_merge_target(cid, merge_redirect)
                canon_row = claim_by_id.get(canon_cid)
                canon_status = views_by_cid[canon_cid].status if canon_cid in views_by_cid else None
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
                if view.corroborators and view.status != "retracted":
                    b["blind_convergence_hits"] += len(view.corroborators)
                if view.peer_reviewers:
                    b["reviewed_claims"] += 1
                    total_reviewed += 1
                    if view.status == "retracted":
                        b["retracted_claims"] += 1
                        total_retracted += 1
                    elif str(row["severity"]) != str(row["original_severity"]) or str(
                        row["track"]
                    ) != str(row["original_track"]):
                        b["refined_only_claims"] += 1

            if view.status == "verified" and str(row["severity"]) in ("P0", "P1"):
                room_has_verified_high = True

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
                    withdrawn_challenge_ids.update(open_challenges_by_actor.pop(a_actor, []))

            retracted_by_ids = {
                int(a["refuted_by_action_id"])
                for a in acts
                if str(a["action"]) == "CONCEDE"
                and str(a["actor_participant_id"]) == author_id
                and a["refuted_by_action_id"] is not None
            }
            for a in acts:
                actor_id = str(a["actor_participant_id"])
                actor_ident = identity_by_pid.get(actor_id, (actor_id, "default", actor_id))
                actor_b = _bucket(*actor_ident)
                actor_b["live_repro_groundings"] += sum(
                    1 for g in a["grounding"] if g.get("tier") == "live_repro"
                )
                if str(a["action"]) == "CHALLENGE":
                    actor_b["challenges_issued"] += 1
                    if int(a["id"]) in withdrawn_challenge_ids:
                        continue
                    if int(a["id"]) in retracted_by_ids or (
                        view.status == "retracted" and not retracted_by_ids
                    ):
                        actor_b["challenges_upheld"] += 1
                    if str(a["challenge_reason"] or "") in ("over_engineering", "out_of_scope"):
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
            issued = int(bucket["challenges_issued"])
            upheld = int(bucket["challenges_upheld"])
            effort_row: dict[str, Any] = {
                "reasoning_effort": str(bucket["reasoning_effort"]),
                "raw_models": sorted(bucket["_raw_models"]),
                "rooms_participated": len(bucket["_rooms"]),
                "sufficient_sample": rev >= threshold,
                "rejection_rate": round((ret / rev) * 100, 2) if rev > 0 else 0.0,
                "rejection_rate_ci": wilson_ci_95(ret, rev),
                "challenge_upheld_rate": round((upheld / issued) * 100, 2) if issued > 0 else None,
                "challenge_upheld_rate_ci": wilson_ci_95(upheld, issued),
            }
            for field in additive_fields:
                val = int(bucket[field])
                effort_row[field] = val
                totals[field] += val
            effort_rows.append(effort_row)

        total_rev = totals["reviewed_claims"]
        total_ret = totals["retracted_claims"]
        total_issued = totals["challenges_issued"]
        total_upheld = totals["challenges_upheld"]
        model_row: dict[str, Any] = {
            "model": base_model,
            "rooms_participated": len(model_rooms),
            "sufficient_sample": total_rev >= threshold,
            "total_claims": totals["total_claims"],
            "reviewed_claims": total_rev,
            "retracted_claims": total_ret,
            "rejection_rate": round((total_ret / total_rev) * 100, 2) if total_rev > 0 else 0.0,
            "rejection_rate_ci": wilson_ci_95(total_ret, total_rev),
            "refined_only_claims": totals["refined_only_claims"],
            "blind_convergence_hits": totals["blind_convergence_hits"],
            "live_repro_groundings": totals["live_repro_groundings"],
            "challenges_issued": total_issued,
            "challenges_upheld": total_upheld,
            "challenge_upheld_rate": (
                round((total_upheld / total_issued) * 100, 2) if total_issued > 0 else None
            ),
            "challenge_upheld_rate_ci": wilson_ci_95(total_upheld, total_issued),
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
        "min_sample_threshold": threshold,
        "total_reviewed_claims": total_reviewed,
        "total_retracted_claims": total_retracted,
        "overall_rejection_rate_pct": overall_rate,
        "models": models_out,
    }
