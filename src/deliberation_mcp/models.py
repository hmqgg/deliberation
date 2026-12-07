"""Domain models, validation rules, stances, evidence tiers, and mode rubrics."""

from __future__ import annotations

from collections.abc import Sequence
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
BoardDetailLevel = Literal["compact", "full"]
GroundingType = Literal[
    "code_ref",
    "scenario_trace",
    "cmd_output",
    "test_output",
    "quantitative",
    "repro",
    "runtime_trace",
    "log",
    "benchmark",
    "api_response",
    "constraint_ref",
    "doc_ref",
    "spec_ref",
    "design_doc",
    "architecture_ref",
]
SignoffStatus = Literal["GO", "CONDITIONAL_GO", "NO_GO"]
HumanDecision = Literal["adopt", "modify", "defer", "reject"]
VALID_HUMAN_DECISIONS: frozenset[str] = frozenset({"adopt", "modify", "defer", "reject"})
TranslationEntityType = Literal["room", "claim", "action", "verdict"]

SEVERITY_ORDER: dict[Severity, int] = {"P0": 0, "P1": 1, "P2": 2, "INFO": 3}
TRACK_ORDER: dict[Track, int] = {"correctness": 0, "architecture": 1, "quick_win": 2}
TIER_RANK: dict[VerificationTier, int] = {"static": 0, "mock_test": 1, "live_repro": 2}

STATIC_ONLY_GROUNDING_TYPES: frozenset[str] = frozenset(
    {
        "code_ref",
        "constraint_ref",
        "doc_ref",
        "spec_ref",
        "design_doc",
        "architecture_ref",
    }
)
EMPIRICAL_GROUNDING_TYPES: tuple[str, ...] = (
    "cmd_output",
    "test_output",
    "quantitative",
    "repro",
    "runtime_trace",
    "log",
    "benchmark",
    "api_response",
)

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


def validate_grounding_tiers(anchors: Sequence[Grounding]) -> None:
    """Enforce honest evidence tiers: purely static refs cannot claim mock_test/live_repro."""
    empirical_list = ", ".join(EMPIRICAL_GROUNDING_TYPES)
    for anchor in anchors:
        if anchor.tier in ("live_repro", "mock_test") and anchor.type in STATIC_ONLY_GROUNDING_TYPES:
            raise DeliberationError(
                "INVALID_EVIDENCE_TIER",
                f"Grounding type '{anchor.type}' is purely static and cannot claim "
                f"tier='{anchor.tier}'. Use tier='static' for static references, or use an "
                f"empirical ref type ({empirical_list}) with concrete execution/test output "
                "for elevated tiers.",
            )


