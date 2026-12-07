"""Domain models, validation rules, stances, evidence tiers, and mode rubrics."""

from __future__ import annotations

from typing import Any, Literal

from pydantic import BaseModel, Field, field_validator

RoomMode = Literal["design_signoff", "code_audit", "custom"]
RoomPhase = Literal["blind", "cross_exam", "finalized"]
Stance = Literal["neutral", "skeptic", "advocate", "red_team"]
ClaimKind = Literal["RISK", "ASSUMPTION", "DECISION"]
Severity = Literal["P0", "P1", "P2", "INFO"]
Track = Literal["correctness", "architecture", "quick_win"]
Effort = Literal["xs", "s", "m", "l"]
ClaimStatus = Literal["open", "contested", "verified", "retracted", "tradeoff", "merged"]
ActionType = Literal[
    "CHALLENGE",
    "VERIFY",
    "CONCEDE",
    "REFINE",
    "MARK_TRADEOFF",
    "MERGE_INTO",
]
ChallengeReason = Literal["factual_error", "over_engineering", "out_of_scope"]
VerificationTier = Literal["static", "mock_test", "live_repro"]
ConsensusTier = Literal["unanimous", "majority", "minority"]
GroundingType = Literal[
    "code_ref",
    "scenario_trace",
    "cmd_output",
    "quantitative",
    "constraint_ref",
]
SignoffStatus = Literal["GO", "CONDITIONAL_GO", "NO_GO"]
TranslationEntityType = Literal["room", "claim", "action", "verdict"]

SEVERITY_ORDER: dict[Severity, int] = {"P0": 0, "P1": 1, "P2": 2, "INFO": 3}
TRACK_ORDER: dict[Track, int] = {"correctness": 0, "architecture": 1, "quick_win": 2}
TIER_RANK: dict[VerificationTier, int] = {"static": 0, "mock_test": 1, "live_repro": 2}

STANCE_GUIDANCE: dict[Stance, str] = {
    "neutral": "Evaluate objectively based purely on verifiable evidence and explicit trade-offs.",
    "skeptic": (
        "Assigned stance: SKEPTIC. Actively hunt for weakest assumptions, silent failure modes, "
        "missing edge cases, and over-optimistic claims. Stay strictly within the stated threat "
        "model and non-goals — never rubber-stamp without verification."
    ),
    "red_team": (
        "Assigned stance: RED TEAM. Try to break the design or implementation adversarially: "
        "data corruption, race conditions, security boundaries, rollback/migration traps, and "
        "operational failure cascades — while respecting stated threat_model and non_goals."
    ),
    "advocate": (
        "Assigned stance: ADVOCATE / SIMPLIFIER. Stress-test whether objections are overstated or "
        "over-engineered (use CHALLENGE with challenge_reason='over_engineering' when warranted), "
        "defend pragmatic trade-offs, and propose simpler cuts achieving ~90% of the goal."
    ),
}

