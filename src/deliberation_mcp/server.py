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
    BoardDetailLevel,
    ChallengeReason,
    ClaimInput,
    ClaimStatus,
    DecisionOption,
    DecisionVoteInput,
    DeliberationError,
    Grounding,
    HumanDecisionInput,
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
Model-agnostic commit-reveal & adversarial cross-examination room with a local Live Blackboard Web UI.

Best-practice room setup:
- Default (80% of reviews): heterogeneous models + uniform `stance="neutral"` + empty `role` (avoids attack bias and orthogonal domain silos that weaken blind convergence).
- Complex designs (optional): symmetric tension (`neutral` + `red_team` + `advocate`) rotated across rooms; any non-empty `role` is a non-binding focus lens, never a domain wall.
- Neutral framing & free exploration: keep `topic` concise and hypothesis-free; `context_paths` are optional starting hints only, never a file allowlist.

Orchestrator workflow:
1. `room_create`: share `board_url` with the human, review any `setup_warnings`, and forward `dispatch_briefs[participant_id]` verbatim to each independent reviewer (no seat mappings or hypotheses).
2. Phase 1 (blind): each reviewer calls `room_brief` -> explores freely -> `room_commit_blind` (honest grounding `tier`; empirical types required for `mock_test`/`live_repro`; empty claims require >=2 `clean_attestation` anchors). Peer claims stay sealed until all commit.
3. Phase 2 (cross-exam): seats are anonymized (`Seat-A/B/C`) with Latin-square claim order. Reviewers read `room_board` (compact default) + `room_claim_detail`, submit single or atomic-batch actions via `room_act`, add second-order findings via `room_add_claim`, and finish via `room_complete_cross_exam`.
4. Phase 3: call `room_finalize` for claim-conservation checks, reveal map, Peer-Only vs All-Seat Borda ranking, decision votes, and GO/CONDITIONAL_GO/NO_GO Markdown ADR. Use `room_signoff` to read/persist human decisions from SQLite/Web UI, and `room_stats` for calibrated cross-room model metrics.
5. Side-channel translation (optional): run one isolated translator sub-agent (caller's own model) with `translator_brief` — recommended in checkpoint-burst mode (post-unlock + post-finalize) via `room_translation_pull`/`room_translation_push`. Never alters peer views.

Core invariants enforced by server:
- Peer claims locked during blind phase; author CONCEDE requires cited `refuted_by_action_id` or fresh grounding (use REFINE for priority/track); per-challenger STALEMATE trips at `max_claim_rounds`; duplicate blind claims merge via author-only `MERGE_INTO`.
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
            "Commit-reveal & adversarial cross-examination room with Live Blackboard Web UI."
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
    ) -> dict[str, Any]:
        """Create a commit-reveal room; returns `board_url`, `dispatch_briefs`, `setup_warnings`, and `translator_brief`."""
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
        )
        base_url = ensure_viewer_running(ledger.db_path)
        created["board_url"] = f"{base_url}/rooms/{created['room_id']}" if base_url else None
        return created

    @_tool(annotations=READ_ONLY)
    def room_list(limit: int = 20) -> list[dict[str, Any]]:
        """List recent rooms with phase, progress, verdict, and `board_url`."""
        rooms = ledger.list_rooms(limit=limit)
        base_url = ensure_viewer_running(ledger.db_path)
        for item in rooms:
            item["board_url"] = f"{base_url}/rooms/{item['room_id']}" if base_url else None
        return rooms

    @_tool(annotations=READ_ONLY)
    def room_stats(limit_rooms: int = 200, min_sample_threshold: int = 5) -> dict[str, Any]:
        """Calibrated cross-room per-model metrics with Wilson 95% CIs and `reasoning_efforts` breakdown."""
        return ledger.get_model_stats(
            limit_rooms=limit_rooms,
            min_sample_threshold=min_sample_threshold,
        )

    @_tool(annotations=READ_ONLY)
    def room_brief(room_id: str, participant_id: str) -> dict[str, Any]:
        """Fetch your seat brief, topic, threat_model, non_goals, rubric, and phase instructions."""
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
        """Submit blind review claims (sealed until all commit; empty claims require >=2 `clean_attestation` anchors)."""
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
        """Emergency override: unlock blind phase early with committed seats only."""
        return ledger.force_unlock(room_id=room_id, reason=reason)

    @_tool(annotations=READ_ONLY)
    def room_board(
        room_id: str,
        participant_id: str | None = None,
        since_seq: int = 0,
        status_filter: list[ClaimStatus] | None = None,
        detail_level: BoardDetailLevel = "compact",
    ) -> dict[str, Any]:
        """Read shared claim ledger (`compact` index by default or `full`; supports `since_seq`)."""
        return ledger.get_board(
            room_id=room_id,
            participant_id=participant_id,
            since_seq=since_seq,
            status_filter=status_filter,
            detail_level=detail_level,
        )

    @_tool(annotations=READ_ONLY)
    def room_claim_detail(
        room_id: str,
        claim_ids: list[str],
        participant_id: str | None = None,
    ) -> dict[str, Any]:
        """Read full claim grounding, corroborated merges, options, mitigation, and action log."""
        return ledger.get_claim_details(
            room_id=room_id,
            claim_ids=claim_ids,
            participant_id=participant_id,
        )

    @_tool(annotations=WRITE_OP)
    def room_act(
        room_id: str,
        participant_id: str,
        claim_id: str | None = None,
        action: ActionType | None = None,
        note: str | None = None,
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
        actions: list[BatchActionInput] | None = None,
    ) -> dict[str, Any]:
        """Record a single cross-exam action (`claim_id`, `action`, `note`, ...) OR atomic batch (`actions=[...]`)."""
        if actions is not None:
            if claim_id is not None or action is not None or note is not None:
                raise DeliberationError(
                    "INVALID_INPUT",
                    "Provide either 'actions' (atomic batch) OR single-action arguments "
                    "('claim_id', 'action', 'note'), not both.",
                )
            return ledger.act_batch(
                room_id=room_id,
                participant_id=participant_id,
                actions=actions,
            )

        if claim_id is None or action is None or note is None:
            raise DeliberationError(
                "INVALID_INPUT",
                "Single-action call requires 'claim_id', 'action', and 'note' "
                "(or pass 'actions=[...]' for an atomic batch).",
            )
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
    def room_add_claim(
        room_id: str,
        participant_id: str,
        claim: ClaimInput,
    ) -> dict[str, Any]:
        """Add a second-order claim discovered during cross-examination."""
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
        """Mark cross-exam complete with revised score, `priority_claim_ids`, and `decision_votes`."""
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
        """Finalize room, reveal seats, and generate GO/CONDITIONAL_GO/NO_GO Markdown ADR."""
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
        """Pull untranslated/stale entries for side-channel translator (skips native-language fields)."""
        clamped_wait = max(0.0, min(float(wait_seconds), 30.0))
        deadline = time.monotonic() + clamped_wait
        while True:
            result = await asyncio.to_thread(
                ledger.pull_pending_translations,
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
        """Store validated translation overlays for the Web UI without altering peer views or `rooms.seq`."""
        return ledger.save_translations(
            room_id=room_id,
            items=items,
            target_lang=target_lang,
            translator_model=translator_model,
        )

    @_tool(annotations=WRITE_OP)
    def room_signoff(
        room_id: str,
        decisions: dict[str, str | HumanDecisionInput] | None = None,
        summary: str | None = None,
    ) -> dict[str, Any]:
        """Read or persist human sign-off decisions (`adopt`/`modify`/`defer`/`reject`/`clear`) and optional summary."""
        if decisions is None and summary is None:
            return ledger.get_human_signoff(room_id=room_id)
        return ledger.save_human_signoff(
            room_id=room_id,
            decisions=decisions,
            summary=summary,
            updated_by="mcp",
        )

    return mcp


def main() -> None:
    """Run the deliberation MCP server over stdio."""
    create_server().run(transport="stdio")


if __name__ == "__main__":
    main()
