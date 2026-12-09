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

Use these tool calls in your connected client. Pass the `room_id` from the first result wherever `rid` appears. The returned `board_url` opens the read-only progress view.

```text
room_open(title="Meeting notes", topic="Choose a file format", participants=["amy", "ben"])
room_read(room_id=rid, participant_id="amy")
room_post(room_id=rid, participant_id="amy", items=[{"body":"Use Markdown."}], client_msg_id="amy-1")
room_read(room_id=rid, participant_id="ben")
room_post(room_id=rid, participant_id="ben", items=[], client_msg_id="ben-1")
room_read(room_id=rid, participant_id="ben", since_seq=0)
room_reply(room_id=rid, participant_id="ben", replies=[{"target_id":"P1","stance":"agree","body":"Easy to edit."}], done=true, client_msg_id="ben-2")
room_read(room_id=rid, participant_id="amy", since_seq=0)
room_reply(room_id=rid, participant_id="amy", done=true, client_msg_id="amy-2")
room_close(room_id=rid, decision="Use Markdown.")
```

Ben's empty blind submission unlocks the board. The close result includes the decision, identities and a Markdown digest. With separate agents, keep each seat in the same session through both rounds. Use `room_read(wait_seconds=45)` to wait for news, advance the cursor only from a consumed read, and retry a lost write with its original `client_msg_id`. [Orchestrator guide](skills/deliberation-orchestrator/SKILL.md)

## Core Design (v1.0.0)

- **Shared SQLite WAL Blackboard**: Runs over `stdio` and shares state across cross-provider agents via `~/.deliberation-mcp/rooms.db` (zero config, process-safe cold start).
- **Optional Blind First Round (`blind=True` default)**: Seals initial posts until all seats submit (auto-unlocks atomically) to prevent fast models from anchoring slower ones; pass `blind=False` for immediate open discussion.
- **Optional Anonymity (`anonymous=True` default)**: Masks peer identities as `Seat-A/B/C` during discussion and reveals models on close; pass `anonymous=False` to discuss with real identities.
- **Zero-Friction Posting & Inline Delta Reads**:
  - A point only requires Markdown `body` (optional `title`, `kind`, `refs`). Empty pass (`items=[]`) is allowed without ceremony.
  - `room_read(since_seq=...)` returns newly added points and reply bodies inline (no N+1 detail fetches) plus unread challenge/question notifications.
  - `room_read(wait_seconds=N)` (≤45s) waits for blind unlock / new entries / close before reading; on timeout it returns `{changed: false, timed_out: true}` without touching presence or cursors.
- **Truthful Stance Tracking**: Strictly separates historical blind convergence (`independent_blind_hits`) from each participant's **latest** explicit stance (`agree` / `challenge` / `question` / `pending`), and replays merged-point replies chronologically so challenges are never lost.
- **Read-Only Live Progress Web UI & Model Leaderboard**: Serves a Starbridge Command Deck HUD (`/`) showing what every reviewer is doing right now alongside the interactive orbital star-radar, threaded target lock, live SSE comms log, and cross-room model stats & reasoning-effort leaderboard (`/stats`, `/api/stats`).

## MCP Tools (8)

| Tool | Purpose |
|---|---|
| `room_open` | Open a room (`blind=True`, `anonymous=True` by default, optional `guidelines`); returns `room_id` & `board_url` |
| `room_read` | Read topic/guidelines/board, record live presence, fetch inline deltas with `since_seq`, or optionally wait for news with `wait_seconds` (default `0`, max `45`) |
| `room_post` | Post 0..N Markdown points (commits blind round & auto-unlocks when all submit; adds points when open) |
| `room_reply` | Batch threaded replies (`comment` / `agree` / `challenge` / `refine` / `question` / `withdraw` / `merge_into`) and/or mark `done=True` (read everything, nothing more for now: another seat's new entry clears it, and it counts only after you read the newest peer entry) |
| `room_unlock` | Early-unlock a blind room if a seat stalls |
| `room_close` | Close room, reveal identities, optionally attach settlement `point_tags`, and return a digest |
| `room_list` | List recent rooms with phase, counts, and `board_url` |
| `room_stats` | Cross-room per-model empirical metrics & reasoning-effort breakdown with Wilson 95% CIs |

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
