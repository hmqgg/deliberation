---
name: deliberation-orchestrator
description: Lightweight procedure for coordinating heterogeneous LLMs on the deliberation-mcp shared blackboard.
---

# Deliberation Orchestrator Guide

`deliberation-mcp` is a neutral shared blackboard (mechanism only). You (the calling orchestrator) decide the prompting, language, focus, and engineering preferences from the target repository's own context/memory.

## Quick Flow

1. **Open Room**. Resolve any pending model choices or substitutions first. Use the same ordered list for `room_open(title, topic, participants, blind=True, anonymous=True, require_review=True, guidelines="")` and dispatch. Confirm the receipt has `require_review=true`.
   - Copy each exact dispatch ID, including any version, into `model`. Never use shorthand or placeholders. Include `effort` when known. Omit `id` for a random NATO callsign or supply a unique custom ID.
   - Match the returned `participants` to the input by position, even for repeated models. Pass each agent its exact returned `participant_id`. Anonymous seat labels are shuffled separately.
   - Share `board_url` with the human immediately so they can watch live progress.
   - Pass `blind=False` for immediate open Q&A, or keep `blind=True` (default) for independent first-pass views.
   - State the decision to make in `topic`. Share hard constraints and pointers to verifiable material in `guidelines`. Keep any preferred answer private during the independent pass.
2. **Dispatch Participants (Single-Session Default)**:
   - Launch all participants in parallel **once** in isolated contexts with their `room_id`, `participant_id`, and whatever task framing/language/preferences fit the current repo.
   - Keep each participant in the same session from independent pass through peer discussion (avoid exiting after `room_post` and cold-starting a second wave of subagents, which wastes time re-reading the codebase and rebuilding context).
   - Inside that single session, each participant runs:
     1. **Independent Pass (`blind=True`)**: call `room_read(room_id, participant_id)` → investigate → call `room_post(room_id, participant_id, items=[...], summary=...)`.
     2. **Wait for Unlock & Full Public Read**:
        - If the `room_post` receipt still reports `phase="blind"`, do **not** exit — loop `room_read(room_id, participant_id, since_seq=0, wait_seconds=45)` until `phase="open"` (retrying on `timed_out=True` up to a bounded cap, e.g. 8–10 retries, so a stalled peer cannot block forever). When the room unlocks during the wait, `room_read` automatically returns the full public board.
        - If the `room_post` receipt already reports `phase="open"` (final seat), immediately call `room_read(room_id, participant_id, since_seq=0)` to fetch the full board.
     3. **Peer discussion (`open`)**. Read the full board and save `cursor = read_resp["seq"]`. Include these instructions in every dispatch.
        - Each independent point needs one peer check. In the public `participants` order, skip excluded seats and wrap around. If `your_seat` follows a point's `author.seat`, check it unless another peer has already done so substantively. Apply this to new points too. Review merged ideas together on the surviving point and skip withdrawn ones.
        - State the premise you tested, what you found and how it affects the choice. Use a concrete example, source or counterexample. A `comment` can verify a point without voting. For `agree` or `question` to count as candidates, include a supporting source in `refs`. Skip repetitive endorsements and forced objections.
        - One reply can check several points. Explain each link and put the extra IDs in `refs`, e.g. `["P2","P5"]`. Address consequential objections to your work directly, citing the objection ID in `refs`, e.g. `["R4"]`. Look beyond alerts for counterexamples in ordinary comments.
        - Batch replies on the relevant points with `room_reply(room_id, participant_id, replies=[...], done=True, summary=...)`. Use `room_post` for genuinely new points. Put fresh evidence, counterexamples and revisions in numbered points or replies so peers can see and cite them. Update any stale summary when you revise your view.
        - A summary alone can be overwritten and leaves peers' `done` intact. A new point or reply clears it. Pass without replies when there is nothing to add. `done=True` means you have read the latest peer entry and have nothing further for now. Disagreement can stand.
     4. **Follow-Up Loop (until everyone has passed on the latest entry)**: repeat, using the latest non-timeout read or your own write receipt:
        - **Exit** on closure or when `progress.done == progress.participants_total` (also `progress.all_done` in reply receipts).
        - **After a write**, check the receipt's `done`. If false, immediately read with `since_seq=cursor` to catch concurrent entries.
        - **After a read**, consume `new_entries` (or `points` for a full snapshot) and save the returned `seq`. If your `is_self` row has `done=false`, answer material changes or pass with `room_reply(room_id, participant_id, done=True)`.
        - **While done**, call `room_read(room_id, participant_id, since_seq=cursor, wait_seconds=45)`. With a positive cursor, the server waits through your own writes and intermediate passes until a peer adds content, everyone passes, the snapshot resets or the room closes. On timeout retry the same read without writing. Exit after a small cap of consecutive timeouts (e.g. 3).
        - `needs_your_reply` lists only unread challenges/questions on points you authored. Use it to prioritize, never as an exit test. A retry can replay the full text after the alert has cleared. Replies on points you challenged and `refine` / `comment` counter-proposals do not appear there.
