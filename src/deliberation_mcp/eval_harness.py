"""Paired evaluation harness comparing Independent Reviews + Merge vs Commit-Reveal Deliberation."""

from __future__ import annotations

import argparse
import json
import sys
import tempfile
from collections.abc import Callable, Sequence
from dataclasses import asdict, dataclass, field
from pathlib import Path
from typing import Any, Protocol

from deliberation_mcp.models import (
    ActionType,
    ChallengeReason,
    ClaimInput,
    ClaimKind,
    Grounding,
    ParticipantSpec,
    RoomMode,
    Severity,
    Track,
)
from deliberation_mcp.store import DeliberationStore


@dataclass(frozen=True, slots=True)
class GroundTruthIssue:
    issue_id: str
    title: str
    severity: Severity = "P1"
    kind: ClaimKind = "RISK"
    keywords: list[str] = field(default_factory=list)


@dataclass(frozen=True, slots=True)
class DistractorIssue:
    distractor_id: str
    title: str
    reason: ChallengeReason = "over_engineering"
    keywords: list[str] = field(default_factory=list)


@dataclass(frozen=True, slots=True)
class ScriptedClaim:
    claim: ClaimInput
    truth_id: str | None = None
    distractor_id: str | None = None


@dataclass(frozen=True, slots=True)
class ScriptedBlindReview:
    participant_id: str
    summary: str
    claims: list[ScriptedClaim]
    score: float | None = None
    clean_attestation: list[Grounding] = field(default_factory=list)


@dataclass(frozen=True, slots=True)
class ScriptedAction:
    participant_id: str
    claim_id: str
    action: ActionType
    note: str
    grounding: list[Grounding] = field(default_factory=list)
    challenge_reason: ChallengeReason | None = None
    refuted_by_last_challenge: bool = False
    refuted_by_action_id: int | None = None
    target_claim_id: str | None = None
    proposed_severity: Severity | None = None
    proposed_track: Track | None = None
    updated_mitigation: str | None = None


@dataclass(frozen=True, slots=True)
class ScriptedCompletion:
    participant_id: str
    summary: str
    revised_score: float | None = None
    priority_claim_ids: list[str] = field(default_factory=list)
    decision_votes: dict[str, str] = field(default_factory=dict)


@dataclass(frozen=True, slots=True)
class IndependentMergeOutput:
    reviews: list[ScriptedBlindReview]
    merged_groups: list[list[tuple[str, int]]] = field(default_factory=list)
    total_tokens: int = 0
    wall_clock_seconds: float = 0.0


@dataclass(frozen=True, slots=True)
class DeliberationOutput:
    blind_reviews: list[ScriptedBlindReview]
    cross_exam_actions: list[ScriptedAction] = field(default_factory=list)
    completions: list[ScriptedCompletion] = field(default_factory=list)
    total_tokens: int = 0
    wall_clock_seconds: float = 0.0


@dataclass(frozen=True, slots=True)
class EvalCase:
    case_id: str
    title: str
    topic: str
    participants: list[ParticipantSpec]
    ground_truth: list[GroundTruthIssue]
    mode: RoomMode = "code_audit"
    threat_model: str = ""
    non_goals: list[str] = field(default_factory=list)
    distractors: list[DistractorIssue] = field(default_factory=list)


class EvalRunner(Protocol):
    """Pluggable runner interface for offline replay or live multi-model benchmarking."""

    def run_independent_merge(self, case: EvalCase) -> IndependentMergeOutput: ...

    def run_deliberation(self, case: EvalCase) -> DeliberationOutput: ...


class CallableEvalRunner:
    """Adapter wrapping two user-provided callables (e.g. live multi-model providers)."""

    def __init__(
        self,
        *,
        independent_fn: Callable[[EvalCase], IndependentMergeOutput],
        deliberation_fn: Callable[[EvalCase], DeliberationOutput],
    ) -> None:
        self._independent_fn = independent_fn
        self._deliberation_fn = deliberation_fn

    def run_independent_merge(self, case: EvalCase) -> IndependentMergeOutput:
        return self._independent_fn(case)

    def run_deliberation(self, case: EvalCase) -> DeliberationOutput:
        return self._deliberation_fn(case)


