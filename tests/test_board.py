"""Core invariants and behavior tests for DiscussionBoard."""

from __future__ import annotations

import sqlite3
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

import pytest

from deliberation_mcp.board import (
    BoardError,
    DiscussionBoard,
    ParticipantInput,
    PostItem,
    ReplyItem,
)


def _board(tmp_path: Path) -> DiscussionBoard:
    return DiscussionBoard(tmp_path / "board.db")


def test_blind_lock_anonymity_presence_and_auto_unlock(tmp_path: Path) -> None:
    board = _board(tmp_path)
    created = board.open_room(
        title="Cache Design",
        topic="Compare write-through delete vs versioned keys.",
        participants=[
            ParticipantInput(id="alice", model="gemini-4-carbon", effort="high"),
            ParticipantInput(id="bob", model="gpt-6.2-astra", effort="max"),
        ],
        guidelines="Keep answers concise.",
    )
    rid = created["room_id"]
    assert created["phase"] == "blind"
    assert created["blind"] is True
    assert created["anonymous"] is True

    # Initial presence: waiting -> researching once alice calls read_room
    snap0 = board.get_viewer_snapshot(room_id=rid)
    assert all(p["state"] == "waiting" for p in snap0["participants"])

    alice_brief = board.read_room(room_id=rid, participant_id="alice")
    assert alice_brief["locked"] is True
    assert alice_brief["guidelines"] == "Keep answers concise."
    assert "points" not in alice_brief

    snap1 = board.get_viewer_snapshot(room_id=rid)
    states1 = {p["participant_id"]: p["state"] for p in snap1["participants"]}
    assert states1 == {"alice": "researching", "bob": "waiting"}

    # Alice posts 1 point; board stays locked and hides alice's point & post_count from bob
    p_alice = board.post(
        room_id=rid,
        participant_id="alice",
        items=[PostItem(body="Stale read race on write-through delete.", refs=["cache.py:42"])],
        summary="Found 1 race.",
    )
    assert p_alice["phase"] == "blind"
    assert p_alice["unlocked"] is False
    assert p_alice["created_ids"] == ["P1"]

    bob_brief = board.read_room(room_id=rid, participant_id="bob")
    assert bob_brief["locked"] is True
    assert bob_brief["your_posts"] == []
    # Peers are anonymized and do not leak post_count during blind phase
    peer_view = [p for p in bob_brief["participants"] if not p["is_self"]][0]
    assert peer_view["participant_id"] is None
    assert peer_view["post_count"] == 0
    assert peer_view["blind_summary"] == ""
    assert peer_view["state"] == "blind_submitted"

    # Double blind commit rejected
    with pytest.raises(BoardError, match="ALREADY_COMMITTED"):
        board.post(room_id=rid, participant_id="alice", items=[PostItem(body="extra")])

    # Bob passes with empty items=[] (zero friction, no attestation gate!) -> auto-unlocks
    p_bob = board.post(room_id=rid, participant_id="bob", items=[], summary="暂无补充意见")
    assert p_bob["phase"] == "open"
    assert p_bob["unlocked"] is True

    # Open board shows points while keeping peers anonymized until close
    open_view = board.read_room(room_id=rid, participant_id="bob")
    assert open_view["locked"] is False
    assert len(open_view["points"]) == 1
    assert open_view["points"][0]["author"]["seat"].startswith("Seat-")
    assert "participant_id" not in open_view["points"][0]["author"]


def test_open_mode_and_non_anonymous_options(tmp_path: Path) -> None:
    board = _board(tmp_path)
    created = board.open_room(
        title="Quick Q&A",
        topic="Should we split viewer.py?",
        participants=["alice", "bob"],
        blind=False,
        anonymous=False,
    )
    rid = created["room_id"]
    assert created["phase"] == "open"
    assert created["blind"] is False
    assert created["anonymous"] is False

    board.post(room_id=rid, participant_id="alice", items=[PostItem(body="Keep it in one file.")])
    view = board.read_room(room_id=rid, participant_id="bob")
    assert view["locked"] is False
    assert view["points"][0]["author"]["participant_id"] == "alice"


