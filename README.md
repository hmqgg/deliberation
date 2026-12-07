# deliberation-mcp

Zero-config, model-agnostic **Commit-Reveal + Adversarial Cross-Examination** MCP server with a lazy-launched **Live Blackboard Web UI** and **SQLite-persisted Human Sign-Off**, designed for multi-LLM architecture design sign-offs (`design_signoff`) and codebase audits (`code_audit`) inside T3 Code.

## Key Capabilities (v0.6.0)

- **Zero Configuration & Single-Instance Live Web UI**: Runs over `stdio`, shares state across cross-provider agents via SQLite WAL (`~/.deliberation-mcp/rooms.db`), and lazily starts a single local HTTP+SSE viewer (`http://127.0.0.1:43821/rooms/<room_id>`) using already-installed Starlette/Uvicorn (zero extra dependencies, probes default port `43821` before ephemeral fallback, cleans up orphans on startup timeout, settles finalized SSE streams cleanly, and auto-exits after 30m idle).
- **Best-Practice Neutral Setup & Anti-Bias Guardrails**:
  - Default panel (recommended for ~80% of reviews): **heterogeneous models** + uniform `stance="neutral"` + empty `role` (avoids attack bias and orthogonal domain silos that weaken independent blind convergence).
  - `room_create` emits neutral zero-leakage `dispatch_briefs` (ready to forward verbatim per seat) and actionable `setup_warnings` (detecting long hypothesis-anchoring topics, unbalanced attack stances without an advocate, or split domain roles). Any non-empty `role` is treated strictly as a non-binding focus lens, never a domain wall.
- **Writable SQLite Human Sign-Off Closed Loop**:
  - The Live Blackboard Web UI includes a SQLite-backed **Human Decision Picker** (`Adopt` / `Modify+Note` / `Defer` / `Reject` + optional room summary) persisted via `GET/POST /api/rooms/{room_id}/signoff`, automatically pruning retracted/merged claims, preserving input focus across SSE updates, and still supporting one-click Copy Sign-Off.
  - Downstream implementing agents can read or record human decisions directly via the `room_signoff` MCP tool (and finalized `room_board` responses automatically surface persisted `human_signoff` summaries).
- **Compact Payloads & Unified Batch Actions**:
  - `room_board` defaults to `detail_level="compact"` (trimmed statement previews and grounding refs) to keep 30+ claim rooms compact; pass `detail_level="full"` or fetch exact claims via `room_claim_detail`.
  - `room_act` handles both single cross-exam actions and atomic multi-action batches (`actions=[...]`) with optional per-action `idempotency_key`.
- **Evidence Hardness Tiers & Guardrails**: Grounding anchors carry `tier` (`static` | `mock_test` | `live_repro`). Purely static ref types (`code_ref`, `constraint_ref`, `doc_ref`, `spec_ref`, `design_doc`, `architecture_ref`) cannot claim elevated `mock_test`/`live_repro` tiers; empirical ref types (`cmd_output`, `test_output`, `runtime_trace`, etc.) are required.
- **Threat Model Fence & Stalemate Circuit Breaker**: Rooms accept `threat_model`, `non_goals`, and `max_claim_rounds` (default 4). `CHALLENGE` supports `challenge_reason` (`factual_error` / `over_engineering` / `out_of_scope`), and per-challenger disputes hitting the cap trip `STALEMATE` (`CLAIM_STALEMATE_REACHED`) to escalate cleanly to human arbitration.
- **Double De-Biasing, Anti-Over-Concession & Consensus Picking**:
  - Hard blind lock until all seats commit (or Certified Clean Override with `claims=[]` + `>=2` `clean_attestation` anchors), randomized `Seat-A/B/C` anonymity until finalize, and Latin-square per-reviewer claim ordering.
  - Authors cannot politely `CONCEDE` without citing a peer `CHALLENGE` (`refuted_by_action_id`) or fresh self-refutation grounding (use `REFINE` for severity/track/options changes), and merge duplicate blind hits via author-only `MERGE_INTO`.
- **Side-Channel Translation (Checkpoint-Burst & Deterministic ADR Synthesis)**:
  - `room_create` returns `translator_brief` for an optional isolated translator sub-agent (caller's own model, zero parent history) using `room_translation_pull` / `room_translation_push` with per-field language detection and strict schema validation. Final translated ADR Markdown is synthesized deterministically from room/claim/action/`chair_notes` overlays without touching `rooms.seq` or peer views.
- **Calibrated Cross-Room Model Stats (`room_stats` + Web UI Leaderboard) & Paired Eval Harness**:
  - Consolidates model IDs with expandable `reasoning_efforts` breakdowns, Wilson 95% confidence intervals (`rejection_rate_ci`, `challenge_upheld_rate_ci`), and low-sample flags (`sufficient_sample`).
  - Includes a deterministic paired evaluation harness (`deliberation_mcp.eval_harness`) to compare multi-agent deliberation against single-reviewer baselines on the same fixtures.

## MCP Tools (15)

| Tool | Purpose |
|---|---|
| `room_create` | Create a room with neutral topic, dynamic participants, scope fence; returns `board_url`, `dispatch_briefs`, `setup_warnings`, `translator_brief` |
| `room_list` | List recent rooms with progress, verdict, `human_signoff_count`, and `board_url` |
| `room_stats` | Calibrated cross-room per-model metrics with Wilson 95% CIs and `reasoning_efforts` breakdown |
| `room_brief` | Participant entry brief (topic, scope fence, non-binding hints, rubric, seat, stance, non-binding focus lens) |
| `room_commit_blind` | Commit grounded blind claims (or Certified Clean Override); auto-unlocks when all commit |
| `room_unlock` | Emergency orchestrator override to unlock early with committed seats only |
| `room_board` | Read anonymized, Latin-square counterbalanced claim ledger (`compact` default or `full`; supports `since_seq` & surfaces `human_signoff`) |
| `room_claim_detail` | Fetch full grounding (with tiers), merged corroboration, options, mitigation, and action log |
| `room_act` | Record a single cross-exam action OR an atomic batch (`actions=[...]`) of `CHALLENGE`/`VERIFY`/`CONCEDE`/`REFINE`/`MARK_TRADEOFF`/`MERGE_INTO` |
| `room_add_claim` | Add second-order claims uncovered during cross-examination |
| `room_complete_cross_exam` | Record revised score, `priority_claim_ids` (Peer-Only vs All-Seat Borda), and `decision_votes` |
| `room_finalize` | Enforce conservation gate, reveal identities, emit `GO`/`CONDITIONAL_GO`/`NO_GO` Markdown ADR |
| `room_signoff` | Read or persist human sign-off decisions (`adopt`/`modify`/`defer`/`reject`/`clear`) and optional room summary in SQLite |
| `room_translation_pull` | Pull untranslated/stale entries (per-field detection) for an isolated side-channel translator sub-agent |
| `room_translation_push` | Store schema-validated translation overlays for the Web UI without altering peer views or `rooms.seq` |

## Development

```sh
uv sync
uv run pytest -q
uv run ruff check src tests
uv run mypy src/deliberation_mcp
```