DEFAULT_RUBRICS: dict[RoomMode, list[str]] = {
    "design_signoff": [
        "Pre-mortem: Assume this design causes a P0 outage or data corruption 3 months after launch; provide the concrete failure chain (RISK + scenario_trace).",
        "One-way Doors: Identify decisions that are costly or impossible to reverse once shipped (schemas, contracts, migrations, state machines) (DECISION / RISK).",
        "Codebase Grounding: If context_paths or a repository is available, inspect real code to verify whether design assumptions conflict with existing locks, transactions, models, or invariants (code_ref).",
        "Unstated Assumptions: Surface implicit assumptions about scale, concurrency, failure handling, or team/ops constraints (ASSUMPTION).",
        "Simpler Cut & Anti-Overengineering: Propose any meaningfully simpler alternative that achieves ~90% of the goal with much lower complexity, and flag defensive bloat outside the threat model.",
    ],
    "code_audit": [
        "Correctness & Silent Failures: Look for data-integrity risks, migration drift, concurrency/lock blind spots, or silently skipped verification gates (RISK + code_ref / cmd_output, track=correctness; mark grounding tier='live_repro' when actually executed against real services).",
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
        description="Optional domain lens assigned to this participant (e.g. 'DB & migrations').",
    )
    stance: Stance = Field(
        default="neutral",
        description=(
            "Optional adversarial stance assigned dynamically by the orchestrator to ensure "
            "heterogeneous reasoning: 'neutral', 'skeptic', 'red_team', or 'advocate'."
        ),
    )
    model: str = Field(
        default="",
        description="Optional model label revealed only on room_finalize (e.g. claude-opus-5-5).",
    )
    reasoning_effort: str = Field(
        default="",
        description=(
            "Optional thinking/reasoning intensity label revealed on room_finalize "
            "(e.g. 'low', 'medium', 'high', 'xhigh', 'max')."
        ),
    )

    @field_validator("id")
    @classmethod
    def _validate_id(cls, value: str) -> str:
        return _strip_non_empty(value, "participant.id", min_len=1)

    @field_validator("role", "model", "reasoning_effort")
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
    tier: VerificationTier = Field(
        default="static",
        description=(
            "Evidence hardness tier: 'static' (code reading / reasoning), "
            "'mock_test' (SQLite / fakes / deterministic unit tests), or "
            "'live_repro' (real PG / browser / live service execution or repro script)."
        ),
    )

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
    confidence: float = Field(
        default=0.8,
        ge=0.0,
        le=1.0,
        description="Author's calibrated certainty in [0.0, 1.0] (e.g. 0.95 reproduced vs 0.5 hypothesis).",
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


class DecisionVoteInput(BaseModel):
    """Structured vote for a DECISION claim separating canonical option choice from rationale note."""

    option: str = Field(description="Chosen option label.")
    note: str = Field(
        default="",
        description="Optional rationale or caveat stored separately so identical votes never fragment.",
    )

    @field_validator("option")
    @classmethod
    def _validate_option(cls, value: str) -> str:
        return _strip_non_empty(value, "decision_vote.option", min_len=1)

    @field_validator("note")
    @classmethod
    def _trim_note(cls, value: str) -> str:
        return value.strip()


class BatchActionInput(BaseModel):
    """Single cross-examination action entry used by `room_act_batch`."""

    claim_id: str = Field(description="Target claim ID (e.g. 'C1').")
    action: ActionType = Field(
        description="CHALLENGE, VERIFY, CONCEDE, REFINE, MARK_TRADEOFF, or MERGE_INTO."
    )
    note: str = Field(description="Concise rationale for this action.")
    grounding: list[Grounding] = Field(
        default_factory=list,
        description="Required for CHALLENGE and VERIFY; optional for CONCEDE with refuted_by_action_id.",
    )
    challenge_reason: ChallengeReason | None = Field(
        default=None,
        description=(
            "For CHALLENGE: classify dispute as 'factual_error' (default), "
            "'over_engineering' (defensive bloat / nitpicking), or 'out_of_scope' (violates non_goals)."
        ),
    )
    refuted_by_action_id: int | None = Field(
        default=None,
        description="For author CONCEDE: ID of the peer CHALLENGE action that disproved the claim.",
    )
    target_claim_id: str | None = Field(
        default=None,
        description="Required for MERGE_INTO: canonical claim ID this duplicate claim merges into.",
    )
    confidence: float | None = Field(
        default=None,
        ge=0.0,
        le=1.0,
        description="Optional calibrated certainty in [0.0, 1.0] for this action.",
    )
    proposed_severity: Severity | None = Field(
        default=None,
        description="Optional updated severity (applied when author executes REFINE).",
    )
    proposed_track: Track | None = Field(
        default=None,
        description="Optional updated track (applied when author executes REFINE).",
    )
    updated_mitigation: str | None = Field(
        default=None,
        description="Optional updated mitigation (applied when author executes REFINE).",
    )
    added_options: list[DecisionOption] = Field(
        default_factory=list,
        description="Optional new or updated options for a DECISION claim (applied when author executes REFINE).",
    )
    idempotency_key: str | None = Field(
        default=None,
        description="Optional client-chosen key making retries of this action idempotent.",
    )


class TranslationItemInput(BaseModel):
    """Translated field overlay pushed by an external side-channel translator sub-agent."""

    entity_type: TranslationEntityType = Field(
        description="Target entity type: 'room', 'claim', 'action', or 'verdict'."
    )
    entity_id: str = Field(
        description="Target entity ID (room_id for 'room', claim_id for 'claim', action id string for 'action', or 'final' for 'verdict')."
    )
    source_hash: str = Field(
        default="",
        description="Optional source_hash returned by room_translation_pull; stale pushes are safely skipped.",
    )
    fields: dict[str, Any] = Field(
        description="Translated fields dict matching the keys returned in room_translation_pull."
    )

    @field_validator("entity_id")
    @classmethod
    def _validate_entity_id(cls, value: str) -> str:
        return _strip_non_empty(value, "translation.entity_id", min_len=1)

    @field_validator("source_hash")
    @classmethod
    def _trim_source_hash(cls, value: str) -> str:
        return value.strip()