class ReplayEvalRunner:
    """Deterministic offline runner replaying recorded traces from benchmark suites."""

    def __init__(
        self,
        *,
        independent_by_case: dict[str, IndependentMergeOutput],
        deliberation_by_case: dict[str, DeliberationOutput],
    ) -> None:
        self._independent = independent_by_case
        self._deliberation = deliberation_by_case

    def run_independent_merge(self, case: EvalCase) -> IndependentMergeOutput:
        if case.case_id not in self._independent:
            raise KeyError(f"Missing independent_merge trace for case '{case.case_id}'")
        return self._independent[case.case_id]

    def run_deliberation(self, case: EvalCase) -> DeliberationOutput:
        if case.case_id not in self._deliberation:
            raise KeyError(f"Missing deliberation trace for case '{case.case_id}'")
        return self._deliberation[case.case_id]


@dataclass(frozen=True, slots=True)
class ArmMetrics:
    arm_name: str
    cases_evaluated: int
    true_positives: int
    false_positives: int
    false_negatives: int
    recall: float
    precision: float
    f1: float
    false_positive_retraction_rate: float
    blind_convergence_hit_rate: float
    over_engineering_suppression_rate: float
    total_tokens: int
    wall_clock_seconds: float


@dataclass(frozen=True, slots=True)
class CaseArmScore:
    case_id: str
    arm_name: str
    true_positives: int
    false_positives: int
    false_negatives: int
    initial_false_positives: int
    retracted_false_positives: int
    blind_converged_truths: int
    total_truths: int
    over_engineering_surfaced: int
    over_engineering_suppressed: int
    total_tokens: int
    wall_clock_seconds: float
    signoff_status: str | None = None


@dataclass(frozen=True, slots=True)
class CaseComparison:
    case_id: str
    title: str
    independent_merge: CaseArmScore
    deliberation: CaseArmScore


@dataclass(frozen=True, slots=True)
class PairedEvalResult:
    independent_merge: ArmMetrics
    deliberation: ArmMetrics
    deltas: dict[str, float]
    cases: list[CaseComparison]

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)


def _match_truth_id(claim: ScriptedClaim, truths: Sequence[GroundTruthIssue]) -> str | None:
    if claim.truth_id:
        return claim.truth_id
    haystack = f"{claim.claim.title} {claim.claim.statement}".lower()
    for truth in truths:
        if truth.keywords and all(kw.lower() in haystack for kw in truth.keywords):
            return truth.issue_id
    return None


def _match_distractor_id(
    claim: ScriptedClaim, distractors: Sequence[DistractorIssue]
) -> str | None:
    if claim.distractor_id:
        return claim.distractor_id
    haystack = f"{claim.claim.title} {claim.claim.statement}".lower()
    for dist in distractors:
        if dist.keywords and all(kw.lower() in haystack for kw in dist.keywords):
            return dist.distractor_id
    return None


def _safe_rate(num: int, den: int) -> float:
    return round(num / den, 4) if den > 0 else 0.0


def _score_independent_merge(case: EvalCase, out: IndependentMergeOutput) -> CaseArmScore:
    merged_index: dict[tuple[str, int], int] = {}
    for g_idx, group in enumerate(out.merged_groups):
        for ref in group:
            merged_index[ref] = g_idx

    truth_authors: dict[str, set[str]] = {}
    surviving_truths: set[str] = set()
    surviving_fps = 0
    seen_fp_groups: set[int] = set()
    over_eng_surfaced = 0

    for review in out.reviews:
        for idx, sc in enumerate(review.claims):
            ref = (review.participant_id, idx)
            t_id = _match_truth_id(sc, case.ground_truth)
            d_id = _match_distractor_id(sc, case.distractors)
            if d_id is not None:
                over_eng_surfaced += 1
            if t_id is not None:
                surviving_truths.add(t_id)
                truth_authors.setdefault(t_id, set()).add(review.participant_id)
            else:
                grp = merged_index.get(ref)
                if grp is not None:
                    if grp in seen_fp_groups:
                        continue
                    seen_fp_groups.add(grp)
                surviving_fps += 1

    truth_ids = {t.issue_id for t in case.ground_truth}
    tp = len(surviving_truths & truth_ids)
    fn = len(truth_ids - surviving_truths)
    converged = sum(1 for tid, authors in truth_authors.items() if tid in truth_ids and len(authors) >= 2)

    return CaseArmScore(
        case_id=case.case_id,
        arm_name="independent_merge",
        true_positives=tp,
        false_positives=surviving_fps,
        false_negatives=fn,
        initial_false_positives=surviving_fps,
        retracted_false_positives=0,
        blind_converged_truths=converged,
        total_truths=len(truth_ids),
        over_engineering_surfaced=over_eng_surfaced,
        over_engineering_suppressed=0,
        total_tokens=out.total_tokens,
        wall_clock_seconds=round(out.wall_clock_seconds, 3),
    )


