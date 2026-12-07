# deliberation-mcp

Zero-config, model-agnostic **Commit-Reveal + Adversarial Cross-Examination** MCP server designed for multi-LLM architecture design sign-offs (`design_signoff`) and codebase audits (`code_audit`) inside T3 Code (or any MCP-capable multi-agent orchestrator).

## Design Principles & Distilled Safeguards

Synthesizes battle-tested ideas from `karpathy/llm-council`, `consilium`, `pal-mcp-server`, `adversarial-review-skill`, and 2025–2026 multi-agent anti-conformity research — while keeping **zero configuration** and letting the host orchestrator (T3 Code) bring all models, roles, and tools:

- **Zero Configuration**: No `.env`, no API keys, no background daemon. Runs over `stdio` and shares state across cross-provider agents via a local SQLite WAL ledger (`~/.deliberation-mcp/rooms.db`, overridable via `DELIBERATION_DB_PATH`).
- **Model & Stance Agnostic**: All `participants` (`id`, `role`, `stance`, `model`) are supplied dynamically per room by the calling agent. Optional heterogeneous stances (`neutral` / `skeptic` / `red_team` / `advocate`) prevent groupthink cascades.
- **Hard Commit-Reveal + Certified Clean Override**: Peer claims are locked until every participant commits (or `room_unlock`). Empty blind reviews are permitted **only** with `>=2` grounded `clean_attestation` checks (blocks both lazy LGTM and forced nitpicking).
- **Double De-Biasing (Brand + Position)**: Seats are randomized (`Seat-A`, `Seat-B`, ...) until `room_finalize` AND `room_board` applies **Latin-square per-seat ordering** so different reviewers see rotated claim orders.
- **Anti-Sycophancy & Anti-Dropping**:
  - Every `Claim`, `CHALLENGE`, and `VERIFY` requires concrete `grounding` (`code_ref`, `scenario_trace`, `cmd_output`, `quantitative`, or `constraint_ref`) plus calibrated `confidence` (`0.0–1.0`).
  - Authors cannot politely `CONCEDE` their own claim without citing a peer `CHALLENGE` (`refuted_by_action_id`) or fresh self-refutation grounding — use `REFINE` to adjust severity/track when the fact still holds.
  - Authors merge duplicate blind findings via `MERGE_INTO`, recording **independent blind convergence** and pooling grounding without noisy duplicates or false retractions.
  - `room_finalize` enforces a **Claim Conservation Gate** (blocks silent dropping of unexamined `P0`/`P1` claims), separates **`correctness` / `architecture` / `quick_win`** tracks, computes **Peer-Only vs All-Seat Borda priority rankings** (exposing self-voting bias), tallies `DECISION` option votes, and prints **Anti-Conformity Telemetry**.

## Tools (12)

| Tool | Purpose |
|---|---|
| `room_create` | Create a room (`design_signoff` / `code_audit` / `custom`) with dynamic participants & stances |
| `room_list` | List recent rooms and progress |
| `room_brief` | Participant entry brief (topic, context paths, rubric, seat, stance, phase instructions) |
| `room_commit_blind` | Commit grounded blind claims (or Certified Clean Override); auto-unlocks when all commit |
| `room_unlock` | Orchestrator override to unlock early if a participant timed out/failed |
| `room_board` | Read anonymized, Latin-square counterbalanced claim ledger (incremental via `since_seq`) |
| `room_claim_detail` | Fetch full grounding, merged corroboration, decision options, and action chain |
| `room_act` | Record `CHALLENGE` / `VERIFY` / `CONCEDE` / `REFINE` / `MARK_TRADEOFF` / `MERGE_INTO` |
| `room_act_batch` | Atomically submit multiple cross-exam actions in a single tool call |
| `room_add_claim` | Add second-order claims uncovered during cross-examination |
| `room_complete_cross_exam` | Record revised score, `priority_claim_ids` (Borda), and `decision_votes` |
| `room_finalize` | Enforce conservation gate, reveal identities, emit `GO`/`CONDITIONAL_GO`/`NO_GO` Markdown ADR |

## Development

```sh
uv sync
uv run pytest -q
uv run ruff check src tests
uv run mypy src/deliberation_mcp
```