def test_c7_coauthor_later_challenge_never_shows_unanimous(tmp_path: Path) -> None:
    """Regression for C7: merged blind co-author who later challenges must appear in challenge, not agree."""
    board = _board(tmp_path)
    rid = board.open_room(
        title="Stance truthfulness",
        topic="Check latest stance vs historical blind hits.",
        participants=["a", "b", "c"],
        anonymous=False,
    )["room_id"]

    board.post(room_id=rid, participant_id="a", items=[PostItem(body="Issue X needs lock.")])
    board.post(room_id=rid, participant_id="b", items=[PostItem(body="Duplicate of Issue X.")])
    board.post(room_id=rid, participant_id="c", items=[])

    # B merges P2 into P1 -> independent_blind_hits=2, B starts agreeing with P1
    board.reply(
        room_id=rid,
        participant_id="b",
        replies=[ReplyItem(target_id="P2", stance="merge_into", merge_target_id="P1", body="Same issue.")],
    )
    # C agrees with P1
    board.reply(
        room_id=rid,
        participant_id="c",
        replies=[ReplyItem(target_id="P1", stance="agree", body="Confirmed.")],
    )
    mid = board.read_room(room_id=rid)["points"][0]
    assert mid["status"] == "agreed"
    assert mid["independent_blind_hits"] == 2
    assert len(mid["stances"]["agree"]) == 3
    assert mid["stances"]["challenge"] == []

    # Now B changes mind and challenges P1!
    board.reply(
        room_id=rid,
        participant_id="b",
        replies=[ReplyItem(target_id="P1", stance="challenge", body="Wait, lock already exists in caller.")],
    )
    after = board.read_room(room_id=rid)["points"][0]
    assert after["status"] == "contested"
    assert after["independent_blind_hits"] == 2  # Provenance preserved
    assert len(after["stances"]["agree"]) == 2
    assert len(after["stances"]["challenge"]) == 1
    assert any("[b]" in lbl for lbl in after["stances"]["challenge"])
    assert not any("[b]" in lbl for lbl in after["stances"]["agree"])


def test_c28_merge_cannot_launder_active_challenge(tmp_path: Path) -> None:
    """Regression for C28: active challenge on merged point carries onto canonical target."""
    board = _board(tmp_path)
    rid = board.open_room(
        title="Merge provenance",
        topic="Check challenge carry-over on merge.",
        participants=["a", "b", "c"],
        anonymous=False,
    )["room_id"]

    board.post(room_id=rid, participant_id="a", items=[PostItem(body="Point A")])
    board.post(room_id=rid, participant_id="b", items=[PostItem(body="Point B")])
    board.post(room_id=rid, participant_id="c", items=[])

    # C challenges P2, then B merges P2 into P1
    board.reply(
        room_id=rid,
        participant_id="c",
        replies=[ReplyItem(target_id="P2", stance="challenge", body="Factual issue in P2.")],
    )
    board.reply(
        room_id=rid,
        participant_id="b",
        replies=[ReplyItem(target_id="P2", stance="merge_into", merge_target_id="P1", body="Merging.")],
    )

    pts = {p["id"]: p for p in board.read_room(room_id=rid)["points"]}
    assert pts["P2"]["status"] == "merged"
    assert pts["P1"]["status"] == "contested"
    assert any("[c]" in lbl for lbl in pts["P1"]["stances"]["challenge"])
    assert any(r.get("from_point_id") == "P2" for r in pts["P1"]["replies"])


