"""Zero-config stdio MCP server for multi-agent commit-reveal deliberation."""

from __future__ import annotations

from typing import Any

from mcp.server.mcpserver import MCPServer
from mcp.types import ToolAnnotations

from deliberation_mcp.models import (
    ActionType,
    ClaimInput,
    ClaimStatus,
    Grounding,
    ParticipantSpec,
    RoomMode,
    Severity,
    Track,
)
from deliberation_mcp.store import DeliberationStore

SERVER_INSTRUCTIONS = """
Deliberation MCP provides a zero-config, model-agnostic commit-reveal and adversarial
cross-examination room shared across agents (e.g., orchestrator + delegated cross-provider models).

Standard workflow for an orchestrator agent:
1. Call `room_create` with the topic/RFC/audit target, `mode` ("design_signoff" for architecture
   & technical design sign-offs, "code_audit" for codebase/PR reviews, or "custom"), optional
   `context_paths`, and the dynamic list of `participants` (id, optional role/lens, optional model).
2. Dispatch each participant independently (e.g., parallel `delegate_task` runs). Give each agent
   ONLY `room_id`, its own `participant_id`, and instructions to call `room_brief` -> investigate
   independently -> call `room_commit_blind`. NEVER share seat mappings or other agents' findings
   before blind lock unlocks! (If the orchestrator itself is a participant, commit its blind review
   too.)
3. Once all participants commit, the room automatically unlocks into `cross_exam` with anonymized
   seats (Seat-A, Seat-B, ...). Start the cross-exam round: instruct each participant to call
   `room_board` and `room_claim_detail`, inspect code/failure traces independently, record grounded
   actions via `room_act` (CHALLENGE / VERIFY / CONCEDE / REFINE / MARK_TRADEOFF) and any newly
   discovered second-order issues via `room_add_claim`, then call `room_complete_cross_exam`.
4. Call `room_finalize` to enforce the claim-conservation gate (no silent dropping of P0/P1 claims),
   reveal true identities, compute GO / CONDITIONAL_GO / NO_GO, and get a full Markdown ADR/verdict.

Hard anti-sycophancy rules enforced by the server:
- Peer claims are LOCKED during blind phase.
- Every claim, CHALLENGE, and VERIFY must carry concrete grounding (code_ref, scenario_trace,
  cmd_output, quantitative, or constraint_ref).
- Authors cannot politely CONCEDE their own claim without citing a peer CHALLENGE
  (`refuted_by_action_id`) or providing fresh self-refutation grounding. Use REFINE to adjust
  severity/track when the underlying fact still stands!
- Use `track` ("correctness" | "architecture" | "quick_win") so low-effort high-ROI wins and
  daily-friction items are never squeezed out by P0 outage risks.
""".strip()

READ_ONLY = ToolAnnotations(read_only_hint=True, destructive_hint=False, open_world_hint=False)
WRITE_OP = ToolAnnotations(read_only_hint=False, destructive_hint=False, open_world_hint=False)


