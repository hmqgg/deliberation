# deliberation-mcp

Zero-config, model-agnostic **Commit-Reveal + Adversarial Cross-Examination** MCP server designed for multi-LLM architecture design sign-offs (`design_signoff`) and codebase audits (`code_audit`) inside T3 Code (or any MCP-capable multi-agent orchestrator).

## Design Principles

- **Zero Configuration**: No `.env`, no API keys, no background daemon. Runs over `stdio` and shares state across cross-provider agents via a local SQLite WAL ledger (`~/.deliberation-mcp/rooms.db`, overridable via `DELIBERATION_DB_PATH`).
- **Model & Role Agnostic**: The server knows nothing about specific LLMs or fixed personas. The calling orchestrator agent supplies `participants` (`id`, `role`, `model`) dynamically per room.
- **Hard Commit-Reveal (Blind Lock)**: Peer claims are sealed until every participant commits (or the orchestrator invokes `room_unlock`). Seats are randomized (`Seat-A`, `Seat-B`, ...) until `room_finalize` to prevent brand bias.
- **Anti-Sycophancy & Anti-Dropping Guards**:
  - Every `Claim`, `CHALLENGE`, and `VERIFY` requires concrete `grounding` (`code_ref`, `scenario_trace`, `cmd_output`, `quantitative`, or `constraint_ref`).
  - Authors cannot politely `CONCEDE` their own claim without citing a peer `CHALLENGE` (`refuted_by_action_id`) or providing fresh self-refutation grounding — use `REFINE` for priority/track changes when the fact still holds.
  - `room_finalize` enforces a **Claim Conservation Gate** (blocks silent dropping of unexamined `P0`/`P1` claims unless explicitly overridden) and renders a **Full Claim Disposition Ledger**.
  - **Multi-Track Output** (`correctness`, `architecture`, `quick_win`) ensures sub-half-day quick wins and unilateral minority findings are never drowned out by P0 outage risks.

## Tools

| Tool | Purpose |
|---|---|
| `room_create` | Create a room (`design_signoff` / `code_audit` / `custom`) with dynamic participants |
| `room_list` | List recent rooms and progress |
| `room_brief` | Participant entry brief (topic, context paths, rubric, seat, phase instructions) |
| `room_commit_blind` | Commit grounded blind review claims; auto-unlocks when all seats commit |
| `room_unlock` | Orchestrator override to unlock early if a participant timed out/failed |
| `room_board` | Read shared anonymized claim ledger (incremental via `since_seq`; locked in blind phase) |
| `room_claim_detail` | Fetch full grounding, decision options, and action chain for specific claim IDs |
| `room_act` | Record `CHALLENGE` / `VERIFY` / `CONCEDE` / `REFINE` / `MARK_TRADEOFF` |
| `room_add_claim` | Add second-order claims uncovered during cross-examination |
| `room_complete_cross_exam` | Record participant's revised score & summary (requires peer examination) |
| `room_finalize` | Enforce coverage gate, reveal true identities, emit `GO`/`CONDITIONAL_GO`/`NO_GO` Markdown ADR |

## Development

```sh
uv sync
uv run pytest -q
uv run ruff check src tests
uv run mypy src/deliberation_mcp
```