def test_incremental_read_includes_canonical_target_after_merge_and_child_replies(
    tmp_path: Path,
) -> None:
    """Merges (incl. chains) and later replies on merged children surface the canonical point in deltas."""
    board = _board(tmp_path)
    rid = board.open_room(
        title="Merge deltas",
        topic="Canonical target must appear in changed_points.",
        participants=["a", "b", "c"],
        anonymous=False,
    )["room_id"]
    board.post(room_id=rid, participant_id="a", items=[PostItem(body="Point A")])
    board.post(room_id=rid, participant_id="b", items=[PostItem(body="Point B")])
    board.post(room_id=rid, participant_id="c", items=[PostItem(body="Point C")])
    cursor = board.read_room(room_id=rid)["seq"]

    # Chain: P3 -> P2, then P2 -> P1 (P3 resolves to P1 as well).
    board.reply(
        room_id=rid,
        participant_id="c",
        replies=[ReplyItem(target_id="P3", stance="merge_into", merge_target_id="P2", body="dup")],
    )
    board.reply(
        room_id=rid,
        participant_id="b",
        replies=[ReplyItem(target_id="P2", stance="merge_into", merge_target_id="P1", body="dup")],
    )
    delta = board.read_room(room_id=rid, since_seq=cursor)
    changed = {p["id"]: p for p in delta["changed_points"]}
    assert set(changed) == {"P1", "P2", "P3"}
    assert changed["P1"]["merged_from"] == ["P2", "P3"]
    assert changed["P1"]["independent_blind_hits"] == 3
    assert changed["P3"]["merged_into"] == "P1"
    full = {p["id"]: p for p in board.read_room(room_id=rid)["points"]}
    assert changed["P1"]["updated_seq"] == full["P1"]["updated_seq"] == delta["seq"]

    # A third seat challenging a merged child must surface the now-contested canonical point.
    cursor = delta["seq"]
    board.reply(
        room_id=rid,
        participant_id="a",
        replies=[ReplyItem(target_id="P3", stance="comment", body="noted")],
    )
    board.reply(
        room_id=rid,
        participant_id="c",
        replies=[ReplyItem(target_id="P2", stance="challenge", body="Actually wrong.")],
    )
    delta = board.read_room(room_id=rid, since_seq=cursor)
    changed = {p["id"]: p for p in delta["changed_points"]}
    assert changed["P1"]["status"] == "contested"
    assert any("[c]" in lbl for lbl in changed["P1"]["stances"]["challenge"])
    assert changed["P1"]["updated_seq"] == delta["seq"]


def test_c9_incremental_read_inline_replies_unread_and_cursor_reset(tmp_path: Path) -> None:
    """Regression for C9: since_seq returns reply bodies inline, tracks unread mentions, and resets blind cursor."""
    board = _board(tmp_path)
    rid = board.open_room(
        title="Delta reads",
        topic="Test inline incremental reads.",
        participants=["a", "b"],
        anonymous=False,
    )["room_id"]

    # Read during blind phase to capture seq=1 before unlock
    board.post(room_id=rid, participant_id="a", items=[PostItem(body="Point from A")])
    blind_seq = board.read_room(room_id=rid, participant_id="b")["seq"]
    board.post(room_id=rid, participant_id="b", items=[PostItem(body="Point from B")])

    # Passing blind-phase since_seq triggers cursor_reset so unlocked blind points aren't skipped
    after_unlock = board.read_room(room_id=rid, participant_id="a", since_seq=blind_seq)
    assert after_unlock["cursor_reset"] is True
    assert len(after_unlock["points"]) == 2
    seq_after_read = after_unlock["seq"]

    # A marks done
    board.reply(room_id=rid, participant_id="a", done=True, summary="All good on my side.")

    # B later challenges A's P1
    board.reply(
        room_id=rid,
        participant_id="b",
        replies=[ReplyItem(target_id="P1", stance="challenge", body="Edge case breaks on empty input.")],
    )

    # Viewer immediately flags A as needs_reply
    snap = board.get_viewer_snapshot(room_id=rid)
    a_state = {p["participant_id"]: p for p in snap["participants"]}["a"]
    assert a_state["state"] == "needs_reply"
    assert a_state["unread_mentions_count"] == 1

    # A does incremental read -> receives B's reply body inline + needs_your_reply!
    delta = board.read_room(room_id=rid, participant_id="a", since_seq=seq_after_read)
    assert delta["cursor_reset"] is False
    assert any(
        e["parent_id"] == "P1" and e["body"] == "Edge case breaks on empty input."
        for e in delta["new_entries"]
    )
    assert len(delta["needs_your_reply"]) == 1
    assert delta["needs_your_reply"][0]["point_id"] == "P1"

    # Second read sees unread cleared
    delta2 = board.read_room(room_id=rid, participant_id="a", since_seq=delta["seq"])
    assert delta2["needs_your_reply"] == []