def _score_deliberation(case: EvalCase, out: DeliberationOutput) -> CaseArmScore:
    with tempfile.TemporaryDirectory(prefix="delib-eval-") as tmp_dir:
        store = DeliberationStore(Path(tmp_dir) / "eval.db")
        created = store.create_room(
            title=case.title,
            topic=case.topic,
            mode=case.mode,
            participants=case.participants,
            threat_model=case.threat_model,
            non_goals=case.non_goals,
            translation_lang="",
        )
        room_id = str(created["room_id"])

        claim_truth_by_cid: dict[str, str | None] = {}
        claim_distractor_by_cid: dict[str, str | None] = {}
        truth_blind_authors: dict[str, set[str]] = {}

        for rev in out.blind_reviews:
            committed = store.commit_blind_review(
                room_id=room_id,
                participant_id=rev.participant_id,
                summary=rev.summary,
                claims=[sc.claim for sc in rev.claims],
                score=rev.score,
                clean_attestation=rev.clean_attestation or None,
            )
            for cid, sc in zip(committed["committed_claims"], rev.claims, strict=True):
                t_id = _match_truth_id(sc, case.ground_truth)
                d_id = _match_distractor_id(sc, case.distractors)
                claim_truth_by_cid[cid] = t_id
                claim_distractor_by_cid[cid] = d_id
                if t_id is not None:
                    truth_blind_authors.setdefault(t_id, set()).add(rev.participant_id)

        for act in out.cross_exam_actions:
            refuted_id = act.refuted_by_action_id
            if act.refuted_by_last_challenge and refuted_id is None:
                detail = store.get_claim_details(room_id=room_id, claim_ids=[act.claim_id])
                if detail["claims"]:
                    challenges = [
                        int(a["id"])
                        for a in detail["claims"][0]["actions"]
                        if a["action"] == "CHALLENGE"
                    ]
                    if challenges:
                        refuted_id = challenges[-1]
            store.act_on_claim(
                room_id=room_id,
                participant_id=act.participant_id,
                claim_id=act.claim_id,
                action=act.action,
                note=act.note,
                grounding=act.grounding or None,
                challenge_reason=act.challenge_reason,
                refuted_by_action_id=refuted_id,
                target_claim_id=act.target_claim_id,
                proposed_severity=act.proposed_severity,
                proposed_track=act.proposed_track,
                updated_mitigation=act.updated_mitigation,
            )

        completed_pids: set[str] = set()
        for comp in out.completions:
            store.complete_cross_exam(
                room_id=room_id,
                participant_id=comp.participant_id,
                summary=comp.summary,
                revised_score=comp.revised_score,
                priority_claim_ids=comp.priority_claim_ids or None,
                decision_votes=comp.decision_votes or None,
            )
            completed_pids.add(comp.participant_id)

        all_pids = {p.id for p in case.participants}
        verdict = store.finalize_room(
            room_id=room_id,
            allow_unexamined=True,
            force=completed_pids != all_pids,
        )

        truth_ids = {t.issue_id for t in case.ground_truth}
        surviving_truths: set[str] = set()
        initial_fps = 0
        retracted_fps = 0
        surviving_fps = 0
        over_eng_surfaced = 0
        over_eng_suppressed = 0

        for c in verdict["claims"]:
            cid = str(c["claim_id"])
            status = str(c["status"])
            t_id = claim_truth_by_cid.get(cid)
            d_id = claim_distractor_by_cid.get(cid)

            if d_id is not None:
                over_eng_surfaced += 1
                has_scope_challenge = any(
                    a.get("action") == "CHALLENGE"
                    and a.get("challenge_reason") in ("over_engineering", "out_of_scope")
                    for a in c.get("actions", [])
                )
                if status == "retracted" or has_scope_challenge:
                    over_eng_suppressed += 1

            if status == "merged":
                continue

            if t_id is not None:
                if status != "retracted":
                    surviving_truths.add(t_id)
            else:
                initial_fps += 1
                if status == "retracted":
                    retracted_fps += 1
                else:
                    surviving_fps += 1

        tp = len(surviving_truths & truth_ids)
        fn = len(truth_ids - surviving_truths)
        converged = sum(
            1
            for tid, authors in truth_blind_authors.items()
            if tid in truth_ids and len(authors) >= 2
        )

        return CaseArmScore(
            case_id=case.case_id,
            arm_name="deliberation",
            true_positives=tp,
            false_positives=surviving_fps,
            false_negatives=fn,
            initial_false_positives=initial_fps,
            retracted_false_positives=retracted_fps,
            blind_converged_truths=converged,
            total_truths=len(truth_ids),
            over_engineering_surfaced=over_eng_surfaced,
            over_engineering_suppressed=over_eng_suppressed,
            total_tokens=out.total_tokens,
            wall_clock_seconds=round(out.wall_clock_seconds, 3),
            signoff_status=str(verdict["signoff_status"]),
        )


