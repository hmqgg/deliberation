# deliberation-mcp

Zero-config, model-agnostic **Live Blackboard & Multi-LLM Discussion Room** MCP server with a lightweight read-only **Live Progress Web UI** (`http://127.0.0.1:43821`).

Designed as a pure mechanism for heterogeneous LLMs to share thoughts, challenge each other, align on trade-offs, and converge quickly — without forcing heavy audit forms, hardcoded rubrics, or orchestrator prompting policies onto callers.

Supports **macOS and Linux (POSIX), Python 3.12–3.14**. Distributed under the [MIT License](LICENSE).

## Quickstart

Install from this checkout with [uv](https://docs.astral.sh/uv/). Run `uv tool update-shell` if the tool directory is missing from your PATH.

```sh
git clone https://github.com/hmqgg/deliberation.git
cd deliberation
uv tool install --python 3.12 .
```

Choose a transport in your MCP client. With **stdio**, the client launches the command. Start Claude Code in the directory where you registered the server. [Claude Code MCP configuration](https://code.claude.com/docs/en/mcp)

```sh
claude mcp add --transport stdio deliberation -- deliberation-mcp
```

For VS Code, put the following in `.vscode/mcp.json`. If a GUI client cannot find the executable, use the absolute path printed by `command -v deliberation-mcp`. [VS Code MCP configuration](https://code.visualstudio.com/docs/agents/reference/mcp-configuration)

```json
{
  "servers": {
    "deliberation": { "type": "stdio", "command": "deliberation-mcp" }
  }
}
```

For **Streamable HTTP**, start the shared service and leave it running.

```sh
deliberation-mcp --http --host 127.0.0.1 --port 43821 --idle-seconds 0
```

Register it in Claude Code with `claude mcp add --transport http deliberation http://127.0.0.1:43821/mcp`, or use this VS Code configuration.

```json
{
  "servers": {
    "deliberation": { "type": "http", "url": "http://127.0.0.1:43821/mcp" }
  }
}
```

The service is designed for one trusted local user and has no authentication. Binding to `--host 0.0.0.0` exposes both the writable `/mcp` endpoint and `/healthz` (including the local database path) to the LAN.

### Try a two-seat room

Confirm every model choice before calling `room_open`. If a version or replacement is still undecided, wait. Copy the exact model ID you will dispatch, including any version, into `model`. Never use shorthand or placeholders. The leaderboard groups by the registered IDs and cannot infer later changes.

Each participant must be an object with a nonblank `model`. Supply reasoning strength separately in `effort` when known. The server rejects plain strings and ID-only objects but cannot verify IDs against your provider's catalog.

Omit `id` to draw a random [NATO callsign](https://nato.int/en/about-us/nato-history/history-by-theme/symbols-of-nato/nato-phonetic-alphabet) such as `ECHO`. To supply your own ID, use e.g. `{"id":"amy","model":"model-a"}`. IDs are unique within a room ignoring case. Custom IDs are reserved first. If the 26 callsigns run out, supply additional custom IDs outside the alphabet.

`room_open` returns `participants` in **input order**, even when two seats use the same model. Use each returned `participant_id` exactly as given. Anonymous seat labels are shuffled independently. The returned `board_url` opens the read-only progress view.

```text
room = room_open(title="Meeting notes", topic="Choose a file format", require_review=true,
                 participants=[{"model":"model-a","effort":"high"}, {"model":"model-b"}])
rid = room.room_id
first = room.participants[0].participant_id
second = room.participants[1].participant_id
room_read(room_id=rid, participant_id=first)
room_post(room_id=rid, participant_id=first, items=[{"body":"Use Markdown."}], client_msg_id="first-1")
room_read(room_id=rid, participant_id=second)
room_post(room_id=rid, participant_id=second, items=[], client_msg_id="second-1")
room_read(room_id=rid, participant_id=second, since_seq=0)
room_reply(room_id=rid, participant_id=second, done=true, client_msg_id="second-2",
           replies=[{"target_id":"P1","stance":"comment","body":"I round-tripped the sample through both editors. Headings and lists survived."}])
room_read(room_id=rid, participant_id=first, since_seq=0)
room_reply(room_id=rid, participant_id=first, done=true, client_msg_id="first-2")
final = room_read(room_id=rid, since_seq=0)
room_close(room_id=rid, decision="Use Markdown.", review={"seq":final.seq,"evidence":{"P1":"R1"}})
```

The second seat's empty blind submission unlocks the board. The close result includes the decision, identities and a Markdown digest. With separate agents, keep each seat in the same session through both rounds. Use `room_read(wait_seconds=45)` to wait for news, advance the cursor only from a consumed read, and retry a lost write with its original `client_msg_id`. [Orchestrator guide](skills/deliberation-orchestrator/SKILL.md)

### Checking discussion coverage

`all_done` means the active seats have finished for now. A room can reach it with zero replies. The orchestrator guide opens rooms with `require_review=true` so the chair must cite a peer check for each independent point before closing. The direct API defaults to `false` for compatibility. Existing rooms keep their original close behavior.

After unlock, a full `room_read(since_seq=0)` includes `coverage`. The chair reads without a participant ID and inspects three fields.

| Field | How to use it |
|---|---|
| `missing` | Ask one other seat to check each listed point. Merged points share one thread. Withdrawn points drop out. |
| `candidates` | Inspect the linked replies and choose one that actually checks the final premise. A reply can cover other points explicitly named in its `refs`, such as `["P2"]`. |
| `objections` | Each challenge or question maps to its point until that reviewer agrees or withdraws. Check for a response even on an agreed point. |

A peer's `comment`, `refine` or `challenge` is a candidate. An `agree` or `question` also needs a reference beyond local P/R IDs. Self-edits, merges and votes alone cannot supply a check. The chair judges the content and requests targeted follow-up if a candidate is superficial or outdated. The server checks authorship, references and ordering.

For example, R2 checks P1, R5 responds to R2, and R7 remains unresolved. Send this object as `review` to `room_close` using the sequence of the snapshot you checked.

```json
{
  "seq": 18,
  "evidence": {"P1": "R2", "R2": "R5"},
  "unresolved": {"R7": "No mobile trace was available. Limit the rollout to desktop."}
}
```

Each response must come later from another seat in the same thread or cite the objection's exact R ID in `refs` across threads. Include material objections raised in comments or refinements too. Only an objection can carry an unresolved reason. If no peer can check a point, report the gap and keep the reviewed room open.

`REVIEW_INCOMPLETE` lists outstanding IDs. On `STALE_REVIEW`, read the latest snapshot and check the changes. Failed checks leave the room open and anonymous seats masked. A successful close preserves the review in the digest, full reads and the read-only viewer. Later tags leave those links intact.

The first startup upgrades older databases to SQLite schema version 4. Upgrade all processes sharing the file together. Older binaries reject a newer schema.

## Core Design (v2.1.0)

- **Shared SQLite WAL Blackboard**: Runs over `stdio` and shares state across cross-provider agents via `~/.deliberation-mcp/rooms.db` (zero config, process-safe cold start).
- **Optional Blind First Round (`blind=True` default)**: Seals initial posts until all seats submit (auto-unlocks atomically) to prevent fast models from anchoring slower ones; pass `blind=False` for immediate open discussion.
- **Optional Anonymity (`anonymous=True` default)**: Masks peer identities as `Seat-A/B/C` during discussion and reveals models on close; pass `anonymous=False` to discuss with real identities.
- **Zero-Friction Posting & Inline Delta Reads**:
  - A point only requires Markdown `body` (optional `title`, `kind`, `refs`). Empty pass (`items=[]`) is allowed without ceremony.
  - `room_read(since_seq=...)` returns new points and replies inline. In open discussion, an active seat's cursor is capped at its previous read position. A delta reports the actual starting position in `since_seq`. A positive cursor reset to a full snapshot returns `cursor_reset=true` and `points`. After a lost response, retry from the last read you actually processed.
  - `room_read(wait_seconds=N)` (≤45s) waits for unlock, a sequence change or closure. In open discussion, a seat marked done with a positive read cursor waits through its own writes and intermediate passes. Peer entries, the final active seat's pass, a snapshot reset or closure wake it. Once you read the final pass, waiting at that cursor blocks again until a change or timeout. For every change, use an immediate read or observe without a participant ID.
  - A timeout returns `{changed: false, timed_out: true}` without updating presence or read positions. Keep the same cursor. New points and replies clear peers' `done`, while a summary alone leaves it unchanged.
- **Truthful Stance Tracking**: Strictly separates historical blind convergence (`independent_blind_hits`) from each participant's **latest** explicit stance (`agree` / `challenge` / `question` / `pending`), and replays merged-point replies chronologically so challenges are never lost.
- **Read-Only Live Progress Web UI & Model Leaderboard**: Serves a Starbridge Command Deck HUD (`/`) showing what every reviewer is doing right now alongside the interactive orbital star-radar, threaded target lock, live SSE comms log, and cross-room model stats & reasoning-effort leaderboard (`/stats`, `/api/stats`).

## MCP Tools (8)

| Tool | Purpose |
|---|---|
| `room_open` | Open a room with a `model` per participant and optional `id` and `effort`. Use `require_review` for checked closure. Returns `room_id`, `board_url` and assigned IDs in input order. |
| `room_read` | Read topic/guidelines/board, record live presence, fetch inline deltas with `since_seq`, or optionally wait for news with `wait_seconds` (default `0`, max `45`) |
| `room_post` | Post 0..N Markdown points (commits blind round & auto-unlocks when all submit; adds points when open) |
| `room_reply` | Batch threaded replies (`comment` / `agree` / `challenge` / `refine` / `question` / `withdraw` / `merge_into`) and/or mark `done=True` (read everything, nothing more for now: another seat's new entry clears it, and it counts only after you read the newest peer entry) |
| `room_unlock` | Early-unlock a blind room if a seat stalls |
| `room_close` | Check `review` when required or supplied, reveal identities, optionally attach settlement `point_tags`, and return a digest |
| `room_list` | List recent rooms with phase, counts, and `board_url` |
| `room_stats` | Same-room comparisons, adoption, corrections and raw metrics by model and reasoning effort |

## Environment

| Variable | Default | Effect |
|---|---|---|
| `DELIBERATION_DB_PATH` | `~/.deliberation-mcp/rooms.db` | Shared SQLite file. An explicit `--db` takes precedence. |
| `DELIBERATION_HOST` | `127.0.0.1` | HTTP bind address. The automatic viewer requires IPv4 loopback. If unavailable, room tools return a null `board_url`. |
| `DELIBERATION_PORT` | `43821` | HTTP port. The automatic viewer tries another available port if needed. |
| `DELIBERATION_DISABLE_VIEWER` | unset | `1`, `true` or `yes` disables automatic viewer startup and discovery in stdio mode. |
| `DELIBERATION_PUBLIC_URL` | unset | Base URL for returned board links. Set this when an existing service serves the same database. |
| `DELIBERATION_VIEWER_IDLE_SECONDS` | `1800` | Idle timeout for `deliberation-ui` and the auto-started viewer. For `deliberation-mcp --http`, use `--idle-seconds` (default `0`, runs indefinitely). |

## Reading the results

The leaderboard groups seats by the registered model ID, with a breakdown by effort. Points from legacy seats missing a model still count toward overall totals. Their callsigns never appear as models.

### Comparing models

The leaderboard ranks models by `relative_support_pp`. In each closed room, subtract the support rate of all other active models combined from the model's own rate. Average these differences with equal weight per room. A score of +10 pp means 10 percentage points above peers. An effort row uses only that effort for its own rate and excludes **all** seats of the same model from its peers.

`relative_contested_pp` uses the same calculation for disputes. Lower values mean fewer disputes than peers. Support counts agreed points. Disputes count outstanding challenges, withdrawals and factual errors. An open point with only questions or comments counts in the denominator of both rates and neither numerator.

Both sides need reviewed points for a room to count. Models below `min_sample_threshold` comparable points follow larger samples. Models without comparable rooms are unranked. Hover over either difference for the room averages and the raw pooled rate with its Wilson 95% interval. The API retains `agreement_rate`, `contested_rate` and `peer_approval_rate`.

Expand a model row to see `blind_overlap_rate`, a measure of how often independent reviewers raised the same idea. It has no effect on ranking. The detail shows overlap among checked blind points and the number checked out of all blind points. A merge involving different blind authors or a `blind_overlap` tag establishes overlap. Use `no_blind_overlap` for a checked point with no match. Later corrections or withdrawal leave the original overlap intact. The API retains the older `blind_hit_rate` and `challenge_upheld_rate` fields for compatibility.

### Recording outcomes

The chair can deliver a decision before assessing outcomes. For anonymous assessment, keep the final observer snapshot before closing. If the decision kept P1 after a correction prompted by R3 and dropped P2, the chair can add tags separately.

```python
room_close(room_id=rid, decision=decision, summary=summary, review=review)

# Optional follow-up after delivery
room_close(room_id=rid, point_tags={
    "P1": ["adopted", "corrected_by:R3"],
    "P2": ["not_adopted", "no_correction"],
})
```

- `adoption_rate` counts adopted points among points with an explicit adoption result. A disputed or revised proposal can still be adopted when its core survives in the decision.
- `effective_correction_rate` measures how often a reviewer's input led to a correction. Each reviewer gets one opportunity per assessed point they challenged, questioned, refined or commented on before withdrawal. Credit the specific peer reply on the original point, even after a merge. Multiple `corrected_by:R…` tags can credit different reviewers. Use `no_correction` only when the review established that none occurred.

Leave either outcome untagged when unknown. The API returns `null` for a rate without assessed examples, shown as **—** in the viewer. A tag-only `room_close` preserves the decision, summary and unlisted points. It replaces the full tag list for each listed point. You can still include tags in the initial close, but an invalid tag reference rolls back that whole call.

### Point status and timing

The board shows each point's supporting votes out of active seats and the number of open questions. A point can have `status="agreed"` as soon as a peer supports it. The room's convergence percentage counts active points with support from every active seat and zero open questions. Withdrawn and merged points contribute no votes to this percentage.

The leaderboard counts author withdrawals from final point status and factual errors from directly attached settlement tags (including historical aliases). A point can have both. The API retains the historical `withdrawn_points` and `withdrawal_rate` measures for reviewed points, which combine withdrawals and factual-error settlements. All original tag names remain visible in `tags_received`.

An author's withdrawal is terminal: stances posted afterwards stay in the thread but no longer change the point's derived stances or review status. Withdrawn or factual-error points earn no `peer_agrees_received`. A challenge counts in `challenges_upheld` when the challenged point (or the merged child it targeted) is withdrawn or tagged as a factual error, and the challenge still stood when that point's author replied or at settlement, so agreeing with the author's correction afterwards keeps the credit. Reply-mix metrics (`replies_total`, `agrees_issued`, `refines_issued`, `challenge_replies_issued` and their rates) count only replies to another seat's point, judged at reply time.

To compare speed fairly across projects of different sizes, `room_stats` also reports `relative_duration` (with `duration_samples` and raw `avg_duration_seconds` reference): in each closed room with at least two timed active seats, each seat's first-pass duration (blind submission, or first entry in open-only rooms, measured from `first_read_at` with fallback to room creation) is divided by the room's geometric mean and aggregated across rooms via geometric mean (`1.00` = room baseline, `< 1.00` faster, `> 1.00` slower).

## Development

```sh
uv sync
uv run pytest -q
uv run ruff check src tests
uv run mypy src/deliberation_mcp
```