def test_idempotency_withdraw_unlock_and_concise_close(tmp_path: Path) -> None:
    board = _board(tmp_path)
    rid = board.open_room(
        title="Full lifecycle",
        topic="Test retries, withdraw, unlock, close.",
        participants=[
            ParticipantInput(id="a", model="model-a"),
            ParticipantInput(id="b", model="model-b"),
            ParticipantInput(id="c", model="model-c"),
        ],
    )["room_id"]

    # Idempotent blind post
    r1 = board.post(
        room_id=rid,
        participant_id="a",
        items=[PostItem(body="First point"), PostItem(body="Second point")],
        client_msg_id="msg-a-1",
    )
    r2 = board.post(
        room_id=rid,
        participant_id="a",
        items=[PostItem(body="First point"), PostItem(body="Second point")],
        client_msg_id="msg-a-1",
    )
    assert r2["deduplicated"] is True
    assert r2["created_ids"] == r1["created_ids"] == ["P1", "P2"]

    board.post(room_id=rid, participant_id="b", items=[PostItem(body="B point")])

    # Seat C stalled -> unlock early excludes C
    unlocked = board.unlock_room(room_id=rid)
    assert unlocked["phase"] == "open"
    assert unlocked["skipped_participants"] == ["c"]

    with pytest.raises(BoardError, match="PARTICIPANT_EXCLUDED"):
        board.reply(
            room_id=rid,
            participant_id="c",
            replies=[ReplyItem(target_id="P1", stance="agree", body="Late")],
        )

    # Idempotent reply + author withdraw
    rep1 = board.reply(
        room_id=rid,
        participant_id="a",
        replies=[ReplyItem(target_id="P2", stance="withdraw", body="No longer relevant.")],
        client_msg_id="rep-a-1",
    )
    rep2 = board.reply(
        room_id=rid,
        participant_id="a",
        replies=[ReplyItem(target_id="P2", stance="withdraw", body="No longer relevant.")],
        client_msg_id="rep-a-1",
    )
    assert rep2["deduplicated"] is True
    assert rep2["created_ids"] == rep1["created_ids"]

    board.reply(
        room_id=rid,
        participant_id="b",
        replies=[ReplyItem(target_id="P1", stance="agree", body="Agreed.")],
        done=True,
        summary="Ready to ship.",
    )

    closed = board.close_room(
        room_id=rid,
        decision="Adopt P1, drop P2.",
        summary="Clean alignment between A and B.",
    )
    assert closed["phase"] == "closed"
    assert len(closed["agreed"]) == 1
    assert len(closed["withdrawn_or_merged"]) == 1
    assert len(closed["markdown"]) < 4000
    assert "model-a" in closed["markdown"]
    assert "Adopt P1, drop P2." in closed["markdown"]


def test_legacy_unversioned_db_clean_reset_and_concurrent_init(tmp_path: Path) -> None:
    db_path = tmp_path / "legacy.db"
    conn = sqlite3.connect(str(db_path))
    conn.execute("CREATE TABLE claims (id TEXT PRIMARY KEY)")
    conn.execute("INSERT INTO claims VALUES ('old')")
    conn.commit()
    conn.close()

    # Concurrent cold-start init cleanly resets unversioned DB to v1 schema
    def _init(_i: int) -> bool:
        b = DiscussionBoard(db_path)
        return len(b.list_rooms()) == 0

    with ThreadPoolExecutor(max_workers=6) as pool:
        assert all(pool.map(_init, range(6)))

    check = sqlite3.connect(str(db_path))
    tables = {r[0] for r in check.execute("SELECT name FROM sqlite_master WHERE type='table'")}
    assert tables == {"rooms", "participants", "entries"}
    assert check.execute("PRAGMA user_version").fetchone()[0] == 2
    check.close()