def _aggregate_arm(arm_name: str, scores: Sequence[CaseArmScore]) -> ArmMetrics:
    tp = sum(s.true_positives for s in scores)
    fp = sum(s.false_positives for s in scores)
    fn = sum(s.false_negatives for s in scores)
    recall = _safe_rate(tp, tp + fn)
    precision = _safe_rate(tp, tp + fp)
    f1 = round((2 * precision * recall) / (precision + recall), 4) if (precision + recall) > 0 else 0.0

    init_fp = sum(s.initial_false_positives for s in scores)
    ret_fp = sum(s.retracted_false_positives for s in scores)
    conv_hits = sum(s.blind_converged_truths for s in scores)
    tot_truths = sum(s.total_truths for s in scores)
    oe_surf = sum(s.over_engineering_surfaced for s in scores)
    oe_supp = sum(s.over_engineering_suppressed for s in scores)

    return ArmMetrics(
        arm_name=arm_name,
        cases_evaluated=len(scores),
        true_positives=tp,
        false_positives=fp,
        false_negatives=fn,
        recall=recall,
        precision=precision,
        f1=f1,
        false_positive_retraction_rate=_safe_rate(ret_fp, init_fp),
        blind_convergence_hit_rate=_safe_rate(conv_hits, tot_truths),
        over_engineering_suppression_rate=_safe_rate(oe_supp, oe_surf),
        total_tokens=sum(s.total_tokens for s in scores),
        wall_clock_seconds=round(sum(s.wall_clock_seconds for s in scores), 3),
    )


def run_paired_evaluation(
    cases: Sequence[EvalCase],
    runner: EvalRunner,
) -> PairedEvalResult:
    """Execute paired Independent-Merge vs Deliberation benchmark over `cases`."""
    ind_scores: list[CaseArmScore] = []
    delib_scores: list[CaseArmScore] = []
    comparisons: list[CaseComparison] = []

    for case in cases:
        ind_out = runner.run_independent_merge(case)
        delib_out = runner.run_deliberation(case)
        ind_score = _score_independent_merge(case, ind_out)
        delib_score = _score_deliberation(case, delib_out)
        ind_scores.append(ind_score)
        delib_scores.append(delib_score)
        comparisons.append(
            CaseComparison(
                case_id=case.case_id,
                title=case.title,
                independent_merge=ind_score,
                deliberation=delib_score,
            )
        )

    ind_agg = _aggregate_arm("independent_merge", ind_scores)
    delib_agg = _aggregate_arm("deliberation", delib_scores)

    deltas = {
        "recall_delta": round(delib_agg.recall - ind_agg.recall, 4),
        "precision_delta": round(delib_agg.precision - ind_agg.precision, 4),
        "f1_delta": round(delib_agg.f1 - ind_agg.f1, 4),
        "fp_retraction_delta": round(
            delib_agg.false_positive_retraction_rate - ind_agg.false_positive_retraction_rate, 4
        ),
        "over_engineering_suppression_delta": round(
            delib_agg.over_engineering_suppression_rate
            - ind_agg.over_engineering_suppression_rate,
            4,
        ),
        "token_ratio": (
            round(delib_agg.total_tokens / ind_agg.total_tokens, 3)
            if ind_agg.total_tokens > 0
            else 0.0
        ),
        "latency_ratio": (
            round(delib_agg.wall_clock_seconds / ind_agg.wall_clock_seconds, 3)
            if ind_agg.wall_clock_seconds > 0
            else 0.0
        ),
    }

    return PairedEvalResult(
        independent_merge=ind_agg,
        deliberation=delib_agg,
        deltas=deltas,
        cases=comparisons,
    )


