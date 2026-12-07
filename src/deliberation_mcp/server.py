"""Zero-config stdio MCP server for multi-agent commit-reveal deliberation."""

from __future__ import annotations

import asyncio
import functools
import inspect
import time
from collections.abc import Callable
from typing import Any

from mcp.server.mcpserver import MCPServer
from mcp.server.mcpserver.exceptions import ToolError
from mcp.types import ToolAnnotations

from deliberation_mcp import __version__
from deliberation_mcp.models import (
    ActionType,
    BatchActionInput,
    ChallengeReason,
    ClaimInput,
    ClaimStatus,
    DecisionOption,
    DecisionVoteInput,
    DeliberationError,
    Grounding,
    ParticipantSpec,
    RoomMode,
    Severity,
    Track,
    TranslationItemInput,
)
from deliberation_mcp.store import DeliberationStore
from deliberation_mcp.viewer import ensure_viewer_running


def _surface_domain_errors[**P, R](fn: Callable[P, R]) -> Callable[P, R]:
    """Translate DeliberationError into MCP ToolError so domain codes & hints reach callers."""
    if inspect.iscoroutinefunction(fn):

        @functools.wraps(fn)
        async def _async_wrapper(*args: P.args, **kwargs: P.kwargs) -> Any:
            try:
                return await fn(*args, **kwargs)
            except DeliberationError as err:
                raise ToolError(f"{err.code}: {err.message}") from err

        return _async_wrapper  # type: ignore[return-value]

    @functools.wraps(fn)
    def _sync_wrapper(*args: P.args, **kwargs: P.kwargs) -> R:
        try:
            return fn(*args, **kwargs)
        except DeliberationError as err:
            raise ToolError(f"{err.code}: {err.message}") from err

    return _sync_wrapper