def test_v1_to_v2_lossless_migration_preserves_existing_rooms(tmp_path: Path) -> None:
    db_path = tmp_path / "v1.db"
    conn = sqlite3.connect(str(db_path))
    conn.executescript(
        """
        CREATE TABLE rooms (
            id TEXT PRIMARY KEY, title TEXT NOT NULL, topic TEXT NOT NULL,
            guidelines TEXT NOT NULL DEFAULT '', blind INTEGER NOT NULL DEFAULT 1,
            anonymous INTEGER NOT NULL DEFAULT 1, phase TEXT NOT NULL,
            seq INTEGER NOT NULL DEFAULT 0, presence_seq INTEGER NOT NULL DEFAULT 0,
            point_counter INTEGER NOT NULL DEFAULT 0, reply_counter INTEGER NOT NULL DEFAULT 0,
            decision TEXT NOT NULL DEFAULT '', summary TEXT NOT NULL DEFAULT '',
            created_at REAL NOT NULL, unlocked_at REAL, unlocked_seq INTEGER NOT NULL DEFAULT 0,
            closed_at REAL
        );
        CREATE TABLE participants (
            room_id TEXT NOT NULL, participant_id TEXT NOT NULL, seat TEXT NOT NULL,
            model TEXT NOT NULL DEFAULT '', effort TEXT NOT NULL DEFAULT '',
            first_read_at REAL, last_read_at REAL, last_read_seq INTEGER NOT NULL DEFAULT 0,
            last_active_at REAL, last_action TEXT NOT NULL DEFAULT '',
            blind_done INTEGER NOT NULL DEFAULT 0, blind_summary TEXT NOT NULL DEFAULT '',
            done INTEGER NOT NULL DEFAULT 0, final_summary TEXT NOT NULL DEFAULT '',
            excluded_at REAL, PRIMARY KEY (room_id, participant_id)
        );
        CREATE TABLE entries (
            id TEXT NOT NULL, room_id TEXT NOT NULL, parent_id TEXT, author_id TEXT NOT NULL,
            kind TEXT NOT NULL DEFAULT '', stance TEXT NOT NULL DEFAULT '', target_id TEXT,
            title TEXT NOT NULL DEFAULT '', body TEXT NOT NULL, refs_json TEXT NOT NULL DEFAULT '[]',
            origin_phase TEXT NOT NULL, client_msg_id TEXT, seq INTEGER NOT NULL,
            created_at REAL NOT NULL, PRIMARY KEY (room_id, id)
        );
        INSERT INTO rooms (id, title, topic, phase, seq, point_counter, created_at)
        VALUES ('rm_keep', 'Existing v1 Room', 'Must survive migration', 'closed', 1, 1, 1000.0);
        INSERT INTO participants (room_id, participant_id, seat, model, effort)
        VALUES ('rm_keep', 'a', 'Seat-A', 'claude-opus-5-5', 'high');
        INSERT INTO entries (id, room_id, parent_id, author_id, title, body, origin_phase, seq, created_at)
        VALUES ('P1', 'rm_keep', NULL, 'a', 'Keep me', 'Preserved body', 'open', 1, 1000.0);
        PRAGMA user_version = 1;
        """
    )
    conn.close()

    board = DiscussionBoard(db_path)
    rooms = board.list_rooms()
    assert len(rooms) == 1 and rooms[0]["room_id"] == "rm_keep"
    # Retroactive settlement tagging works on migrated closed room
    closed = board.close_room(room_id="rm_keep", point_tags={"P1": ["over_defensive"]})
    assert closed["open"][0]["tags"] == ["over_defensive"]
    stats = board.get_model_stats(min_sample_threshold=1)
    assert stats["total_overreaction_points"] == 1
    assert stats["models"][0]["overreaction_rate"] == 100.0