def create_server(store: DeliberationStore | None = None) -> MCPServer:
    """Construct the deliberation MCP server bound to a shared SQLite WAL store."""
    ledger = store or DeliberationStore()
    mcp = MCPServer(
        name="deliberation",
        title="Deliberation Room MCP",
        description=(
            "Zero-config commit-reveal & adversarial cross-examination room for multi-LLM "
            "architecture design sign-offs and codebase audits."
        ),
        instructions=SERVER_INSTRUCTIONS,
        version="0.1.0",
    )

    @mcp.tool(annotations=WRITE_OP)
    def room_create(
        title: str,
        topic: str,
        participants: list[ParticipantSpec],
        mode: RoomMode = "design_signoff",
        context_paths: list[str] | None = None,
        anonymous: bool = True,
        rubric: list[str] | None = None,
        max_rounds: int = 2,
    ) -> dict[str, Any]:
        """Create a new commit-reveal deliberation room.

        All participants, roles/lenses, and model labels are supplied dynamically by the caller.
        When `anonymous=True` (default), seats are shuffled into Seat-A, Seat-B, ... until finalize.
        """
        return ledger.create_room(
            title=title,
            topic=topic,
            participants=participants,
            mode=mode,
            context_paths=context_paths,
            anonymous=anonymous,
            rubric=rubric,
            max_rounds=max_rounds,
        )

    @mcp.tool(annotations=READ_ONLY)
    def room_list(limit: int = 20) -> list[dict[str, Any]]:
        """List recent deliberation rooms with phase, participant progress, and verdict status."""
        return ledger.list_rooms(limit=limit)

    @mcp.tool(annotations=READ_ONLY)
    def room_brief(room_id: str, participant_id: str) -> dict[str, Any]:
        """Fetch your seat brief, topic, context_paths, rubric, and current phase instructions.

        Safe to call during blind phase: never reveals any other participant's claims or scores.
        """
        return ledger.get_brief(room_id=room_id, participant_id=participant_id)

    @mcp.tool(annotations=WRITE_OP)
    def room_commit_blind(
        room_id: str,
        participant_id: str,
        summary: str,
        claims: list[ClaimInput],
        score: float | None = None,
    ) -> dict[str, Any]:
        """Submit your independent blind review claims (sealed until all participants commit).

        Every claim requires >= 1 concrete grounding anchor. When the final participant commits,
        the room atomically unlocks into `cross_exam` phase.
        """
        return ledger.commit_blind_review(
            room_id=room_id,
            participant_id=participant_id,
            summary=summary,
            claims=claims,
            score=score,
        )

    @mcp.tool(annotations=WRITE_OP)
    def room_unlock(room_id: str, reason: str) -> dict[str, Any]:
        """Emergency orchestrator override: unlock blind phase early with committed seats only.

        Use when a delegated participant failed or timed out so remaining seats can proceed.
        """
        return ledger.force_unlock(room_id=room_id, reason=reason)

    @mcp.tool(annotations=READ_ONLY)
    def room_board(
        room_id: str,
        participant_id: str | None = None,
        since_seq: int = 0,
        status_filter: list[ClaimStatus] | None = None,
    ) -> dict[str, Any]:
        """Read the shared claim ledger (supports incremental updates via `since_seq`).

        Returns `locked=True` with zero claims while in blind phase. During cross-exam, peer
        identities are anonymized to Seat-A/B/C and `peer_claims_unexamined_by_you` highlights
        claims you have not yet examined.
        """
        return ledger.get_board(
            room_id=room_id,
            participant_id=participant_id,
            since_seq=since_seq,
            status_filter=status_filter,
        )

    @mcp.tool(annotations=READ_ONLY)
    def room_claim_detail(
        room_id: str,
        claim_ids: list[str],
        participant_id: str | None = None,
    ) -> dict[str, Any]:
        """Read full grounding anchors, decision options, and chronological action log for claims."""
        return ledger.get_claim_details(
            room_id=room_id,
            claim_ids=claim_ids,
            participant_id=participant_id,
        )

    @mcp.tool(annotations=WRITE_OP)
    def room_act(
        room_id: str,
        participant_id: str,
        claim_id: str,
        action: ActionType,
        note: str,
        grounding: list[Grounding] | None = None,
        refuted_by_action_id: int | None = None,
        proposed_severity: Severity | None = None,
        proposed_track: Track | None = None,
        updated_mitigation: str | None = None,
    ) -> dict[str, Any]:
        """Record a grounded cross-examination action on a claim.

        - CHALLENGE: non-author dispute; requires concrete `grounding`.
        - VERIFY: non-author independent confirmation; requires concrete `grounding`.
        - CONCEDE: author retracts a factually disproven claim (MUST cite `refuted_by_action_id`
          or supply self-refutation `grounding` — blocks polite over-concession!), OR challenger
          withdraws their active CHALLENGE.
        - REFINE: narrow/clarify scope or adjust `proposed_severity` / `proposed_track` /
          `updated_mitigation` when the underlying fact still holds.
        - MARK_TRADEOFF: flag as a value/premise fork for human sign-off rather than a fact error.
        """
        return ledger.act_on_claim(
            room_id=room_id,
            participant_id=participant_id,
            claim_id=claim_id,
            action=action,
            note=note,
            grounding=grounding,
            refuted_by_action_id=refuted_by_action_id,
            proposed_severity=proposed_severity,
            proposed_track=proposed_track,
            updated_mitigation=updated_mitigation,
        )

    @mcp.tool(annotations=WRITE_OP)
    def room_add_claim(
        room_id: str,
        participant_id: str,
        claim: ClaimInput,
    ) -> dict[str, Any]:
        """Add a newly discovered second-order claim uncovered during cross-examination."""
        return ledger.add_claim(
            room_id=room_id,
            participant_id=participant_id,
            claim=claim,
        )

    @mcp.tool(annotations=WRITE_OP)
    def room_complete_cross_exam(
        room_id: str,
        participant_id: str,
        summary: str,
        revised_score: float | None = None,
        top_priorities: list[str] | None = None,
    ) -> dict[str, Any]:
        """Mark your cross-examination round complete with revised score and summary.

        Requires that you have examined at least one peer claim if peer claims exist.
        """
        return ledger.complete_cross_exam(
            room_id=room_id,
            participant_id=participant_id,
            summary=summary,
            revised_score=revised_score,
            top_priorities=top_priorities,
        )

    @mcp.tool(annotations=WRITE_OP)
    def room_finalize(
        room_id: str,
        chair_notes: str = "",
        allow_unexamined: bool = False,
    ) -> dict[str, Any]:
        """Finalize the room, reveal anonymized seats, and produce a GO/CONDITIONAL_GO/NO_GO report.

        By default refuses to finalize if any P0/P1 claim has zero peer examination (anti-dropping
        guard). Set `allow_unexamined=True` only to explicitly preserve unexamined minority findings.
        """
        return ledger.finalize_room(
            room_id=room_id,
            chair_notes=chair_notes,
            allow_unexamined=allow_unexamined,
        )

    return mcp


def main() -> None:
    """Run the deliberation MCP server over stdio."""
    create_server().run(transport="stdio")


if __name__ == "__main__":
    main()
