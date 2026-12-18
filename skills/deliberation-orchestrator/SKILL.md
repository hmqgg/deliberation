---
name: deliberation-orchestrator
description: Lightweight procedure for coordinating heterogeneous LLMs on the deliberation-mcp shared blackboard.
---

# Deliberation Orchestrator Guide

`deliberation-mcp` is a neutral shared blackboard (mechanism only). You (the calling orchestrator) decide the prompting, language, focus, and engineering preferences from the target repository's own context/memory.

## Quick Flow

1. **Open Room**: Resolve any pending model choices or substitutions first. Use the same ordered list for `room_open(title, topic, participants, blind=True, anonymous=True, guidelines="")` and dispatch.
   - Copy each exact dispatch ID, including any version, into `model`. Never use shorthand or placeholders. Include `effort` when known. Omit `id` for a random NATO callsign or supply a unique custom ID.
   - Match the returned `participants` to the input by position, even for repeated models. Pass each agent its exact returned `participant_id`. Anonymous seat labels are shuffled separately.
   - Share `board_url` with the human immediately so they can watch live progress.
   - Pass `blind=False` for immediate open Q&A, or keep `blind=True` (default) for independent first-pass views.
   - Keep `topic` clear and neutral; put any shared constraints in `guidelines` if needed.
2. **Dispatch Participants (Single-Session Default)**:
   - Launch all participants in parallel **once** in isolated contexts with their `room_id`, `participant_id`, and whatever task framing/language/preferences fit the current repo.
   - Keep each participant in the same session from independent pass through peer discussion (avoid exiting after `room_post` and cold-starting a second wave of subagents, which wastes time re-reading the codebase and rebuilding context).
   - Inside that single session, each participant runs:
     1. **Independent Pass (`blind=True`)**: call `room_read(room_id, participant_id)` → investigate → call `room_post(room_id, participant_id, items=[...], summary=...)`.
     2. **Wait for Unlock & Full Public Read**:
        - If the `room_post` receipt still reports `phase="blind"`, do **not** exit — loop `room_read(room_id, participant_id, since_seq=0, wait_seconds=45)` until `phase="open"` (retrying on `timed_out=True` up to a bounded cap, e.g. 8–10 retries, so a stalled peer cannot block forever). When the room unlocks during the wait, `room_read` automatically returns the full public board.
        - If the `room_post` receipt already reports `phase="open"` (final seat), immediately call `room_read(room_id, participant_id, since_seq=0)` to fetch the full board.
     3. **Peer Discussion (`open`)**: record `cursor = read_resp["seq"]`, review peers' points, and call `room_reply(room_id, participant_id, replies=[...], done=True, summary=...)` using `agree`, `challenge`, `refine`, `question`, `withdraw`, `merge_into`, or `comment` (and `room_post` only for genuinely new points).
        - `done=True` means "I have read everything so far and have nothing more for now". It is not agreement and never locks you out.
        - The server clears every other seat's `done` whenever a seat writes a new point or reply, and ignores `done=True` until you have read the newest entry by another seat.
     4. **Follow-Up Loop (until everyone has passed on the latest entry)**: repeat, using the latest non-timeout read or your own write receipt:
        - **Exit** when `phase="closed"` or `progress.done == progress.participants_total`. Every seat has then read the newest entry and passed after it.
        - **Your `done` is false** (your `is_self` row in `participants`, or the receipt's `done`): read that response's `new_entries` and answer with `room_reply` / `room_post`. If you have nothing to add, send a bare pass `room_reply(room_id, participant_id, done=True, summary=...)` with no replies. A pass can leave a disagreement standing; name it in `summary`.
          - If the receipt reports `progress.all_done`, exit.
          - If the receipt reports `done=false`, a peer wrote after your last read: call `room_read(room_id, participant_id, since_seq=cursor)` immediately (no wait) and loop.
        - **Your `done` is true**: wait with `room_read(room_id, participant_id, since_seq=cursor, wait_seconds=45)`.
          - On a non-timeout response, set `cursor = resp["seq"]`, even when it only echoes your own entries (your write advanced `seq`), and loop.
          - On `timed_out=True`, keep `cursor` and the last known progress (every change to `done` advances `seq` and would have woken you) and wait again. Exit after a small cap of consecutive timeouts (e.g. 3) so a vanished peer cannot hold you.
        - `needs_your_reply` lists only unread challenges/questions on points you authored. Use it to prioritize, never as an exit test: replies on points you challenged and `refine` / `comment` counter-proposals do not appear there.
3. **Fallback & Targeted Follow-Up (Only When Needed)**:
   - Call `room_unlock` only if a seat fails or stalls during blind commit.
   - Before closing, read the room: any seat with `done=false` has not passed on the newest entries (it exited early, errored, or hit its wait cap). Either dispatch a targeted follow-up for that seat or record in `summary` which entries it did not answer.
   - If a host runtime cannot run long-lived turns, fall back to split Round 1 → Round 2 dispatches (launching Round 2 immediately when the final seat's `room_post` receipt reports `phase="open"`).
4. **Close**:
   - Call `room_close(room_id, decision=..., summary=..., point_tags=...)` to reveal identities and get a concise Markdown digest for the human.
   - **Post-hoc `point_tags` discipline** (freeform tags, with `factual_error` and `blind_overlap` recognized by `room_stats`):
     - **Never prime or intervene**: Do NOT mention `point_tags` or preset tag names in `room_open`, `guidelines`, or reviewer dispatch prompts, and do not steer discussion to produce tags.
     - **Ground strictly in peer exchange**: Attach a tag to `P*` at `room_close` ONLY when peer replies/challenges in the room explicitly established it (e.g. peers established a factual error or noted blind-round overlap) — never from the Chair's unilateral solo judgment. Omit `point_tags` when none arose.

## Turn & Cursor Discipline

- **First open read is full**: after unlock, always pass explicit `since_seq=0` on the first public read to get the whole board.
- **Idempotent writes**: give each logical `room_post` and `room_reply` its own `client_msg_id`. After a lost response, retry the same call with the same ID and payload to recover its receipt. Use a fresh ID for the next write.
- **Cursor = consumed read, not write receipt**: store the `seq` of the non-timeout `room_read` response you actually received and consumed, and pass that as the next `since_seq`. Never use a `room_post`/`room_reply` receipt `seq` as the cursor (it can skip peers' concurrent entries), and never advance the cursor on a `timed_out=True` response.
- **Bounded wait (`wait_seconds`)**: `room_read(..., wait_seconds=N)` (default `0`, capped at `45`) blocks inside one call until the blind round unlocks (then returns the full board), `seq` moves past `since_seq` (a new entry, a bare pass, or your own write), or the room closes. On timeout it returns `{"changed": false, "timed_out": true, "seq": ...}` with no side effects. Retry with the same `since_seq` up to your retry cap.
- **Chair observes anonymously**: omit `participant_id` when the orchestrator reads, so it never counts as a seat's presence or moves a seat's read cursor.
- **Split-round fallback trigger**: if a host must use separate Round 1 / Round 2 subagents, advance as soon as the final seat's `room_post` receipt reports `phase="open"` instead of polling.