def test_cross_room_model_stats_and_effort_breakdown(tmp_path: Path) -> None:
    board = DiscussionBoard(tmp_path / "stats.db")

    # Room 1 stays in blind phase -> must NOT leak into stats
    r_blind = board.open_room(
        title="Still Blind",
        topic="Sealed.",
        participants=[
            ParticipantInput(id="c1", model="claude-opus-5-5", effort="high"),
            ParticipantInput(id="g1", model="gemini-4-carbon", effort="high"),
        ],
    )["room_id"]
    board.post(room_id=r_blind, participant_id="c1", items=[PostItem(body="Secret blind idea")])

    # Room 2: unlocked & closed — tests blind merge hits, upheld challenges, retracted challenges
    r2 = board.open_room(
        title="Cache Strategy",
        topic="Compare invalidation designs.",
        participants=[
            ParticipantInput(id="c2", model="claude-opus-5-5", effort="high"),
            ParticipantInput(id="g2", model="gemini-4-carbon", effort="high"),
            ParticipantInput(id="a2", model="gpt-6.2-astra", effort="max"),
        ],
    )["room_id"]
    board.post(
        room_id=r2,
        participant_id="c2",
        items=[PostItem(body="Use versioned keys")],
    )
    board.post(
        room_id=r2,
        participant_id="g2",
        items=[
            PostItem(body="Versioned keys duplicate"),
            PostItem(body="Bad claim that gets withdrawn"),
        ],
    )
    board.post(
        room_id=r2,
        participant_id="a2",
        items=[PostItem(body="Unreviewed solo note")],
    )
    # g2 merges P2 into P1 (blind convergence for both c2 and g2!)
    board.reply(
        room_id=r2,
        participant_id="g2",
        replies=[ReplyItem(target_id="P2", stance="merge_into", merge_target_id="P1", body="Same idea")],
    )
    # a2 challenges P3 -> g2 withdraws P3 (challenge upheld for a2!)
    board.reply(
        room_id=r2,
        participant_id="a2",
        replies=[ReplyItem(target_id="P3", stance="challenge", body="Factual error.")],
    )
    # c2 challenges P3 then flips to agree -> should NOT get upheld credit!
    board.reply(
        room_id=r2,
        participant_id="c2",
        replies=[
            ReplyItem(target_id="P3", stance="challenge", body="Wait"),
            ReplyItem(target_id="P3", stance="agree", body="Nevermind"),
        ],
    )
    board.reply(
        room_id=r2,
        participant_id="g2",
        replies=[ReplyItem(target_id="P3", stance="withdraw", body="Retracting P3.")],
    )
    with pytest.raises(BoardError, match="POINT_NOT_FOUND"):
        board.close_room(room_id=r2, point_tags={"P999": ["over_engineering"]})

    closed_r2 = board.close_room(
        room_id=r2,
        decision="Use versioned keys",
        point_tags={"P3": ["over_engineering", "over_defensive"], "P4": ["out_of_scope"]},
    )
    assert any(item["id"] == "P3" and item["tags"] == ["over_engineering", "over_defensive"] for item in closed_r2["withdrawn_or_merged"])

    # Room 3: same model `claude-opus-5-5` with a DIFFERENT effort (`max`)
    r3 = board.open_room(
        title="Follow-up",
        topic="Verify multi-effort rollup.",
        participants=[
            ParticipantInput(id="c3", model="claude-opus-5-5", effort="max"),
            ParticipantInput(id="a3", model="gpt-6.2-astra", effort="max"),
        ],
        blind=False,
    )["room_id"]
    board.post(room_id=r3, participant_id="c3", items=[PostItem(body="Ship v2")])
    board.reply(
        room_id=r3,
        participant_id="a3",
        replies=[ReplyItem(target_id="P1", stance="agree", body="Agreed.")],
    )

    stats = board.get_model_stats(min_sample_threshold=2)
    assert stats["rooms_scanned"] == 2  # Blind room excluded
    by_model = {m["model"]: m for m in stats["models"]}

    claude = by_model["claude-opus-5-5"]
    assert claude["rooms_participated"] == 2
    assert claude["reviewed_points"] == 2
    assert claude["agreed_points"] == 2
    assert claude["agreement_rate"] == 100.0
    assert claude["agreement_rate_ci"] is not None
    assert claude["contested_rate"] == 0.0
    assert claude["peer_agrees_received"] == 2
    assert claude["peer_agrees_possible"] == 3  # 2 peers in Room 2 (3-seat) + 1 peer in Room 3 (2-seat)
    assert claude["peer_approval_rate"] == 66.7
    assert [e["peer_approval_rate"] for e in claude["reasoning_efforts"]] == [50.0, 100.0]
    assert claude["blind_hits"] == 1
    assert claude["challenges_issued"] == 1
    assert claude["challenges_upheld"] == 0  # Flipped to agree before withdrawal
    assert claude["challenge_replies_issued"] == 1
    assert claude["agrees_issued"] == 1
    assert claude["challenge_rate"] == 50.0
    assert claude["sufficient_sample"] is True
    assert [e["reasoning_effort"] for e in claude["reasoning_efforts"]] == ["high", "max"]

    gemini = by_model["gemini-4-carbon"]
    assert gemini["reviewed_points"] == 2  # P2 (merged agreed) + P3 (withdrawn)
    assert gemini["agreed_points"] == 1
    assert gemini["withdrawn_points"] == 1
    assert gemini["disputed_points"] == 1
    assert gemini["contested_rate"] == 50.0
    assert gemini["withdrawal_rate"] == 50.0
    assert gemini["overreaction_points"] == 1  # Deduplicated even with 2 overreaction tags on P3
    assert gemini["overreaction_rate"] == 50.0
    assert gemini["tags_received"] == {"over_defensive": 1, "over_engineering": 1}
    assert gemini["peer_agrees_received"] == 2
    assert gemini["peer_agrees_possible"] == 4
    assert gemini["peer_approval_rate"] == 50.0
    assert gemini["blind_hits"] == 1

    astra = by_model["gpt-6.2-astra"]
    assert astra["total_points"] == 1
    assert astra["reviewed_points"] == 0  # Solo unreviewed point excluded from denominator
    assert astra["agreement_rate"] is None
    assert astra["contested_rate"] is None
    assert astra["overreaction_points"] == 0  # out_of_scope is tracked in tags_received, not overreaction
    assert astra["overreaction_rate"] == 0.0
    assert astra["tags_received"] == {"out_of_scope": 1}
    assert astra["peer_agrees_possible"] == 0
    assert astra["peer_approval_rate"] is None
    assert astra["challenges_issued"] == 1
    assert astra["challenges_upheld"] == 1
    assert astra["challenge_upheld_rate"] == 100.0
    assert astra["challenge_rate"] == 50.0  # 1 challenge + 1 agree = 2 replies
    assert stats["overall_contested_rate_pct"] == 25.0
    assert stats["total_overreaction_points"] == 1


