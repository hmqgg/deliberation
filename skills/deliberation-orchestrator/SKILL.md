---
name: deliberation-orchestrator
description: Lightweight procedure for coordinating heterogeneous LLMs on the deliberation-mcp shared blackboard.
---

# Deliberation Orchestrator Guide

`deliberation-mcp` is a neutral shared blackboard (mechanism only). You (the calling orchestrator) decide the prompting, language, focus, and engineering preferences from the target repository's own context/memory.

## Quick Flow

1. **Open Room**: Call `room_open(title, topic, participants, blind=True, anonymous=True, guidelines="")`.
   - Share `board_url` with the human immediately so they can watch live progress.
   - Pass `blind=False` for immediate open Q&A, or keep `blind=True` (default) for independent first-pass views.
   - Keep `topic` clear and neutral; put any shared constraints in `guidelines` if needed.
2. **Round 1 (Independent Pass when `blind=True`)**:
   - Launch participants in parallel in isolated contexts with their `room_id`, `participant_id`, and whatever task framing/language/preferences fit the current repo.
   - Each participant calls `room_read(room_id, participant_id)` → investigates → calls `room_post(room_id, participant_id, items=[...], summary=...)`.
   - When all seats post, the room unlocks automatically into `open`. (Call `room_unlock` only if a seat fails.)
3. **Discussion & Alignment (`open`)**:
   - Participants call `room_read(room_id, participant_id)` (or `since_seq=...` for subsequent turns) to read peers' points and new replies inline.
   - Participants respond via `room_reply(room_id, participant_id, replies=[...], done=True, summary=...)` using `agree`, `challenge`, `refine`, `question`, `withdraw`, `merge_into`, or `comment`, and can add new points via `room_post`.
   - If `needs_your_reply` or the board shows unresolved challenges, optionally invoke another quick turn for the relevant seats.
4. **Close**:
   - Call `room_close(room_id, decision=..., summary=..., point_tags=...)` to reveal identities and get a concise Markdown digest for the human.
   - **Post-hoc `point_tags` discipline** (preset semantic tags: `over_engineering`, `over_defensive`, `factual_error`, `blind_overlap`; other freeform tags allowed):
     - **Never prime or intervene**: Do NOT mention `point_tags` or preset tag names in `room_open`, `guidelines`, or reviewer dispatch prompts, and do not steer discussion to produce tags.
     - **Ground strictly in peer exchange**: Attach a tag to `P*` at `room_close` ONLY when peer replies/challenges in the room explicitly established it (e.g. peers called out over-engineering/over-defensiveness, proved a factual error / author orally retracted, or noted blind-round overlap) — never from the Chair's unilateral solo judgment. Omit `point_tags` when none arose.

## Turn & Cursor Discipline

- **Advance on the last receipt**: when the final seat's `room_post` receipt reports `phase="open"`, the room has unlocked — start the open round immediately instead of polling.
- **First open read is full**: after unlock, make the first public read with explicit `since_seq=0` to get the whole board.
- **Cursor = consumed read, not write receipt**: store the `seq` of the `room_read` response you actually received and consumed, and pass that as the next `since_seq`. Never use a `room_post`/`room_reply` receipt `seq` as the cursor (it can skip peers' concurrent entries).
- **Chair observes anonymously**: omit `participant_id` when the orchestrator reads, so it never counts as a seat's presence or moves a seat's read cursor.
- **Optional bounded wait**: `room_read(..., wait_seconds=N)` (default `0`, capped at `45`) blocks inside one call until the blind round unlocks (then returns the full board), a new entry lands after `since_seq`, or the room closes. On timeout it returns `{"changed": false, "timed_out": true, "seq": ...}` with no side effects — just call again with the same `since_seq` if you want to keep waiting.