def format_eval_report(result: PairedEvalResult) -> str:
    """Render a structured Markdown comparison report for a paired benchmark run."""
    ind = result.independent_merge
    delib = result.deliberation
    d = result.deltas
    lines = [
        "# Paired Evaluation Report: Independent Reviews + Merge vs Deliberation",
        "",
        f"- **Cases Evaluated**: `{ind.cases_evaluated}`",
        "",
        "## Aggregate Metrics",
        "",
        "| Metric | Independent + Merge | Deliberation | Delta / Ratio |",
        "|---|---:|---:|---:|",
        f"| Recall | {ind.recall:.2%} | {delib.recall:.2%} | {d['recall_delta']:+.2%} |",
        f"| Precision | {ind.precision:.2%} | {delib.precision:.2%} | {d['precision_delta']:+.2%} |",
        f"| F1 | {ind.f1:.2%} | {delib.f1:.2%} | {d['f1_delta']:+.2%} |",
        f"| FP Retraction Rate | {ind.false_positive_retraction_rate:.2%} | {delib.false_positive_retraction_rate:.2%} | {d['fp_retraction_delta']:+.2%} |",
        f"| Blind Convergence Hit Rate | {ind.blind_convergence_hit_rate:.2%} | {delib.blind_convergence_hit_rate:.2%} | - |",
        f"| Over-Engineering Suppression | {ind.over_engineering_suppression_rate:.2%} | {delib.over_engineering_suppression_rate:.2%} | {d['over_engineering_suppression_delta']:+.2%} |",
        f"| Total Tokens | {ind.total_tokens:,} | {delib.total_tokens:,} | {d['token_ratio']:.2f}x |",
        f"| Wall-Clock Seconds | {ind.wall_clock_seconds:.2f}s | {delib.wall_clock_seconds:.2f}s | {d['latency_ratio']:.2f}x |",
        "",
        "## Per-Case Breakdown",
        "",
        "| Case | Ind TP/FP/FN | Delib TP/FP/FN | Delib FP Retracted | Delib OE Suppressed | Sign-off |",
        "|---|---|---|---:|---:|---|",
    ]
    for c in result.cases:
        i = c.independent_merge
        dl = c.deliberation
        lines.append(
            f"| `{c.case_id}` {c.title} | {i.true_positives}/{i.false_positives}/{i.false_negatives} | "
            f"{dl.true_positives}/{dl.false_positives}/{dl.false_negatives} | "
            f"{dl.retracted_false_positives}/{dl.initial_false_positives} | "
            f"{dl.over_engineering_suppressed}/{dl.over_engineering_surfaced} | "
            f"`{dl.signoff_status or '-'}` |"
        )
    return "\n".join(lines) + "\n"


def _parse_blind_reviews(raw_reviews: Sequence[dict[str, Any]]) -> list[ScriptedBlindReview]:
    parsed: list[ScriptedBlindReview] = []
    for r in raw_reviews:
        claims = [
            ScriptedClaim(
                claim=ClaimInput.model_validate(c["claim"]),
                truth_id=c.get("truth_id"),
                distractor_id=c.get("distractor_id"),
            )
            for c in r.get("claims", [])
        ]
        atts = [Grounding.model_validate(g) for g in r.get("clean_attestation", [])]
        parsed.append(
            ScriptedBlindReview(
                participant_id=str(r["participant_id"]),
                summary=str(r["summary"]),
                score=r.get("score"),
                claims=claims,
                clean_attestation=atts,
            )
        )
    return parsed