def test_semantic_preset_tags_drive_factual_error_upheld_and_blind_overlap(tmp_path: Path) -> None:
    board = DiscussionBoard(tmp_path / "semantic.db")
    rid = board.open_room(
        title="Semantic Tag Attribution",
        topic="Test factual_error and blind_overlap without withdraw/merge_into buttons.",
        participants=[
            ParticipantInput(id="opus", model="claude-opus-5-5", effort="high"),
            ParticipantInput(id="astra", model="gpt-6.2-astra", effort="max"),
        ],
        blind=True,
    )["room_id"]
    board.post(
        room_id=rid,
        participant_id="opus",
        items=[
            PostItem(body="Shared blind insight"),
            PostItem(body="Incorrect claim orally retracted later"),
        ],
    )
    board.post(
        room_id=rid,
        participant_id="astra",
        items=[PostItem(body="Same blind insight independently")],
    )
    # Peers discuss naturally with agree/challenge (NO withdraw or merge_into stances!)
    board.reply(
        room_id=rid,
        participant_id="astra",
        replies=[
            ReplyItem(target_id="P1", stance="agree", body="Same as my P3!"),
            ReplyItem(target_id="P2", stance="challenge", body="Code check disproves this."),
        ],
    )
    board.reply(
        room_id=rid,
        participant_id="opus",
        replies=[
            ReplyItem(target_id="P3", stance="agree", body="Matches P1."),
            ReplyItem(target_id="P2", stance="refine", body="Fair, I orally retract P2."),
        ],
    )

    # Chair records post-hoc semantic tags grounded in the peer exchange
    board.close_room(
        room_id=rid,
        decision="Converged on P1/P3, dropped P2.",
        point_tags={
            "P1": ["blind_overlap"],
            "P2": ["factual_error"],
            "P3": ["blind_overlap"],
        },
    )

    stats = board.get_model_stats(min_sample_threshold=1)
    by_model = {m["model"]: m for m in stats["models"]}
    opus = by_model["claude-opus-5-5"]
    astra = by_model["gpt-6.2-astra"]

    # P2 tagged factual_error -> counted in withdrawn_points, NOT double-counted in disputed_points!
    assert opus["reviewed_points"] == 2
    assert opus["agreed_points"] == 1
    assert opus["contested_points"] == 0
    assert opus["withdrawn_points"] == 1
    assert opus["disputed_points"] == 1
    assert opus["contested_rate"] == 50.0
    assert opus["withdrawal_rate"] == 50.0
    assert opus["blind_points"] == 2
    assert opus["blind_hits"] == 1  # via blind_overlap tag on P1
    assert opus["blind_hit_rate"] == 50.0

    # Astra's active challenge on P2 automatically becomes upheld!
    assert astra["challenges_issued"] == 1
    assert astra["challenges_upheld"] == 1
    assert astra["challenge_upheld_rate"] == 100.0
    assert astra["blind_points"] == 1
    assert astra["blind_hits"] == 1  # via blind_overlap tag on P3
    assert astra["blind_hit_rate"] == 100.0
