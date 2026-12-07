"""Domain models, validation rules, and mode rubrics for deliberation-mcp."""

from __future__ import annotations

from typing import Literal

from pydantic import BaseModel, Field, field_validator

RoomMode = Literal["design_signoff", "code_audit", "custom"]
RoomPhase = Literal["blind", "cross_exam", "finalized"]
ClaimKind = Literal["RISK", "ASSUMPTION", "DECISION"]
Severity = Literal["P0", "P1", "P2", "INFO"]
Track = Literal["correctness", "architecture", "quick_win"]
Effort = Literal["xs", "s", "m", "l"]
ClaimStatus = Literal["open", "contested", "verified", "retracted", "tradeoff"]
ActionType = Literal["CHALLENGE", "VERIFY", "CONCEDE", "REFINE", "MARK_TRADEOFF"]
GroundingType = Literal[
    "code_ref",
    "scenario_trace",
    "cmd_output",
    "quantitative",
    "constraint_ref",
]
SignoffStatus = Literal["GO", "CONDITIONAL_GO", "NO_GO"]

SEVERITY_ORDER: dict[Severity, int] = {"P0": 0, "P1": 1, "P2": 2, "INFO": 3}
TRACK_ORDER: dict[Track, int] = {"correctness": 0, "architecture": 1, "quick_win": 2}

DEFAULT_RUBRICS: dict[RoomMode, list[str]] = {
    "design_signoff": [
        "Pre-mortem: Assume this design causes a P0 outage or data corruption 3 months after launch; provide the concrete failure chain (RISK + scenario_trace).",
        "One-way Doors: Identify decisions that are costly or impossible to reverse once shipped (schemas, contracts, migrations, state machines) (DECISION / RISK).",
        "Codebase Grounding: If context_paths or a repository is available, inspect real code to verify whether design assumptions conflict with existing locks, transactions, models, or invariants (code_ref).",
        "Unstated Assumptions: Surface implicit assumptions about scale, concurrency, failure handling, or team/ops constraints (ASSUMPTION).",
        "Simpler Cut: Propose any meaningfully simpler alternative that achieves ~90% of the goal with much lower complexity, with explicit trade-offs (DECISION + options).",
    ],
    "code_audit": [
        "Correctness & Silent Failures: Look for data-integrity risks, migration drift, concurrency/lock blind spots, or silently skipped verification gates (RISK + code_ref / cmd_output, track=correctness).",
        "Complexity Hotspots & Coupling: Correlate structural complexity with high-churn areas, hidden dependency cycles, or cross-boundary contract drift (RISK + quantitative / code_ref, track=architecture).",
        "Refactor Sequencing: Distinguish high-ROI first cuts from superficial refactors (DECISION + options).",
        "Quick Wins & Daily Friction: Capture low-risk, sub-half-day wins (lint/format gates, safe file splits, high-churn AI/human context tax) in track=quick_win so they are not drowned out by P0 outages.",
        "Hidden Operational Assumptions: Surface unverified assumptions about CI, deployment topology, or runtime environments (ASSUMPTION).",
    ],
    "custom": [
        "Provide concrete, falsifiable claims backed by hard grounding (code refs, failure traces, command outputs, metrics, or explicit constraints).",
        "Explicitly separate verifiable facts/risks from unstated assumptions and value trade-offs requiring human judgment.",
    ],
}


def _strip_non_empty(value: str, field_name: str, *, min_len: int = 1) -> str:
    cleaned = value.strip()
    if len(cleaned) < min_len:
        raise ValueError(f"{field_name} must be at least {min_len} non-whitespace characters")
    return cleaned


class DeliberationError(ValueError):
    """Structured domain error raised by the deliberation engine."""

    def __init__(self, code: str, message: str) -> None:
        super().__init__(f"{code}: {message}")
        self.code = code
        self.message = message