SERVER_INSTRUCTIONS = """
Deliberation MCP provides a zero-config, model-agnostic commit-reveal and adversarial
cross-examination room shared across agents (e.g., orchestrator + delegated cross-provider models),
plus an auto-launched local read-only Live Blackboard Web UI for the human observer.

Deliberation MCP itself NEVER touches models, roles, or LLM APIs: participants, stances, and any
optional side-channel translator sub-agent are injected dynamically by the calling orchestrator.

Standard workflow for an orchestrator agent:
1. Call `room_create` with a CONCISE, NEUTRAL `topic`, `mode` ("design_signoff" for architecture
   & technical design sign-offs, "code_audit" for codebase/PR reviews, or "custom"), optional
   `threat_model` & `non_goals` (to prevent defensive over-engineering), optional `context_paths`
   (non-binding starting hints ONLY — omit for open-ended audits), optional `translation_lang`
   (default "zh-CN", "" to disable), and dynamic `participants` (id, optional role/lens, optional
   stance "neutral"|"skeptic"|"red_team"|"advocate", optional model, optional reasoning_effort).
   - NEUTRAL FRAMING RULE: Never dump the orchestrator's own hypotheses, long summaries, suspected
     root causes, or preferred solutions into `topic` or participant prompts (causes anchoring bias).
   - FREE EXPLORATION RULE: Never restrict reviewers to a fixed file allowlist; let each agent
     freely explore callers, callees, configs, migrations, tests, and runtime paths across the repo.
   - If `room_create` returns a non-null `board_url`, share that link with the human immediately so
     they can watch the blackboard live!
   - SIDE-CHANNEL TRANSLATION (optional, zero conversation pollution): If `translator_brief` is
     returned and you want live translated overlays in the Web UI, spawn ONE isolated sub-agent
     using YOUR OWN current model ID (no parent history, low effort, no codebase tools needed)
     with `translator_brief`. It ONLY calls `room_translation_pull` and `room_translation_push`,
     never participates in the deliberation, and replies with a 1-line count (never quoting claims).
2. Dispatch each participant independently (e.g., parallel `delegate_task` runs). Give each agent
   ONLY `room_id`, its own `participant_id`, and instructions to call `room_brief` -> investigate
   freely & independently -> call `room_commit_blind`. NEVER share seat mappings, your own code
   summaries, or other agents' findings before blind lock unlocks! (Tag grounding with honest
   `tier`: "static"|"mock_test"|"live_repro"; if truly zero material issues exist, pass claims=[]
   with >=2 `clean_attestation` anchors.)
3. Once all participants commit, the room atomically unlocks into `cross_exam` with anonymized
   seats (Seat-A/B/C) and Latin-square per-seat claim ordering. Instruct each participant to call
   `room_board` and `room_claim_detail`, verify directly against code/scenarios/live commands,
   submit grounded actions via `room_act` or `room_act_batch` (CHALLENGE with `challenge_reason`
   "factual_error"|"over_engineering"|"out_of_scope", VERIFY, CONCEDE, REFINE, MARK_TRADEOFF,
   MERGE_INTO), add second-order issues via `room_add_claim`, and call `room_complete_cross_exam`
   with `priority_claim_ids` and `decision_votes`.
4. Call `room_finalize` to enforce the claim-conservation gate, reveal true identities, compute
   consensus ratios (unanimous/majority/minority), Peer-Only vs All-Seat Borda priority rankings,
   DECISION vote tallies, anti-conformity telemetry, and a GO / CONDITIONAL_GO / NO_GO Markdown ADR.
5. Use `room_stats` anytime to view empirical cross-room per-model review accuracy metrics.

Hard anti-sycophancy, anti-overengineering, & anti-dropping rules enforced by the server:
- Peer claims are LOCKED during blind phase; side-channel translations never alter peer views.
- Every claim, CHALLENGE, and VERIFY requires concrete grounding with honest `tier`.
- Authors cannot politely CONCEDE their own claim without citing a peer CHALLENGE
  (`refuted_by_action_id`) or providing fresh self-refutation grounding. Use REFINE for priority/track.
- Claims hitting `max_claim_rounds` dispute turns trip the STALEMATE circuit breaker to block
  endless nitpicking loops — escalate via MARK_TRADEOFF for human arbitration instead.
- Duplicate blind findings should be merged by their author via `MERGE_INTO` (never by outsiders).
- Use `track` ("correctness" | "architecture" | "quick_win") so quick wins and minority findings
  are never squeezed out by P0 outage risks.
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
            "Zero-config commit-reveal & adversarial cross-examination room with Live Blackboard "
            "Web UI for multi-LLM architecture design sign-offs and codebase audits."
        ),
        instructions=SERVER_INSTRUCTIONS,
        version=__version__,
    )

    def _tool(*, annotations: ToolAnnotations) -> Callable[[Callable[..., Any]], Callable[..., Any]]:
        def _decorator[**P, R](fn: Callable[P, R]) -> Callable[P, R]:
            wrapped = _surface_domain_errors(fn)
            mcp.tool(annotations=annotations)(wrapped)
            return wrapped

        return _decorator

    @_tool(annotations=WRITE_OP)
    def room_create(
        title: str,
        topic: str,
        participants: list[ParticipantSpec],
        mode: RoomMode = "design_signoff",
        context_paths: list[str] | None = None,
        threat_model: str = "",
        non_goals: list[str] | None = None,
        max_claim_rounds: int = 4,
        translation_lang: str = "zh-CN",
        anonymous: bool = True,
        rubric: list[str] | None = None,
        max_rounds: int = 2,
    ) -> dict[str, Any]:
        """Create a new commit-reveal deliberation room and return `board_url` + `translator_brief`.

        Keep `topic` neutral and minimal. `context_paths` are optional non-binding starting hints
        only (never an exploration boundary). Set `translation_lang` (default "zh-CN", "" to
        disable) to receive a ready-to-use `translator_brief` for injecting an isolated
        side-channel translator sub-agent using the caller's own model ID.
        """
        created = ledger.create_room(
            title=title,
            topic=topic,
            participants=participants,
            mode=mode,
            context_paths=context_paths,
            threat_model=threat_model,
            non_goals=non_goals,
            max_claim_rounds=max_claim_rounds,
            translation_lang=translation_lang,
            anonymous=anonymous,
            rubric=rubric,
            max_rounds=max_rounds,
        )
        base_url = ensure_viewer_running(ledger.db_path)
        created["board_url"] = f"{base_url}/rooms/{created['room_id']}" if base_url else None
        return created

    @_tool(annotations=READ_ONLY)
    def room_list(limit: int = 20) -> list[dict[str, Any]]:
        """List recent deliberation rooms with phase, progress, verdict status, and `board_url`."""
        rooms = ledger.list_rooms(limit=limit)
        base_url = ensure_viewer_running(ledger.db_path)
        for item in rooms:
            item["board_url"] = f"{base_url}/rooms/{item['room_id']}" if base_url else None
        return rooms

    @_tool(annotations=READ_ONLY)
    def room_stats(limit_rooms: int = 200) -> dict[str, Any]:
        """Aggregate empirical per-model accuracy and review metrics across historical rooms.

        Strict denominator: only claims that received substantive peer examination are counted;
        severity/track-only REFINE updates are never counted as factual rejections. Same base
        model IDs are consolidated with a nested `reasoning_efforts` breakdown.
        """
        return ledger.get_model_stats(limit_rooms=limit_rooms)

    @_tool(annotations=READ_ONLY)
    def room_brief(room_id: str, participant_id: str) -> dict[str, Any]:
        """Fetch your seat brief, topic, threat_model, non_goals, rubric, stance, and instructions.

        Safe to call during blind phase: never reveals any other participant's claims or scores.
        """
        return ledger.get_brief(room_id=room_id, participant_id=participant_id)

    @_tool(annotations=WRITE_OP)
    def room_commit_blind(
        room_id: str,
        participant_id: str,
        summary: str,
        claims: list[ClaimInput],
        score: float | None = None,
        clean_attestation: list[Grounding] | None = None,
    ) -> dict[str, Any]:
        """Submit your independent blind review claims (sealed until all participants commit).

        Every claim requires >= 1 concrete grounding anchor with honest `tier`
        ("static"|"mock_test"|"live_repro"). If you find zero material issues, pass `claims=[]`
        with >= 2 concrete `clean_attestation` anchors (Certified Clean Override).
        """
        return ledger.commit_blind_review(
            room_id=room_id,
            participant_id=participant_id,
            summary=summary,
            claims=claims,
            score=score,
            clean_attestation=clean_attestation,
        )

    @_tool(annotations=WRITE_OP)
    def room_unlock(room_id: str, reason: str) -> dict[str, Any]:
        """Emergency orchestrator override: unlock blind phase early with committed seats only."""
        return ledger.force_unlock(room_id=room_id, reason=reason)

    @_tool(annotations=READ_ONLY)
    def room_board(
        room_id: str,
        participant_id: str | None = None,
        since_seq: int = 0,
        status_filter: list[ClaimStatus] | None = None,
    ) -> dict[str, Any]:
        """Read the shared claim ledger (supports incremental updates via `since_seq`).

        Returns `locked=True` with zero claims during blind phase. During cross-exam, peer
        identities are anonymized to Seat-A/B/C and claims are Latin-square counterbalanced per
        seat to prevent position bias.
        """
        return ledger.get_board(
            room_id=room_id,
            participant_id=participant_id,
            since_seq=since_seq,
            status_filter=status_filter,
        )

    @_tool(annotations=READ_ONLY)
    def room_claim_detail(
        room_id: str,
        claim_ids: list[str],
        participant_id: str | None = None,
    ) -> dict[str, Any]:
        """Read full grounding (with tiers), merged corroboration, options, and action log."""
        return ledger.get_claim_details(
            room_id=room_id,
            claim_ids=claim_ids,
            participant_id=participant_id,
        )

    @_tool(annotations=WRITE_OP)
    def room_act(
        room_id: str,
        participant_id: str,
        claim_id: str,
        action: ActionType,
        note: str,
        grounding: list[Grounding] | None = None,
        challenge_reason: ChallengeReason | None = None,
        refuted_by_action_id: int | None = None,
        target_claim_id: str | None = None,
        confidence: float | None = None,
        proposed_severity: Severity | None = None,
        proposed_track: Track | None = None,
        updated_mitigation: str | None = None,
        added_options: list[DecisionOption] | None = None,
        idempotency_key: str | None = None,
    ) -> dict[str, Any]:
        """Record a single grounded cross-examination action on a claim.

        - CHALLENGE: non-author dispute; requires concrete `grounding`; classify with
          `challenge_reason` ("factual_error"|"over_engineering"|"out_of_scope"). Trips STALEMATE
          circuit breaker after `max_claim_rounds` dispute turns per challenger exchange.
        - VERIFY: non-author independent confirmation; requires concrete `grounding` with `tier`.
        - CONCEDE: author retracts a factually disproven claim (MUST cite `refuted_by_action_id`
          or supply self-refutation `grounding`), OR challenger withdraws their active CHALLENGE.
        - REFINE: author-only adjustment of severity/track/mitigation/confidence/options when
          the underlying fact still holds.
        - MARK_TRADEOFF: flag as a value/premise fork for human sign-off rather than a fact error.
        - MERGE_INTO: claim author merges a duplicate blind claim into peer's `target_claim_id`.
        """
        return ledger.act_on_claim(
            room_id=room_id,
            participant_id=participant_id,
            claim_id=claim_id,
            action=action,
            note=note,
            grounding=grounding,
            challenge_reason=challenge_reason,
            refuted_by_action_id=refuted_by_action_id,
            target_claim_id=target_claim_id,
            confidence=confidence,
            proposed_severity=proposed_severity,
            proposed_track=proposed_track,
            updated_mitigation=updated_mitigation,
            added_options=added_options,
            idempotency_key=idempotency_key,
        )

    @_tool(annotations=WRITE_OP)
    def room_act_batch(
        room_id: str,
        participant_id: str,
        actions: list[BatchActionInput],
    ) -> dict[str, Any]:
        """Atomically record multiple cross-examination actions in a single tool call."""
        return ledger.act_batch(
            room_id=room_id,
            participant_id=participant_id,
            actions=actions,
        )

    @_tool(annotations=WRITE_OP)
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

    @_tool(annotations=WRITE_OP)
    def room_complete_cross_exam(
        room_id: str,
        participant_id: str,
        summary: str,
        revised_score: float | None = None,
        top_priorities: list[str] | None = None,
        priority_claim_ids: list[str] | None = None,
        decision_votes: dict[str, str | DecisionVoteInput] | None = None,
    ) -> dict[str, Any]:
        """Mark cross-examination complete with revised score, Borda priority IDs, and votes."""
        return ledger.complete_cross_exam(
            room_id=room_id,
            participant_id=participant_id,
            summary=summary,
            revised_score=revised_score,
            top_priorities=top_priorities,
            priority_claim_ids=priority_claim_ids,
            decision_votes=decision_votes,
        )

    @_tool(annotations=WRITE_OP)
    def room_finalize(
        room_id: str,
        chair_notes: str = "",
        allow_unexamined: bool = False,
        force: bool = False,
    ) -> dict[str, Any]:
        """Finalize the room, reveal anonymized seats, and produce a GO/CONDITIONAL_GO/NO_GO report."""
        return ledger.finalize_room(
            room_id=room_id,
            chair_notes=chair_notes,
            allow_unexamined=allow_unexamined,
            force=force,
        )

    @_tool(annotations=READ_ONLY)
    async def room_translation_pull(
        room_id: str,
        target_lang: str = "",
        include_blind: bool = False,
        limit: int = 40,
        wait_seconds: float = 0.0,
        force: bool = False,
    ) -> dict[str, Any]:
        """Pull untranslated/stale entries for an external isolated side-channel translator sub-agent.

        Defaults to `include_blind=False` so blind claims are not pulled before unlock unless
        explicitly requested. Automatically skips entries already written in the target language
        (unless `force=True`). Set `wait_seconds` (up to 30s) to wait cleanly for new entries.
        """
        clamped_wait = max(0.0, min(float(wait_seconds), 30.0))
        deadline = time.monotonic() + clamped_wait
        while True:
            result = ledger.pull_pending_translations(
                room_id=room_id,
                target_lang=target_lang,
                include_blind=include_blind,
                limit=limit,
                force=force,
            )
            if result["pending"] or result["room_finalized"] or time.monotonic() >= deadline:
                return result
            await asyncio.sleep(0.4)

    @_tool(annotations=WRITE_OP)
    def room_translation_push(
        room_id: str,
        items: list[TranslationItemInput],
        target_lang: str = "",
        translator_model: str = "",
    ) -> dict[str, Any]:
        """Store side-channel translation overlays for the human Web UI without polluting peer views.

        Bumps only `translation_seq` (triggers Web UI SSE push) and never alters `rooms.seq` or
        original claim/action text seen by peer agents.
        """
        return ledger.save_translations(
            room_id=room_id,
            items=items,
            target_lang=target_lang,
            translator_model=translator_model,
        )

    return mcp


def main() -> None:
    """Run the deliberation MCP server over stdio."""
    create_server().run(transport="stdio")


if __name__ == "__main__":
    main()
