"""Offline deterministic CI tests for the paired evaluation harness (C9 / C18)."""

from __future__ import annotations

import json
from pathlib import Path

from deliberation_mcp.eval_harness import (
    CallableEvalRunner,
    format_eval_report,
    load_benchmark_file,
    main,
    run_paired_evaluation,
)

SAMPLE_BENCHMARK = Path(__file__).resolve().parent.parent / "evals" / "sample_benchmark.json"


def test_paired_eval_harness_sample_benchmark() -> None:
    cases, runner = load_benchmark_file(SAMPLE_BENCHMARK)
    assert len(cases) == 2

    result = run_paired_evaluation(cases, runner)
    ind = result.independent_merge
    delib = result.deliberation

    assert ind.cases_evaluated == 2
    assert delib.cases_evaluated == 2

    # Independent merge catches all 3 truths (recall=1.0) but leaves 3 false positives (precision=0.5)
    assert ind.true_positives == 3
    assert ind.false_positives == 3
    assert ind.false_negatives == 0
    assert ind.recall == 1.0
    assert ind.precision == 0.5
    assert ind.false_positive_retraction_rate == 0.0
    assert ind.over_engineering_suppression_rate == 0.0

    # Deliberation preserves 100% recall while retracting all 3 FPs & suppressing both distractors
    assert delib.true_positives == 3
    assert delib.false_positives == 0
    assert delib.false_negatives == 0
    assert delib.recall == 1.0
    assert delib.precision == 1.0
    assert delib.f1 == 1.0
    assert delib.false_positive_retraction_rate == 1.0
    assert delib.over_engineering_suppression_rate == 1.0
    assert delib.blind_convergence_hit_rate == round(1 / 3, 4)

    assert result.deltas["precision_delta"] == 0.5
    assert result.deltas["f1_delta"] > 0.3
    assert result.deltas["token_ratio"] > 1.0
    assert result.deltas["latency_ratio"] > 1.0

    report = format_eval_report(result)
    assert "Paired Evaluation Report" in report
    assert "Over-Engineering Suppression" in report
    assert "cache-invalidation-01" in report
    assert "sqlite-wal-init-02" in report


def test_eval_harness_callable_runner_and_cli(capsys) -> None:
    cases, replay = load_benchmark_file(SAMPLE_BENCHMARK)
    pluggable = CallableEvalRunner(
        independent_fn=replay.run_independent_merge,
        deliberation_fn=replay.run_deliberation,
    )
    res = run_paired_evaluation(cases, pluggable)
    assert res.deliberation.f1 == 1.0

    exit_code = main([str(SAMPLE_BENCHMARK), "--json"])
    assert exit_code == 0
    captured = capsys.readouterr()
    parsed = json.loads(captured.out)
    assert parsed["deliberation"]["precision"] == 1.0
    assert len(parsed["cases"]) == 2
