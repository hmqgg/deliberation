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
   - Call `room_close(room_id, decision=..., summary=...)` to reveal identities and get a concise Markdown digest for the human.