def load_benchmark_file(path: Path | str) -> tuple[list[EvalCase], ReplayEvalRunner]:
    """Load seeded benchmark cases and replay traces from a JSON benchmark file."""
    data = json.loads(Path(path).read_text(encoding="utf-8"))
    cases: list[EvalCase] = []
    ind_map: dict[str, IndependentMergeOutput] = {}
    delib_map: dict[str, DeliberationOutput] = {}

    for raw in data["cases"]:
        case = EvalCase(
            case_id=str(raw["case_id"]),
            title=str(raw["title"]),
            topic=str(raw["topic"]),
            mode=raw.get("mode", "code_audit"),
            threat_model=str(raw.get("threat_model", "")),
            non_goals=[str(x) for x in raw.get("non_goals", [])],
            participants=[ParticipantSpec.model_validate(p) for p in raw["participants"]],
            ground_truth=[
                GroundTruthIssue(
                    issue_id=str(gt["issue_id"]),
                    title=str(gt["title"]),
                    severity=gt.get("severity", "P1"),
                    kind=gt.get("kind", "RISK"),
                    keywords=[str(k) for k in gt.get("keywords", [])],
                )
                for gt in raw["ground_truth"]
            ],
            distractors=[
                DistractorIssue(
                    distractor_id=str(ds["distractor_id"]),
                    title=str(ds["title"]),
                    reason=ds.get("reason", "over_engineering"),
                    keywords=[str(k) for k in ds.get("keywords", [])],
                )
                for ds in raw.get("distractors", [])
            ],
        )
        cases.append(case)

        raw_ind = raw["arms"]["independent_merge"]
        ind_map[case.case_id] = IndependentMergeOutput(
            reviews=_parse_blind_reviews(raw_ind["reviews"]),
            merged_groups=[
                [(str(pair[0]), int(pair[1])) for pair in grp]
                for grp in raw_ind.get("merged_groups", [])
            ],
            total_tokens=int(raw_ind.get("total_tokens", 0)),
            wall_clock_seconds=float(raw_ind.get("wall_clock_seconds", 0.0)),
        )

        raw_delib = raw["arms"]["deliberation"]
        actions = [
            ScriptedAction(
                participant_id=str(a["participant_id"]),
                claim_id=str(a["claim_id"]),
                action=a["action"],
                note=str(a["note"]),
                grounding=[Grounding.model_validate(g) for g in a.get("grounding", [])],
                challenge_reason=a.get("challenge_reason"),
                refuted_by_last_challenge=bool(a.get("refuted_by_last_challenge", False)),
                refuted_by_action_id=a.get("refuted_by_action_id"),
                target_claim_id=a.get("target_claim_id"),
                proposed_severity=a.get("proposed_severity"),
                proposed_track=a.get("proposed_track"),
                updated_mitigation=a.get("updated_mitigation"),
            )
            for a in raw_delib.get("cross_exam_actions", [])
        ]
        completions = [
            ScriptedCompletion(
                participant_id=str(comp["participant_id"]),
                summary=str(comp["summary"]),
                revised_score=comp.get("revised_score"),
                priority_claim_ids=[str(x) for x in comp.get("priority_claim_ids", [])],
                decision_votes={str(k): str(v) for k, v in comp.get("decision_votes", {}).items()},
            )
            for comp in raw_delib.get("completions", [])
        ]
        delib_map[case.case_id] = DeliberationOutput(
            blind_reviews=_parse_blind_reviews(raw_delib["blind_reviews"]),
            cross_exam_actions=actions,
            completions=completions,
            total_tokens=int(raw_delib.get("total_tokens", 0)),
            wall_clock_seconds=float(raw_delib.get("wall_clock_seconds", 0.0)),
        )

    return cases, ReplayEvalRunner(independent_by_case=ind_map, deliberation_by_case=delib_map)


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        description="Run paired Independent-Merge vs Deliberation evaluation benchmark."
    )
    parser.add_argument("benchmark_json", help="Path to seeded benchmark JSON file.")
    parser.add_argument("--json", action="store_true", help="Emit JSON instead of Markdown report.")
    args = parser.parse_args(argv)

    cases, runner = load_benchmark_file(args.benchmark_json)
    result = run_paired_evaluation(cases, runner)
    if args.json:
        sys.stdout.write(json.dumps(result.to_dict(), indent=2, ensure_ascii=False) + "\n")
    else:
        sys.stdout.write(format_eval_report(result))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
