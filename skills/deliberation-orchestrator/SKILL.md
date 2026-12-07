---
name: deliberation-orchestrator
description: Orchestrate multi-LLM commit-reveal design sign-offs and codebase audits using deliberation-mcp with zero anchoring bias, heterogeneous neutral reviewers, and checkpoint side-channel translation.
---

# Deliberation Orchestrator Guide

Use this procedure whenever you coordinate a multi-model review via `deliberation-mcp`.

## 1. Room Setup Best Practices

### Default Panel (Recommended for ~80% of Reviews)
- Use **heterogeneous models** (e.g., 2–3 distinct model families/providers).
- Set uniform `stance="neutral"` and leave `role=""` empty for every participant.
  - Why: empirical comparisons show orthogonal domain roles create silos that weaken independent blind convergence, and unbalanced attack stances (`red_team`/`skeptic` without `advocate`) inflate defensive over-engineering noise.

### Symmetric Tension Option (Complex / Contentious Designs)
- Only when you explicitly want structured adversarial stress-testing on a complex design:
  - Use **symmetric tension**: `neutral` + `red_team` + `advocate` (never 2+ attack stances with 0 `advocate`).
  - Rotate stances across rooms so no single model family is permanently anchored to attacking or defending.
  - If you assign a non-empty `role`, treat it purely as a **non-binding priority focus lens** — never a domain wall.

### Neutral Framing & Scope Fence
- Keep `topic` concise (< 600 chars) and strictly neutral: state the question/target, **never** leak your own hypotheses, suspected bugs, root causes, or preferred solution.
- Declare `threat_model` and `non_goals` whenever defensive over-engineering is a risk.
- Omit `context_paths` for open-ended audits, or pass only minimal non-binding starting hints.
- Inspect `setup_warnings` returned by `room_create` and adjust if unintended bias was introduced.
- Share `board_url` with the human immediately so they can follow the Live Blackboard Web UI.

## 2. Phase 1 — Blind Commit (Hard Commit-Reveal)

1. Launch all participants **in parallel** in isolated contexts (no shared history).
2. Forward `dispatch_briefs[participant_id]` returned by `room_create` **verbatim** to each participant.
   - Never reveal seat mappings (`Seat-A/B/C`), peer identities, or your own code summary.
3. Each participant independently calls `room_brief` -> explores freely -> calls `room_commit_blind`:
   - Every claim requires >= 1 grounding anchor with honest `tier` (`"static"` | `"mock_test"` | `"live_repro"`).
   - Purely static ref types (`code_ref`, `constraint_ref`, `doc_ref`, `spec_ref`, `design_doc`, `architecture_ref`) MUST use `tier="static"`; elevated tiers (`mock_test`, `live_repro`) require empirical ref types (`cmd_output`, `test_output`, `quantitative`, `repro`, `runtime_trace`, `log`, `benchmark`, `api_response`).
   - If a reviewer finds zero material defects, they use Certified Clean Override (`claims=[]` + >= 2 grounded `clean_attestation` checks).
4. Once all participants commit, the room atomically unlocks into `cross_exam`. (Only use `room_unlock` if a seat fails/times out permanently.)

## 3. Phase 2 — Adversarial Cross-Examination

1. Dispatch each active participant for cross-exam with ONLY `room_id`, `participant_id`, and instructions to:
   - Read `room_board(room_id, participant_id)` (`detail_level="compact"` by default keeps large boards within tool-output budgets; fetch full evidence via `room_claim_detail`).
   - Independently verify or refute peer claims against real code/tests/commands.
   - Submit single or atomic batched actions via `room_act(..., actions=[...])`:
     - `VERIFY` / `CHALLENGE` (with `challenge_reason`: `factual_error` | `over_engineering` | `out_of_scope`) require concrete grounding.
     - `CONCEDE` only when facts are disproven (cite `refuted_by_action_id` or attach fresh self-refutation grounding); use `REFINE` when only severity/track/mitigation/options shift.
     - `MERGE_INTO` (author-only) to merge duplicate blind claims into a peer's canonical claim (preserves independent blind convergence).
     - `MARK_TRADEOFF` to escalate genuine value forks or stalemate claims cleanly to human arbitration.
   - Optionally call `room_add_claim` for second-order issues discovered during cross-exam.
   - Finish with `room_complete_cross_exam(..., priority_claim_ids=[...], decision_votes={...})`.

## 4. Phase 3 — Finalize & Closed-Loop Human Sign-Off

1. Once all active seats complete cross-exam, call `room_finalize(room_id=..., chair_notes=...)`.
2. Present the `signoff_status` (`GO` | `CONDITIONAL_GO` | `NO_GO`), key blocking/tradeoff items, Borda ranking, decision vote tallies, and `board_url` to the human.
3. The human can pick `Adopt` / `Modify+Note` / `Defer` / `Reject` and add an optional room summary directly in the Live Blackboard Web UI (auto-persisted to SQLite via `/api/rooms/{room_id}/signoff`, automatically pruning retracted/merged claims).
4. Any downstream implementing agent can read the persisted sign-off checklist directly via `room_signoff(room_id=...)` (or from `room_board` once signed off), or record human decisions programmatically via `room_signoff(room_id=..., decisions={...}, summary=...)`.
5. Use `room_stats` anytime to review calibrated per-model accuracy metrics (with `sufficient_sample` flags, Wilson 95% confidence intervals, and `reasoning_efforts` breakdowns).

## 5. Side-Channel Translation (Checkpoint-Burst Mode)

When `translation_lang` is enabled (default `"zh-CN"`):
- **Recommended (Checkpoint-Burst)**: run one isolated translator sub-agent (using your own current model ID, no codebase tools, no parent history) with `translator_brief` at two checkpoints:
  1. Right after blind phase unlocks (translates room metadata + blind claims in one burst with `wait_seconds=0`).
  2. Right after `room_finalize` (translates cross-exam actions + any new claims + `chair_notes` if present).
- Final translated ADR Markdown is synthesized **deterministically** from the translated room/claim/action/chair_notes overlays — no redundant full-ADR translation is needed.
- **Optional (Live Polling)**: run the translator once in parallel with `wait_seconds=20` if real-time live streaming translation is desired while watching the Web UI.
