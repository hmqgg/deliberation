# deliberation-mcp

Zero-config, model-agnostic **Commit-Reveal + Adversarial Cross-Examination** MCP server with a lazy-launched **Live Blackboard Web UI**, designed for multi-LLM architecture design sign-offs (`design_signoff`) and codebase audits (`code_audit`) inside T3 Code.

## Key Capabilities (v0.4.0)

- **Zero Configuration & Single-Instance Live Web UI**: Runs over `stdio`, shares state across cross-provider agents via SQLite WAL (`~/.deliberation-mcp/rooms.db`), and lazily starts a single local read-only HTTP+SSE viewer (`http://127.0.0.1:<port>/rooms/<room_id>`) using already-installed Starlette/Uvicorn (zero extra dependencies, auto-exits after 30m idle).
- **Model & Role Agnostic + Free Exploration First**: `deliberation-mcp` never touches models, roles, or LLM APIs. Participants are passed dynamically per room, `topic` stays neutral/minimal, and optional `context_paths` are explicitly non-binding starting hints only (never an exploration boundary).
- **Side-Channel Translation via Injected Isolated Sub-Agent**: `room_create` returns a ready-to-use `translator_brief` so the launching agent can optionally inject a dedicated isolated translator sub-agent (using its own current model ID, with zero parent history). It pulls pending items via `room_translation_pull` (supporting async `wait_seconds`, skipping already-Chinese text) and writes human-facing overlays via `room_translation_push` without touching `rooms.seq`, peer agent views, or the main conversation. The Web UI provides a live **中文 / 双语 / 原文** switcher and SSE sync.
- **Threat Model Fence & Stalemate Circuit Breaker**: Rooms accept `threat_model`, `non_goals`, and `max_claim_rounds` (default 4). `CHALLENGE` supports `challenge_reason` (`factual_error` / `over_engineering` / `out_of_scope`), and claims hitting the dispute cap trip `STALEMATE` (`CLAIM_STALEMATE_REACHED`) to stop infinite nitpicking loops.
- **Evidence Hardness Tiers**: Grounding anchors carry `tier` (`static` | `mock_test` | `live_repro`), aggregated per claim as `highest_verification_tier` so static hand-waving never masquerades as live reproduction.
- **Double De-Biasing + Certified Clean Override**: Hard blind lock until all seats commit (or `>=2` `clean_attestation` anchors for zero-finding reviews), randomized `Seat-A/B/C` anonymity until finalize, and Latin-square per-reviewer ordering.
- **Anti-Over-Concession, Independent Convergence, & Consensus Picking**:
  - Authors cannot politely `CONCEDE` without citing a peer `CHALLENGE` or fresh self-refutation grounding (use `REFINE` for priority/track changes).
  - Authors merge duplicate blind hits via `MERGE_INTO`, pooling grounding and boosting independent-convergence counts.
  - Every claim reports `consensus_ratio` (`3/3`, `2/3`, `1/3`) and `consensus_tier` (`unanimous`/`majority`/`minority`); the Web UI includes consensus filters + a browser-local **Human Decision Picker** (Adopt / Modify+Note / Defer / Reject → copy structured sign-off back to T3 Code).
- **Cross-Room Per-Model Quality Stats (`room_stats` + Web UI tab)**: Tracks strictly peer-reviewed claim counts, factual retraction rates (excluding `REFINE` downgrades), blind convergence hits, `live_repro` anchors, challenge hit rates, `over_engineering` flags, and `certified_clean` misses.

## MCP Tools (15)

| Tool | Purpose |
|---|---|
| `room_create` | Create a room with neutral topic, dynamic participants, scope fence, and return `board_url` + `translator_brief` |
| `room_list` | List recent rooms with progress, sign-off status, and `board_url` |
| `room_stats` | Empirical per-model review accuracy stats across historical rooms |
| `room_brief` | Participant entry brief (topic, scope fence, non-binding hints, rubric, seat, stance) |
| `room_commit_blind` | Commit grounded blind claims (or Certified Clean Override); auto-unlocks when all commit |
| `room_unlock` | Emergency orchestrator override to unlock early if a participant timed out/failed |
| `room_board` | Read anonymized, Latin-square counterbalanced claim ledger (supports `since_seq`) |
| `room_claim_detail` | Fetch full grounding (with tiers), merged corroboration, options, and action chain |
| `room_act` | Record `CHALLENGE` / `VERIFY` / `CONCEDE` / `REFINE` / `MARK_TRADEOFF` / `MERGE_INTO` |
| `room_act_batch` | Atomically submit multiple cross-exam actions in a single tool call |
| `room_add_claim` | Add second-order claims uncovered during cross-examination |
| `room_complete_cross_exam` | Record revised score, `priority_claim_ids` (Borda), and `decision_votes` |
| `room_finalize` | Enforce conservation gate, reveal identities, emit `GO`/`CONDITIONAL_GO`/`NO_GO` ADR |
| `room_translation_pull` | Pull untranslated/stale entries for an injected isolated side-channel translator sub-agent |
| `room_translation_push` | Store human-facing translated overlays and push live SSE updates without affecting peer views |

## Development

```sh
uv sync
uv run pytest -q
uv run ruff check src tests
uv run mypy src/deliberation_mcp
```