class ParticipantSpec(BaseModel):
    """Participant declared dynamically by the calling orchestrator."""

    id: str = Field(description="Unique participant ID.")
    role: str = Field(
        default="",
        description="Optional non-binding focus lens (leave empty by default; never a domain wall).",
    )
    stance: Stance = Field(
        default="neutral",
        description="Stance: 'neutral' (default best practice), 'skeptic', 'red_team', or 'advocate'.",
    )
    model: str = Field(
        default="",
        description="Optional model label revealed on finalize.",
    )
    reasoning_effort: str = Field(
        default="",
        description="Optional reasoning effort label (e.g. low|medium|high|xhigh|max).",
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
    """Verifiable evidence anchor."""

    type: GroundingType = Field(description="Evidence anchor type.")
    ref: str = Field(description="Concrete pointer (e.g. 'src/foo.py:42', command, or step).")
    detail: str = Field(description="What this anchor proves or excerpt.")
    tier: VerificationTier = Field(
        default="static",
        description="Evidence tier: static | mock_test | live_repro (empirical type required for mock_test/live_repro).",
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

    option: str = Field(description="Option label.")
    pros: str = Field(default="", description="Benefits.")
    cons: str = Field(default="", description="Costs or risks.")
    recommended: bool = Field(default=False, description="Recommended by author.")

    @field_validator("option")
    @classmethod
    def _validate_option(cls, value: str) -> str:
        return _strip_non_empty(value, "option", min_len=1)

    @field_validator("pros", "cons")
    @classmethod
    def _trim_text(cls, value: str) -> str:
        return value.strip()


class ClaimInput(BaseModel):
    """Structured claim submitted during blind review or cross-exam."""

    kind: ClaimKind = Field(description="RISK | ASSUMPTION | DECISION.")
    severity: Severity = Field(description="P0 | P1 | P2 | INFO.")
    track: Track = Field(
        default="architecture",
        description="correctness | architecture | quick_win.",
    )
    effort: Effort = Field(default="m", description="xs | s | m | l.")
    confidence: float = Field(default=0.8, ge=0.0, le=1.0, description="Certainty in [0.0, 1.0].")
    title: str = Field(description="Short headline.")
    statement: str = Field(description="Concrete, falsifiable claim.")
    grounding: list[Grounding] = Field(min_length=1, description=">=1 verifiable anchor.")
    options: list[DecisionOption] = Field(
        default_factory=list, description="Options for DECISION claims."
    )
    mitigation: str = Field(default="", description="Concrete mitigation or next action.")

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
    """Structured vote for a DECISION claim."""

    option: str = Field(description="Canonical option label.")
    note: str = Field(default="", description="Optional rationale stored separately.")

    @field_validator("option")
    @classmethod
    def _validate_option(cls, value: str) -> str:
        return _strip_non_empty(value, "decision_vote.option", min_len=1)

    @field_validator("note")
    @classmethod
    def _trim_note(cls, value: str) -> str:
        return value.strip()


class BatchActionInput(BaseModel):
    """Cross-examination action entry for `room_act(actions=[...])`."""

    claim_id: str = Field(description="Target claim ID.")
    action: ActionType = Field(description="Action type.")
    note: str = Field(description="Concise rationale.")
    grounding: list[Grounding] = Field(default_factory=list, description="Required for CHALLENGE/VERIFY.")
    challenge_reason: ChallengeReason | None = Field(
        default=None, description="factual_error | over_engineering | out_of_scope."
    )
    refuted_by_action_id: int | None = Field(
        default=None, description="Peer CHALLENGE ID for author CONCEDE."
    )
    target_claim_id: str | None = Field(default=None, description="Canonical target for MERGE_INTO.")
    confidence: float | None = Field(default=None, ge=0.0, le=1.0, description="Certainty [0, 1].")
    proposed_severity: Severity | None = Field(default=None, description="Updated severity (REFINE).")
    proposed_track: Track | None = Field(default=None, description="Updated track (REFINE).")
    updated_mitigation: str | None = Field(default=None, description="Updated mitigation (REFINE).")
    added_options: list[DecisionOption] = Field(
        default_factory=list, description="Added/updated options (DECISION REFINE)."
    )
    idempotency_key: str | None = Field(default=None, description="Optional retry idempotency key.")


class HumanDecisionInput(BaseModel):
    """Per-claim human sign-off decision."""

    decision: Literal["adopt", "modify", "defer", "reject", "clear", ""] = Field(
        description="adopt | modify | defer | reject | clear."
    )
    note: str = Field(default="", description="Optional note.")

    @field_validator("note")
    @classmethod
    def _trim_note(cls, value: str) -> str:
        return value.strip()


class TranslationItemInput(BaseModel):
    """Translated field overlay pushed by a side-channel translator."""

    entity_type: TranslationEntityType = Field(description="room | claim | action | verdict.")
    entity_id: str = Field(description="Target entity ID ('final' for verdict).")
    source_hash: str = Field(default="", description="source_hash from pull; stale pushes skipped.")
    fields: dict[str, Any] = Field(description="Translated fields matching pull schema.")

    @field_validator("entity_id")
    @classmethod
    def _validate_entity_id(cls, value: str) -> str:
        return _strip_non_empty(value, "translation.entity_id", min_len=1)

    @field_validator("source_hash")
    @classmethod
    def _trim_source_hash(cls, value: str) -> str:
        return value.strip()