class ParticipantSpec(BaseModel):
    """Participant declared dynamically by the calling orchestrator/agent."""

    id: str = Field(description="Unique participant identifier chosen by the caller.")
    role: str = Field(
        default="",
        description="Optional review lens or red-team focus assigned to this participant.",
    )
    model: str = Field(
        default="",
        description="Optional model label revealed only on room_finalize (e.g. claude-opus-5-5).",
    )

    @field_validator("id")
    @classmethod
    def _validate_id(cls, value: str) -> str:
        return _strip_non_empty(value, "participant.id", min_len=1)

    @field_validator("role", "model")
    @classmethod
    def _trim_optional(cls, value: str) -> str:
        return value.strip()


class Grounding(BaseModel):
    """Verifiable anchor required to prevent vague hand-waving."""

    type: GroundingType = Field(
        description=(
            "Anchor kind: code_ref (file:line), scenario_trace (step-by-step failure path), "
            "cmd_output (repro/test output), quantitative (measured count/metric), "
            "constraint_ref (explicit business/ops/architecture rule)."
        )
    )
    ref: str = Field(
        description="Concrete pointer such as 'src/foo.py:42', command name, or failure step."
    )
    detail: str = Field(description="What this anchor proves or demonstrates.")

    @field_validator("ref")
    @classmethod
    def _validate_ref(cls, value: str) -> str:
        return _strip_non_empty(value, "grounding.ref", min_len=2)

    @field_validator("detail")
    @classmethod
    def _validate_detail(cls, value: str) -> str:
        return _strip_non_empty(value, "grounding.detail", min_len=3)


class DecisionOption(BaseModel):
    """Option comparison attached to DECISION claims."""

    option: str = Field(description="Option name or short description.")
    pros: str = Field(default="", description="Concrete benefits.")
    cons: str = Field(default="", description="Concrete costs or risks.")
    recommended: bool = Field(
        default=False, description="Whether the author recommends this option."
    )

    @field_validator("option")
    @classmethod
    def _validate_option(cls, value: str) -> str:
        return _strip_non_empty(value, "option", min_len=1)

    @field_validator("pros", "cons")
    @classmethod
    def _trim_text(cls, value: str) -> str:
        return value.strip()


class ClaimInput(BaseModel):
    """Structured claim submitted during blind review or discovered during cross-exam."""

    kind: ClaimKind = Field(
        description="RISK (defect/failure mode), ASSUMPTION (unstated premise), or DECISION (key fork)."
    )
    severity: Severity = Field(description="P0 (blocking), P1 (high), P2 (medium), INFO.")
    track: Track = Field(
        default="architecture",
        description=(
            "Separate workstream so quick wins or friction items are never crushed by P0 outages: "
            "'correctness' (data integrity, security, CI/verification gates), "
            "'architecture' (structural complexity, coupling, design forks), "
            "'quick_win' (low-risk, <= half-day high-ROI improvements)."
        ),
    )
    effort: Effort = Field(
        default="m",
        description="Estimated effort: xs (<=1h), s (<=0.5d), m (1-3d), l (>3d).",
    )
    title: str = Field(description="Short, sharp headline for the claim.")
    statement: str = Field(
        description="Concrete, falsifiable claim, assumption, or recommendation."
    )
    grounding: list[Grounding] = Field(
        min_length=1,
        description="At least one verifiable anchor (code_ref, scenario_trace, cmd_output, quantitative, or constraint_ref).",
    )
    options: list[DecisionOption] = Field(
        default_factory=list,
        description="Option trade-off table (especially useful for DECISION claims).",
    )
    mitigation: str = Field(
        default="",
        description="Concrete mitigation, verification check, or recommended next action.",
    )

    @field_validator("title")
    @classmethod
    def _validate_title(cls, value: str) -> str:
        return _strip_non_empty(value, "claim.title", min_len=3)

    @field_validator("statement")
    @classmethod
    def _validate_statement(cls, value: str) -> str:
        return _strip_non_empty(value, "claim.statement", min_len=5)

    @field_validator("mitigation")
    @classmethod
    def _trim_mitigation(cls, value: str) -> str:
        return value.strip()