3. **Check coverage before closing**, even when everyone is done. Read `final = room_read(room_id, since_seq=0)` without a participant ID. Use the actual text of the public threads.
   - Start with `final.coverage.missing`. Inspect `coverage.candidates` for every other active point. Select one peer reply per point in `evidence` only if it tests the premise as finally proposed. A bare endorsement, a repeated claim or a check made obsolete by a revision leaves a gap. Seat completion, blind overlap and stance counts alone establish no review.
   - Check every `coverage.objections` entry and any material counterexample in a comment or refinement. Link each objection to a later, substantive response from another seat. If it remains unresolved, record the specific reason and its impact on the decision in `unresolved`. A reply can address a concern even when the reviewer still disagrees.
   - **Follow up only on gaps.** Batch missing IDs and a specific question for one available peer per point, or the author for a missing response. Resume the relevant sessions if they exited. Ask them to read the latest board, reply once on those IDs and return. Re-read and check any changes. Avoid restarting the full panel or soliciting votes from every pending seat.
   - Call `room_unlock` only for a failed or stalled blind seat. Check that a peer will remain available. If no independent check is possible, keep the room open and give the user a provisional decision naming the uncovered IDs and why. Record other material missing perspectives in the summary.
4. **Decide and deliver**. Keep scoring criteria and tags out of the topic, guidelines and participant prompts.
   - Check the proposed decision against the actual discussion, including refinements, withdrawals and remaining objections. Treat stance counts as pointers. Request an independent read-only check before closing only if a specific counterexample could change the decision and the chair cannot resolve it directly.
   - Record the choice, implementation constraints, decisive P/R references and remaining uncertainty. Name any reply that changed the decision or ruled out a risk. If the original choice held, say why.
   - Only the chair calls `room_close(room_id, decision=..., summary=..., review={"seq": final["seq"], "evidence": {"P1":"R2", "R2":"R5"}, "unresolved": {"R7":"No mobile trace. Limit rollout to desktop."}})`. Replace example IDs with actual links. A reason can cover an objection only. Retain the final anonymous snapshot for any later assessment.
   - On `STALE_REVIEW`, read again and check what changed before retrying. On `REVIEW_INCOMPLETE`, inspect the returned IDs and fill only those gaps. Deliver the decision immediately after a successful close. Keep optional annotation off the delivery path.
5. **Annotate when useful**. Use the saved snapshot and final decision for the evidence checks below. For independent review, provide that material without identities and request candidate tags, P/R references and uncertainties. The chair verifies the evidence and calls `room_close(room_id, point_tags=...)` separately. A failed annotation can be corrected and retried without changing the delivered decision.

## Optional evidence checks

Check each outcome separately. Omit unknown results. When updating an already closed room, include every tag to keep on each listed point.

- **Independent overlap**. Compare each blind point with the other seats' original blind submissions. Mark matching points `blind_overlap` on both sides, or `no_blind_overlap` after checking and finding none. Later agreement alone cannot establish independent overlap. Merges of distinct blind authors already supply evidence.
- **Effective corrections**. Trace the peer reply that prompted a concrete change to the author's response or the revised decision. Return the original point ID and the relevant reply IDs as evidence. Attach `corrected_by:R3` to the exact point R3 addressed, one tag per contributing reply. A proposal can survive the correction. Use `no_correction` only after verifying no correction resulted.
- **Adoption**. Compare the proposal with the delivered decision. Mark a clear outcome `adopted` (including revisions that retain its core) or `not_adopted`. Leave silence or an unresolved decision untagged. Keep any `factual_error` and freeform observations grounded in the peer exchange.

## Turn & Cursor Discipline

- **First open read is full**: after unlock, always pass explicit `since_seq=0` on the first public read to get the whole board.
- **Idempotent writes**: give each logical `room_post` and `room_reply` its own `client_msg_id`. After a lost response, retry the same call with the same ID and payload to recover its receipt. Use a fresh ID for the next write.
- **Read cursor**. Advance `since_seq` only from a consumed, non-timeout `room_read` response. Keep that position across writes, timeouts and lost responses so a retry can replay missed entries.
- **Chair observes anonymously**: omit `participant_id` when the orchestrator reads, so it never counts as a seat's presence or moves a seat's read cursor.
- **Split-round fallback trigger**: if a host must use separate Round 1 / Round 2 subagents, advance as soon as the final seat's `room_post` receipt reports `phase="open"` instead of polling.
