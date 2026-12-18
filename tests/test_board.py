"""Core invariants and behavior tests for DiscussionBoard."""

from __future__ import annotations

import json
import sqlite3
from concurrent.futures import ThreadPoolExecutor
from contextlib import closing
from functools import partial
from pathlib import Path
from string import ascii_uppercase

import pytest

from deliberation_mcp import db
from deliberation_mcp.board import (
    BoardError,
    DiscussionBoard,
    ParticipantInput,
    PostItem,
    ReplyItem,
)
from deliberation_mcp.db import SCHEMA_VERSION


def _board(tmp_path: Path) -> DiscussionBoard:
    return DiscussionBoard(tmp_path / "board.db")


def _participants(*ids: str) -> list[ParticipantInput]:
    return [ParticipantInput(id=pid, model=f"model-{pid}") for pid in ids]


@pytest.mark.parametrize("bad", [{"id": "pine"}, {"model": ""}, {"model": " \t "}, {"model": None}, "pine"])
def test_every_participant_needs_a_model_before_room_creation(tmp_path: Path, bad: object) -> None:
    board = _board(tmp_path)
    with pytest.raises(BoardError, match="INVALID_INPUT"):
        board.open_room(title="Review", topic="Missing model", participants=[{"id": "a", "model": "m"}, bad])
    assert board.list_rooms() == []


def test_callsigns_are_reserved_before_the_draw_and_unique_within_the_room(tmp_path: Path) -> None:
    board = _board(tmp_path)
    open_room = partial(board.open_room, title="Review", topic="Calls", anonymous=False)
    auto = ParticipantInput(model="same")
    reserved = [{"id": " eChO ", "model": "other"}, {"id": "custom", "model": "same"}]
    with pytest.raises(BoardError, match="DUPLICATE_PARTICIPANT"):
        open_room(participants=[*reserved, {"id": "ECHO", "model": "third"}])
    with pytest.raises(BoardError, match="CALLSIGN_POOL_EXHAUSTED"):
        open_room(participants=[auto] * 26 + reserved)
    assert board.list_rooms() == []

    result = open_room(participants=[auto] * 25 + reserved)["participants"]
    ids = [p["participant_id"] for p in result]
    assert ids[-2:] == ["eChO", "custom"]
    assert len(set(ids[:25])) == 25
    assert {name[0] for name in ids[:25]} == set(ascii_uppercase) - {"E"}
    assert {"ALFA", "JULIETT", "X-RAY"} <= set(ids)
    assert result[0]["seat"] == "Seat-A" and result[-1]["seat"] == "Seat-27"
    assert auto.id is None


def test_room_open_keeps_input_order_when_anonymous_seats_shuffle(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    board = _board(tmp_path)
    monkeypatch.setattr(
        "deliberation_mcp.board.random.SystemRandom.shuffle", lambda self, seq: seq.reverse()
    )
    opened = board.open_room(
        title="Review",
        topic="Two runs of one model",
        participants=[
            {"model": " same ", "effort": " high "},
            {"model": "same"},
            {"model": "other", "id": "mine"},
        ],
    )
    rid = opened["room_id"]
    roster = opened["participants"]
    assert [(p["model"], p["effort"], p["seat"]) for p in roster] == [
        ("same", "high", "Seat-C"), ("same", "", "Seat-B"), ("other", "", "Seat-A")
    ]
    assert roster[-1]["participant_id"] == "mine"
    for p in roster:
        pid = p["participant_id"]
        blind = board.read_room(room_id=rid, participant_id=pid)
        assert blind["your_seat"] == p["seat"]
        assert all(not row["participant_id"] and not row["model"] for row in blind["participants"])
        board.post(room_id=rid, participant_id=pid, items=[{"body": "Point"}])
    discussion = board.read_room(room_id=rid)
    assert all({"participant_id", "model", "effort"}.isdisjoint(p["author"]) for p in discussion["points"])
    closed = board.close_room(room_id=rid)
    by_id = {p["participant_id"]: p for p in closed["participants"]}
    for p in roster:
        assert p.items() <= by_id[p["participant_id"]].items()
    models = {m["model"]: m for m in board.get_model_stats()["models"]}
    assert set(models) == {"same", "other"}
    assert models["same"]["total_points"] == 2
    assert models["same"]["rooms_participated"] == 1


def test_legacy_missing_model_never_ranks_a_callsign(tmp_path: Path) -> None:
    board = _board(tmp_path)
    rid = board.open_room(title="Old", topic="Legacy", participants=_participants("pine", "willow"))["room_id"]
    for pid in ("pine", "willow"):
        board.post(room_id=rid, participant_id=pid, items=[{"body": "Idea"}])
    board.close_room(room_id=rid)
    with db.transaction(board.db_path) as conn:
        conn.execute("UPDATE participants SET model=' ' WHERE room_id=? AND participant_id='pine'", (rid,))
    stats = board.get_model_stats()
    assert stats["total_points"] == 2
    assert [(m["model"], m["total_points"]) for m in stats["models"]] == [("model-willow", 1)]


def test_invalid_inputs_identify_the_field_even_on_retry(tmp_path: Path) -> None:
    board = _board(tmp_path)
    open_room = partial(board.open_room, title="Inputs", topic="Validation", blind=False)
    with pytest.raises(BoardError, match=r"INVALID_INPUT: .*id"):
        open_room(participants=[{"model": "first"}, {"id": " ", "model": "second"}])

    rid = open_room(participants=_participants("a", "b"))["room_id"]
    post = partial(board.post, room_id=rid, participant_id="a", client_msg_id="post")
    reply = partial(board.reply, room_id=rid, participant_id="b", client_msg_id="reply")
    post(items=[{"body": "Point"}])
    reply(done=True)
    with pytest.raises(BoardError, match=r"INVALID_INPUT: .*body"):
        post(items=[{"body": " "}])
    with pytest.raises(BoardError, match=r"INVALID_INPUT: .*stance"):
        reply(replies=[{"target_id": "P1", "body": "Reply", "stance": "unknown"}])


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
    assert peer_view["last_action"] == "blind_submitted"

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

    board.reply(
        room_id=rid, participant_id="bob",
        replies=[{"target_id": "P1", "stance": "challenge", "body": "Can we reproduce the race?"}],
    )
    read = partial(board.read_room, room_id=rid, participant_id="bob")
    for point in (read()["points"][0], read(since_seq=open_view["seq"])["changed_points"][0]):
        assert point["stances"]["agree"] == [p_alice["your_seat"]]
        assert point["stances"]["challenge"] == [p_bob["your_seat"]]
        payload = json.dumps(point)
        assert "alice" not in payload and "bob" not in payload


def test_open_mode_and_non_anonymous_options(tmp_path: Path) -> None:
    board = _board(tmp_path)
    created = board.open_room(
        title="Quick Q&A",
        topic="Should we split viewer.py?",
        participants=_participants("alice", "bob"),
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
    states = {p["participant_id"]: p["state"] for p in view["participants"]}
    assert states["alice"] == "discussing"


def test_c7_coauthor_later_challenge_never_shows_unanimous(tmp_path: Path) -> None:
    """Regression for C7: merged blind co-author who later challenges must appear in challenge, not agree."""
    board = _board(tmp_path)
    rid = board.open_room(
        title="Stance truthfulness",
        topic="Check latest stance vs historical blind hits.",
        participants=_participants("a", "b", "c"),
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
    assert any("[b (model-b)]" in lbl for lbl in after["stances"]["challenge"])
    assert not any("[b (model-b)]" in lbl for lbl in after["stances"]["agree"])


def test_c28_merge_cannot_launder_active_challenge(tmp_path: Path) -> None:
    """Regression for C28: active challenge on merged point carries onto canonical target."""
    board = _board(tmp_path)
    rid = board.open_room(
        title="Merge provenance",
        topic="Check challenge carry-over on merge.",
        participants=_participants("a", "b", "c"),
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
    assert any("[c (model-c)]" in lbl for lbl in pts["P1"]["stances"]["challenge"])
    assert any(r.get("from_point_id") == "P2" for r in pts["P1"]["replies"])


def test_canonical_author_must_withdraw_on_the_canonical_point(tmp_path: Path) -> None:
    board = _board(tmp_path)
    rid = board.open_room(
        title="Withdraw", topic="Merge", participants=_participants("a", "b"), blind=False
    )["room_id"]
    board.post(room_id=rid, participant_id="a", items=[{"body": "Main point"}])
    board.post(room_id=rid, participant_id="b", items=[{"body": "Related point"}])
    reply = partial(board.reply, room_id=rid)
    reply(participant_id="a", replies=[{"target_id": "P2", "stance": "withdraw", "body": "Pass"}])
    reply(
        participant_id="b",
        replies=[ReplyItem(target_id="P2", stance="merge_into", merge_target_id="P1", body="Duplicate")],
    )
    main = board.read_room(room_id=rid)["points"][0]
    assert main["status"] == "agreed"
    assert main["author_label"] in main["stances"]["agree"]

    reply(
        participant_id="a",
        replies=[
            {"target_id": "P1", "stance": "withdraw", "body": "Retracting P1."},
            {"target_id": "P1", "stance": "agree", "body": "Later agreement."},
        ],
    )
    assert board.read_room(room_id=rid)["points"][0]["status"] == "withdrawn"


def test_canonical_author_challenge_before_and_after_merge(tmp_path: Path) -> None:
    board = _board(tmp_path)
    rid = board.open_room(title="Merge", topic="History", participants=_participants("a", "b"), blind=False)["room_id"]
    for seat in ("a", "b"):
        board.post(room_id=rid, participant_id=seat, items=[{"body": seat}])
    reply = partial(board.reply, room_id=rid)
    reply(participant_id="a", replies=[{"target_id": "P2", "stance": "challenge", "body": "Disagree"}])
    merge = ReplyItem(target_id="P2", stance="merge_into", merge_target_id="P1", body="Same")
    reply(participant_id="b", replies=[merge])
    for target in ("P1", "P2"):
        for stance in ("challenge", "question"):
            with pytest.raises(BoardError, match="SELF_REVIEW.*P1.*withdraw.*refine"):
                reply(participant_id="a", replies=[{"target_id": target, "stance": stance, "body": stance}])
    main = board.read_room(room_id=rid)["points"][0]
    assert main["status"] == "agreed" and len(main["stances"]["agree"]) == 2
    board.close_room(room_id=rid)
    author = next(m for m in board.get_model_stats()["models"] if m["model"] == "model-a")
    assert author["challenges_issued"] == author["challenge_replies_issued"] == 1
    assert author["challenges_upheld"] == 0


def test_merge_validation_uses_latest_target(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    board = _board(tmp_path)
    connect = db.connect_sqlite

    def reverse_order(path: Path) -> sqlite3.Connection:
        conn = connect(path)
        conn.execute("PRAGMA reverse_unordered_selects = 1")
        return conn

    monkeypatch.setattr(db, "connect_sqlite", reverse_order)
    rid = board.open_room(title="Merge", topic="Retarget", participants=_participants("a", "b"), blind=False)["room_id"]
    board.post(room_id=rid, participant_id="a", items=[{"body": body} for body in ("One", "Two", "Three")])

    def merge(child: str, target: str) -> None:
        item = ReplyItem(target_id=child, stance="merge_into", merge_target_id=target, body="Same")
        board.reply(room_id=rid, participant_id="a", replies=[item])

    merge("P1", "P2")
    merge("P1", "P3")
    with pytest.raises(BoardError, match="Circular merge"):
        merge("P3", "P1")


def test_incremental_read_includes_canonical_target_after_merge_and_child_replies(
    tmp_path: Path,
) -> None:
    """Merges (incl. chains) and later replies on merged children surface the canonical point in deltas."""
    board = _board(tmp_path)
    rid = board.open_room(
        title="Merge deltas",
        topic="Canonical target must appear in changed_points.",
        participants=_participants("a", "b", "c"),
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
    assert any("[c (model-c)]" in lbl for lbl in changed["P1"]["stances"]["challenge"])
    assert changed["P1"]["updated_seq"] == delta["seq"]


def test_merged_child_mentions_reach_its_author_and_the_canonical_author(tmp_path: Path) -> None:
    board = _board(tmp_path)
    authors = ["a", "b", "c"]
    participants = [*authors, "supporter", "reviewer"]
    rid = board.open_room(
        title="Mentions", topic="Merge chain", participants=_participants(*participants), blind=False
    )["room_id"]
    for author in authors:
        board.post(room_id=rid, participant_id=author, items=[{"body": f"Point from {author}"}])
    reply = partial(board.reply, room_id=rid)
    for author, child, parent in [("c", "P3", "P2"), ("b", "P2", "P1")]:
        merge = ReplyItem(target_id=child, stance="merge_into", merge_target_id=parent, body="Duplicate")
        reply(participant_id=author, replies=[merge])
    reply(participant_id="supporter", replies=[{"target_id": "P1", "stance": "agree", "body": "Yes"}])
    sent = reply(
        participant_id="reviewer",
        replies=[
            {"target_id": "P3", "stance": stance, "body": stance} for stance in ("challenge", "question")
        ],
    )

    expected = [(entry_id, "P3") for entry_id in sent["created_ids"]]
    progress = board.get_viewer_snapshot(room_id=rid)["participants"]
    counts = {p["participant_id"]: p["unread_mentions_count"] for p in progress}
    for participant in participants:
        mentions = board.read_room(room_id=rid, participant_id=participant)["needs_your_reply"]
        received = [(m["entry_id"], m["point_id"]) for m in mentions]
        assert received == (expected if participant in ("a", "c") else [])
        assert counts[participant] == len(received)


def test_c9_incremental_read_inline_replies_unread_and_cursor_reset(tmp_path: Path) -> None:
    """Regression for C9: since_seq returns reply bodies inline, tracks unread mentions, and resets blind cursor."""
    board = _board(tmp_path)
    rid = board.open_room(
        title="Delta reads",
        topic="Test inline incremental reads.",
        participants=_participants("a", "b"),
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

    # A writes on another topic before reading B's challenge.
    board.post(room_id=rid, participant_id="a", items=[PostItem(body="Separate issue")])
    board.reply(room_id=rid, participant_id="a", replies=[ReplyItem(target_id="P2", body="Noted.")])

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

    # Retrying a lost response replays the challenge body, even after the unread alert cleared.
    replay = board.read_room(room_id=rid, participant_id="a", since_seq=seq_after_read)
    assert replay["new_entries"] == delta["new_entries"]
    assert replay["needs_your_reply"] == []
    delta2 = board.read_room(room_id=rid, participant_id="a", since_seq=delta["seq"])
    assert delta2["needs_your_reply"] == []


def test_write_receipt_cannot_skip_unread_peer_entries(tmp_path: Path) -> None:
    board = _board(tmp_path)
    rid = board.open_room(
        title="Edits", topic="Read position", participants=_participants("a", "b", "c"), blind=False
    )["room_id"]
    board.post(room_id=rid, participant_id="c", items=[{"body": "Original"}])
    read = partial(board.read_room, room_id=rid, participant_id="a")
    cursor = read()["seq"]
    board.post(room_id=rid, participant_id="b", items=[{"body": "Counterexample"}])
    receipt = board.reply(
        room_id=rid, participant_id="a", done=True,
        replies=[{"target_id": "P1", "body": "Concurrent response"}],
    )
    assert not receipt["done"]
    delta = read(since_seq=receipt["seq"])
    assert delta["since_seq"] == cursor
    assert [entry["id"] for entry in delta["new_entries"]] == ["P2", "R1"]
    assert {point["id"] for point in delta["changed_points"]} == {"P1", "P2"}
    assert delta["needs_your_reply"] == []  # A new point has no mention to fall back on.
    # A client that lost the response can still replay from its original cursor.
    assert read(since_seq=cursor)["new_entries"] == delta["new_entries"]
    assert board.reply(room_id=rid, participant_id="a", done=True)["done"]
    assert board.read_room(room_id=rid, since_seq=receipt["seq"])["new_entries"] == []


def test_concurrent_writers_receive_every_peer_entry_before_all_done(tmp_path: Path) -> None:
    board = _board(tmp_path)
    seats = "abcde"
    rid = board.open_room(
        title="Concurrent writes", topic="Read positions", participants=_participants(*seats), blind=False
    )["room_id"]
    board.post(room_id=rid, participant_id="a", items=[{"body": "Original"}])
    for seat in seats:
        board.read_room(room_id=rid, participant_id=seat)

    def write(seat: str) -> int:
        receipt = board.post(room_id=rid, participant_id=seat, items=[{"body": seat}], done=True)
        return receipt["seq"]

    with ThreadPoolExecutor(max_workers=len(seats)) as pool:
        positions = list(pool.map(write, seats))

    for seat, position in zip(seats, positions, strict=True):
        delta = board.read_room(room_id=rid, participant_id=seat, since_seq=position)
        peers = [e["body"] for e in delta["new_entries"] if not e["author"]["is_self"]]
        assert sorted(peers) == sorted(set(seats) - {seat})
        result = board.reply(room_id=rid, participant_id=seat, done=True)
    assert result["progress"]["all_done"]


@pytest.mark.parametrize("blind", [True, False], ids=["blind", "open"])
def test_closed_room_resets_stale_cursors_on_close_and_retag(tmp_path: Path, blind: bool) -> None:
    board = _board(tmp_path)
    rid = board.open_room(
        title="Close", topic="Final view", participants=_participants("a", "b"), blind=blind
    )["room_id"]
    board.post(room_id=rid, participant_id="a", items=[{"body": "Tagged"}, {"body": "Untagged"}])
    read = partial(board.read_room, room_id=rid, participant_id="b")
    cursor = read()["seq"]
    board.close_room(room_id=rid, decision="Ship", point_tags={"P1": ["accepted"]})
    final = read(since_seq=cursor)
    assert final["cursor_reset"] is True
    assert final["decision"] == "Ship"
    tagged, untagged = final["points"]
    assert (tagged["author"]["participant_id"], tagged["tags"]) == ("a", ["accepted"])
    assert untagged["id"] == "P2"

    board.close_room(room_id=rid, point_tags={"P1": ["verified"]})
    retagged = read(since_seq=final["seq"])
    assert retagged["cursor_reset"] is True
    assert [(p["id"], p["tags"]) for p in retagged["points"]] == [("P1", ["verified"]), ("P2", [])]
    current = read(since_seq=retagged["seq"])
    assert current["cursor_reset"] is False
    assert current["new_entries"] == current["changed_points"] == []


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
    assert r1["created_ids"] == ["P1", "P2"]
    assert r2 == {**r1, "deduplicated": True}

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

    # The reply can reuse the post key, even in the same room and seat.
    rep1 = board.reply(
        room_id=rid,
        participant_id="a",
        replies=[ReplyItem(target_id="P2", stance="withdraw", body="No longer relevant.")],
        client_msg_id="msg-a-1",
    )
    assert rep1["created_ids"] == ["R1"]
    assert rep1["phase"] == "open"

    board.read_room(room_id=rid, participant_id="b")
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
    assert {p["participant_id"]: p["last_action"] for p in closed["participants"]} == {
        "a": "replied:P2", "b": "done", "c": "unlocked_skipped",
    }
    assert len(closed["markdown"]) < 4000
    assert "model-a" in closed["markdown"]
    assert "Adopt P1, drop P2." in closed["markdown"]

    rep2 = board.reply(
        room_id=rid,
        participant_id="a",
        replies=[ReplyItem(target_id="P2", stance="withdraw", body="No longer relevant.")],
        client_msg_id="msg-a-1",
    )
    assert rep2 == {**rep1, "deduplicated": True}


@pytest.mark.parametrize("other_key", ["batch-_", "batch-%", "batch-a", "batch-A#0"])
def test_post_receipts_match_literal_keys(tmp_path: Path, other_key: str) -> None:
    board = _board(tmp_path)
    rid = board.open_room(
        title="Keys", topic="Retries", participants=_participants("a", "b"), blind=False
    )["room_id"]
    post = partial(board.post, room_id=rid, participant_id="a")
    items = [PostItem(body="First"), PostItem(body="Second")]
    first = post(items=items, client_msg_id="batch-A")
    second = post(items=items[:1], client_msg_id=other_key, done=True)

    assert first["created_ids"] == ["P1", "P2"]
    assert second["created_ids"] == ["P3"]
    assert post(items=items, client_msg_id="batch-A") == {**first, "deduplicated": True}


def test_empty_receipts_across_auto_unlock_and_later_submissions(tmp_path: Path) -> None:
    board = _board(tmp_path)
    rid = board.open_room(
        title="Empty submissions", topic="Retries", participants=_participants("a", "b")
    )["room_id"]
    post = partial(board.post, room_id=rid, items=[], client_msg_id="round")
    first = post(participant_id="a")
    assert (first["phase"], first["created_ids"]) == ("blind", [])
    assert post(participant_id="a") == {**first, "deduplicated": True}
    last = post(participant_id="b")
    assert (last["phase"], last["seq"]) == ("open", first["seq"] + 1)
    assert board.read_room(room_id=rid)["seq"] == last["seq"] + 1

    reply = partial(board.reply, room_id=rid, replies=[], done=True, client_msg_id="round")
    done = reply(participant_id="a")
    assert done["created_ids"] == []
    assert done["progress"]["done"] == 1
    assert reply(participant_id="b")["progress"]["all_done"] is True

    marker = board.get_room_marker(rid)
    assert post(participant_id="a") == {**first, "deduplicated": True}
    assert post(participant_id="b") == {**last, "deduplicated": True}
    assert reply(participant_id="a") == {**done, "deduplicated": True}
    assert board.get_room_marker(rid) == marker


def test_new_entries_clear_peer_done_but_bare_passes_do_not(tmp_path: Path) -> None:
    board = _board(tmp_path)
    rid = board.open_room(title="Done", topic="Quiescence", participants=_participants("a", "b"), blind=False)["room_id"]
    board.post(room_id=rid, participant_id="a", items=[{"body": "A point"}])
    for seat in ("a", "b"):
        board.read_room(room_id=rid, participant_id=seat)

    bare_post = partial(board.post, room_id=rid, participant_id="b", items=[], done=True, client_msg_id="pass")
    passed = bare_post()
    assert (passed["created_ids"], passed["done"], passed["progress"]["done"]) == ([], True, 1)
    # A bare pass clears nobody, so the second pass reaches quiescence.
    assert board.reply(room_id=rid, participant_id="a", done=True)["progress"]["all_done"] is True

    # A new reply keeps the writer done and clears every other seat.
    refined = board.reply(
        room_id=rid, participant_id="a", done=True,
        replies=[{"target_id": "P1", "stance": "refine", "body": "Narrower claim"}],
    )
    assert (refined["done"], refined["progress"]["done"], refined["progress"]["all_done"]) == (True, 1, False)
    states = {p["participant_id"]: p["state"] for p in board.get_viewer_snapshot(room_id=rid)["participants"]}
    assert states == {"a": "done", "b": "discussing"}
    assert bare_post() == {**passed, "deduplicated": True}

    # A new point clears the peer the same way.
    board.read_room(room_id=rid, participant_id="b")
    point = board.post(room_id=rid, participant_id="b", items=[{"body": "B point"}], done=True)
    assert (point["done"], point["progress"]["done"]) == (True, 1)
    assert board.read_room(room_id=rid)["progress"]["done"] == 1


def test_done_counts_only_after_reading_the_newest_peer_entry(tmp_path: Path) -> None:
    board = _board(tmp_path)
    rid = board.open_room(title="Done", topic="Stale passes", participants=_participants("a", "b"), blind=False)["room_id"]
    board.post(room_id=rid, participant_id="a", items=[{"body": "A point"}])

    # b replies without reading: the reply lands but done=True does not count.
    unread = board.reply(
        room_id=rid, participant_id="b", done=True,
        replies=[{"target_id": "P1", "stance": "challenge", "body": "Counterexample"}],
    )
    assert (unread["created_ids"], unread["done"]) == (["R1"], False)
    # Unread challenges take precedence over done/discussing in the seat state.
    a_state = {p["participant_id"]: p for p in board.get_viewer_snapshot(room_id=rid)["participants"]}["a"]
    assert (a_state["state"], a_state["done"], a_state["unread_mentions_count"]) == ("needs_reply", False, 1)

    # a's addendum lands between b's read and b's pass.
    for seat in ("a", "b"):
        board.read_room(room_id=rid, participant_id=seat)
    board.reply(
        room_id=rid, participant_id="a", done=True,
        replies=[{"target_id": "P1", "stance": "refine", "body": "Addendum"}],
    )
    for stale in (
        board.reply(room_id=rid, participant_id="b", done=True),
        board.post(room_id=rid, participant_id="b", items=[], done=True),
    ):
        assert (stale["done"], stale["progress"]["done"]) == (False, 1)
    b_state = {p["participant_id"]: p for p in board.get_viewer_snapshot(room_id=rid)["participants"]}["b"]
    assert (b_state["done"], b_state["last_action"]) == (False, "replied:P1")

    board.read_room(room_id=rid, participant_id="b")
    final = board.reply(room_id=rid, participant_id="b", done=True, summary="P1 stays contested.")
    assert (final["done"], final["progress"]["all_done"]) == (True, True)
    assert board.read_room(room_id=rid)["points"][0]["status"] == "contested"


def test_receipt_failure_rolls_back_the_post(tmp_path: Path) -> None:
    board = _board(tmp_path)
    rid = board.open_room(
        title="Receipts", topic="Atomic writes", participants=_participants("a", "b"), blind=False
    )["room_id"]
    post = partial(board.post, room_id=rid, participant_id="a", items=[PostItem(body="One")])
    with closing(sqlite3.connect(board.db_path)) as conn:
        conn.execute("""
            CREATE TRIGGER reject_receipt BEFORE INSERT ON op_receipts
            BEGIN SELECT RAISE(ABORT, 'receipt failed'); END
        """)
    marker = board.get_room_marker(rid)
    with pytest.raises(sqlite3.IntegrityError, match="receipt failed"):
        post(client_msg_id="retry")
    assert board.get_room_marker(rid) == marker
    assert post()["created_ids"] == ["P1"]
    assert post(client_msg_id="")["created_ids"] == ["P2"]


@pytest.mark.parametrize("version", [0, SCHEMA_VERSION + 1])
def test_init_refuses_unknown_schema_and_preserves_data(tmp_path: Path, version: int) -> None:
    db_path = tmp_path / "unknown.db"
    with closing(sqlite3.connect(db_path)) as conn:
        conn.execute("CREATE TABLE claims (id TEXT PRIMARY KEY)")
        conn.execute("INSERT INTO claims VALUES ('old')")
        conn.execute(f"PRAGMA user_version = {version}")
        conn.commit()
        journal_mode = conn.execute("PRAGMA journal_mode").fetchone()[0]

    with pytest.raises(RuntimeError, match=rf"user_version={version}\b"):
        DiscussionBoard(db_path)

    with closing(sqlite3.connect(db_path)) as conn:
        tables = conn.execute("SELECT name FROM sqlite_master WHERE type='table'").fetchall()
        assert tables == [("claims",)]
        assert conn.execute("SELECT id FROM claims").fetchall() == [("old",)]
        assert conn.execute("PRAGMA user_version").fetchone()[0] == version
        assert conn.execute("PRAGMA journal_mode").fetchone()[0] == journal_mode


def test_concurrent_init_of_empty_database(tmp_path: Path) -> None:
    db_path = tmp_path / "new.db"

    def _init(_i: int) -> bool:
        b = DiscussionBoard(db_path)
        return len(b.list_rooms()) == 0

    with ThreadPoolExecutor(max_workers=6) as pool:
        assert all(pool.map(_init, range(6)))

    check = sqlite3.connect(str(db_path))
    tables = {r[0] for r in check.execute("SELECT name FROM sqlite_master WHERE type='table'")}
    assert tables == {"rooms", "participants", "entries", "op_receipts"}
    assert check.execute("PRAGMA user_version").fetchone()[0] == SCHEMA_VERSION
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


def test_cross_room_model_stats_and_effort_breakdown(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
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
    closed_stats = board.get_model_stats(min_sample_threshold=2)
    assert closed_stats["rooms_scanned"] == 1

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

    assert board.get_model_stats(min_sample_threshold=2) == closed_stats
    board.close_room(room_id=r3)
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
    assert gemini["author_withdrawn_points"] == 1
    assert gemini["author_withdrawal_rate"] == 50.0
    assert gemini["factual_error_tagged_points"] == 0
    assert gemini["factual_error_rate"] == 0.0
    assert gemini["disputed_points"] == 1
    assert gemini["contested_rate"] == 50.0
    assert gemini["withdrawal_rate"] == 50.0
    assert gemini["overreaction_points"] == 1  # Deduplicated even with 2 overreaction tags on P3
    assert gemini["overreaction_rate"] == 50.0
    assert gemini["tags_received"] == {"over_defensive": 1, "over_engineering": 1}
    assert gemini["peer_agrees_received"] == 1  # c2's agree on withdrawn P3 earns nothing
    assert gemini["peer_agrees_possible"] == 4
    assert gemini["peer_approval_rate"] == 25.0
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
    monkeypatch.setattr(board, "_actor_label", lambda *args, **kwargs: "Reviewer")
    assert board.get_model_stats(min_sample_threshold=2) == stats


@pytest.mark.parametrize(
    ("actor", "stance", "error_point", "expected"),
    [
        # reviewed, agreed, contested, withdrawn, blind matches
        ("child", "challenge", None, (1, 0, 1, 0, 1)),
        ("peer", "challenge", None, (1, 0, 1, 0, 1)),
        ("child", "question", None, (1, 0, 0, 0, 1)),
        ("main", "withdraw", None, (0, 0, 0, 0, 0)),
        ("child", "agree", "P2", (1, 0, 0, 1, 0)),
        ("child", "agree", "P1", (1, 0, 0, 1, 0)),
        ("main", "withdraw", "P2", (1, 0, 0, 1, 0)),
    ],
)
def test_merged_child_stats_follow_settlement(
    tmp_path: Path, actor: str, stance: str, error_point: str | None, expected: tuple[int, ...]
) -> None:
    board = _board(tmp_path)
    rid = board.open_room(
        title="Merge", topic="Settlement", participants=_participants("main", "child", "peer")
    )["room_id"]
    post = partial(board.post, room_id=rid)
    post(participant_id="main", items=[{"body": "Main finding"}])
    post(participant_id="child", items=[{"body": "Independent finding"}])
    post(participant_id="peer", items=[])
    reply = partial(board.reply, room_id=rid)
    reply(
        participant_id="child",
        replies=[{"target_id": "P2", "stance": "merge_into", "merge_target_id": "P1", "body": "Same"}],
    )
    reply(participant_id=actor, replies=[{"target_id": "P1", "stance": stance, "body": "Final stance"}])
    board.close_room(room_id=rid, point_tags={error_point: ["factual_error"]} if error_point else None)

    stats = board.get_model_stats()
    child = next(m for m in stats["models"] if m["model"] == "model-child")
    outcomes = ("reviewed_points", "agreed_points", "contested_points", "withdrawn_points")
    assert tuple(child[field] for field in (*outcomes, "blind_matched_points")) == expected
    assert child["blind_hits"] == child["blind_matched_points"]
    # Overlap describes the original independent ideas, even if the proposal was withdrawn.
    assert child["blind_overlap_rate"] == 100
    assert child["blind_overlap_points"] == child["blind_overlap_assessed_points"] == 1
    for field in outcomes:
        assert stats[f"total_{field}"] == sum(m[field] for m in stats["models"])


def test_independent_blind_drafts_merged_into_open_syntheses(tmp_path: Path) -> None:
    board = _board(tmp_path)
    rid = board.open_room(
        title="Blind drafts", topic="Synthesis", participants=_participants("alice", "bob", "editor")
    )["room_id"]
    post = partial(board.post, room_id=rid)
    post(participant_id="alice", items=[{"body": "Shared A"}, {"body": "Solo B"}])
    post(participant_id="bob", items=[{"body": "Independent A"}])
    post(participant_id="editor", items=[])
    post(participant_id="editor", items=[{"body": "Synthesis A"}, {"body": "Synthesis B"}])
    for author, child, canon in (("alice", "P1", "P4"), ("bob", "P3", "P4"), ("alice", "P2", "P5")):
        board.reply(
            room_id=rid, participant_id=author,
            replies=[{"target_id": child, "stance": "merge_into", "merge_target_id": canon, "body": "Same"}],
        )
    points = {p["id"]: p for p in board.read_room(room_id=rid)["points"]}
    assert points["P4"]["origin_phase"] == points["P5"]["origin_phase"] == "open"
    assert (points["P4"]["independent_blind_hits"], points["P5"]["independent_blind_hits"]) == (2, 1)

    board.close_room(room_id=rid)
    counts = {
        m["model"]: (m["blind_points"], m["blind_matched_points"], m["blind_hits"])
        for m in board.get_model_stats()["models"]
    }
    assert counts == {"model-alice": (2, 1, 1), "model-bob": (1, 1, 1), "model-editor": (0, 0, 0)}
    assert points["P1"]["blind_overlap"] and points["P3"]["blind_overlap"]
    assert all("blind_overlap" not in points[pid] for pid in ("P2", "P4", "P5"))
    with pytest.raises(BoardError, match="no_blind_overlap"):
        board.close_room(room_id=rid, point_tags={"P1": ["no_blind_overlap"]})


def test_unchecked_blind_points_are_unknown_and_overlap_does_not_rank(tmp_path: Path) -> None:
    board = _board(tmp_path)
    rid = board.open_room(title="Overlap", topic="Blind", participants=_participants("a", "b"))["room_id"]
    for seat in ("a", "b"):
        board.post(room_id=rid, participant_id=seat, items=[{"body": x} for x in ("One", "Two", "Three")])
    _replies(board, rid, [("a", "P4", "agree"), ("b", "P1", "agree")])
    board.post(room_id=rid, participant_id="b", items=[{"body": "After unlock"}])
    board.close_room(room_id=rid)
    a, b = board.get_model_stats()["models"]
    assert a["blind_hit_rate"] == 0 and a["blind_overlap_rate"] is None
    assert a["blind_overlap_assessed_points"] == 0 and b["blind_overlap_rate"] is None
    for point, tags in (("P7", ["no_blind_overlap"]), ("P1", ["blind_overlap", "no_blind_overlap"])):
        with pytest.raises(BoardError, match="no_blind_overlap"):
            board.close_room(room_id=rid, point_tags={point: tags})
    board.close_room(room_id=rid, point_tags={
        "P1": ["no_blind_overlap"], "P4": ["BLIND_OVERLAP"], "P5": ["no_blind_overlap"],
    })
    a, b = board.get_model_stats()["models"]
    assert (a["model"], b["model"]) == ("model-a", "model-b")
    assert (a["blind_overlap_rate"], a["blind_overlap_assessed_points"]) == (0, 1)
    assert (b["blind_overlap_rate"], b["blind_overlap_assessed_points"], b["blind_points"]) == (50, 2, 3)
    assert b["reasoning_efforts"][0]["blind_overlap_rate"] == 50
    assert b["blind_hit_rate"] == 33.3


@pytest.mark.parametrize(
    ("withdraw", "error"), [(None, None), ("P1", None), ("P3", None), (None, "P1"), (None, "P3")]
)
def test_blind_draft_merged_into_own_synthesis(
    tmp_path: Path, withdraw: str | None, error: str | None
) -> None:
    board = _board(tmp_path)
    rid = board.open_room(title="Blind drafts", topic="Synthesis", participants=_participants("a", "b"))["room_id"]
    post = partial(board.post, room_id=rid)
    post(participant_id="a", items=[{"body": "Draft A"}])
    post(participant_id="b", items=[{"body": "Draft B"}])
    post(participant_id="a", items=[{"body": "Synthesis"}])
    reply = partial(board.reply, room_id=rid)
    if withdraw:
        reply(participant_id="a", replies=[{"target_id": withdraw, "stance": "withdraw", "body": "Retracted"}])
    for seat, child in (("a", "P1"), ("b", "P2")):
        merge = ReplyItem(target_id=child, stance="merge_into", merge_target_id="P3", body="Same")
        reply(participant_id=seat, replies=[merge])
    board.close_room(room_id=rid, point_tags={error: ["factual_error"]} if error else None)
    models = {m["model"]: m for m in board.get_model_stats()["models"]}
    a = models["model-a"]
    assert a["blind_points"] == 1
    assert a["blind_hits"] == a["blind_matched_points"] == int(not withdraw and not error)
    assert a["reviewed_points"] == a["peer_agrees_possible"] == 1
    assert a["peer_agrees_received"] == a["agreed_points"] == int("P3" not in (withdraw, error))
    if not withdraw and not error:
        assert models["model-b"]["blind_hits"] == models["model-b"]["blind_matched_points"] == 1


def test_challenge_changed_to_question_before_withdrawal(tmp_path: Path) -> None:
    board = _board(tmp_path)
    rid = board.open_room(
        title="Withdrawal", topic="Latest stance", participants=_participants("author", "peer"), blind=False
    )["room_id"]
    board.post(room_id=rid, participant_id="author", items=[{"body": "Finding"}, {"body": "Duplicate"}])
    reply = partial(board.reply, room_id=rid)
    reply(participant_id="peer", replies=[{"target_id": "P2", "stance": "challenge", "body": "Counterexample"}])
    reply(
        participant_id="author",
        replies=[{"target_id": "P2", "stance": "merge_into", "merge_target_id": "P1", "body": "Same"}],
    )
    reply(
        participant_id="peer",
        replies=[
            {"target_id": "P1", "stance": "challenge", "body": "Same concern"},
            {"target_id": "P1", "stance": "question", "body": "Which version was checked?"},
        ],
    )
    reply(participant_id="author", replies=[{"target_id": "P1", "stance": "withdraw", "body": "Retracted"}])
    board.close_room(room_id=rid)
    peer = next(m for m in board.get_model_stats()["models"] if m["model"] == "model-peer")
    assert (peer["challenge_replies_issued"], peer["challenges_issued"], peer["challenges_upheld"]) == (2, 1, 0)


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
    assert opus["author_withdrawn_points"] == 0
    assert opus["author_withdrawal_rate"] == 0.0
    assert opus["factual_error_tagged_points"] == 1
    assert opus["factual_error_rate"] == 50.0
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


def test_legacy_actions_survive_reads_until_the_next_write(tmp_path: Path) -> None:
    board = _board(tmp_path)
    rid = board.open_room(title="Actions", topic="Resume", participants=_participants("a", "b"), blind=False)["room_id"]
    legacy = "已交盲审（1 条）"
    with closing(sqlite3.connect(board.db_path)) as conn:
        conn.execute("UPDATE participants SET last_action = ? WHERE room_id = ?", (legacy, rid))
        conn.commit()

    def action() -> str:
        read = board.read_room(room_id=rid, participant_id="a")
        return next(p["last_action"] for p in read["participants"] if p["is_self"])

    assert action() == legacy
    board.post(room_id=rid, participant_id="a", items=[{"body": "New point"}])
    assert action() == "posted"
    board.reply(room_id=rid, participant_id="a", summary="Updated")
    assert action() == "summary_updated"


def test_historical_tags_count_without_breaking_a_ranking_tie(tmp_path: Path) -> None:
    board = _board(tmp_path)
    rid = board.open_room(title="Ranking", topic="Equal support", participants=_participants("a", "b"))["room_id"]
    for seat in ("a", "b"):
        board.post(room_id=rid, participant_id=seat, items=[{"body": seat}])
    for seat, target in (("a", "P2"), ("b", "P1")):
        board.reply(room_id=rid, participant_id=seat,
                    replies=[{"target_id": target, "stance": "agree", "body": "Yes"}])
    board.close_room(room_id=rid, point_tags={"P1": ["过度设计", "over-defensive", "scope"]})
    a, b = board.get_model_stats(min_sample_threshold=1)["models"]
    assert (a["model"], b["model"]) == ("model-a", "model-b")
    assert (a["overreaction_rate"], b["overreaction_rate"]) == (100, 0)
    assert a["tags_received"] == {"过度设计": 1, "over-defensive": 1, "scope": 1}


@pytest.mark.parametrize(
    ("raw_model", "raw_effort", "expected_model", "expected_effort"),
    [
        ("gpt-6.2-astra (ultra)", "", "gpt-6.2-astra", "ultra"),
        ("claude-opus-5-5 (ultrathink)", "", "claude-opus-5-5", "ultrathink"),
        ("gemini-4-carbon (HIGH)", "", "gemini-4-carbon", "high"),
        ("gemini-4-carbon（high）", "", "gemini-4-carbon", "high"),
        ("gpt-6.2-astra (ultra)", "ultra", "gpt-6.2-astra", "ultra"),
        ("llama-3 (70b)", "", "llama-3 (70b)", ""),
        ("claude-sonnet (20250219)", "", "claude-sonnet (20250219)", ""),
        ("gpt-6.2-astra (ultra)", "max", "gpt-6.2-astra (ultra)", "max"),
        ("(high)", "", "(high)", ""),
    ],
)
def test_participant_input_normalizes_trailing_effort(
    raw_model: str, raw_effort: str, expected_model: str, expected_effort: str
) -> None:
    spec = ParticipantInput(id="seat", model=raw_model, effort=raw_effort)
    assert (spec.model, spec.effort) == (expected_model, expected_effort)


def test_stats_merges_legacy_parenthesized_effort_rows(tmp_path: Path) -> None:
    board = _board(tmp_path)
    r1 = board.open_room(
        title="Normalized room",
        topic="Normal fields",
        participants=[
            ParticipantInput(id="a", model="gpt-6.2-astra", effort="ultra"),
            ParticipantInput(id="b", model="gemini-4-carbon", effort="high"),
        ],
        blind=False,
    )["room_id"]
    board.post(room_id=r1, participant_id="a", items=[{"body": "Point 1"}])
    board.reply(
        room_id=r1,
        participant_id="b",
        replies=[{"target_id": "P1", "stance": "agree", "body": "Agreed"}],
    )
    board.close_room(room_id=r1)

    r2 = board.open_room(
        title="Legacy room",
        topic="Simulate pre-fix DB rows",
        participants=[
            ParticipantInput(id="a", model="gpt-6.2-astra", effort="xhigh"),
            ParticipantInput(id="b", model="gemini-4-carbon", effort="high"),
        ],
        blind=False,
    )["room_id"]
    # Overwrite with unnormalized legacy rows directly in SQLite.
    with closing(sqlite3.connect(board.db_path)) as conn:
        conn.execute(
            "UPDATE participants SET model = 'gpt-6.2-astra (ultra)', effort = '' "
            "WHERE room_id = ? AND participant_id = 'a'",
            (r2,),
        )
        conn.execute(
            "UPDATE participants SET model = 'gemini-4-carbon (high)', effort = '' "
            "WHERE room_id = ? AND participant_id = 'b'",
            (r2,),
        )
        conn.commit()
    board.post(room_id=r2, participant_id="a", items=[{"body": "Point 2"}])
    board.reply(
        room_id=r2,
        participant_id="b",
        replies=[{"target_id": "P1", "stance": "agree", "body": "Agreed"}],
    )
    board.close_room(room_id=r2)

    result = board.get_model_stats(min_sample_threshold=1)
    by_model = {m["model"]: m for m in result["models"]}
    assert set(by_model) == {"gpt-6.2-astra", "gemini-4-carbon"}
    assert by_model["gpt-6.2-astra"]["rooms_participated"] == 2
    assert [e["reasoning_effort"] for e in by_model["gpt-6.2-astra"]["reasoning_efforts"]] == ["ultra"]
    assert by_model["gpt-6.2-astra"]["reasoning_efforts"][0]["rooms_participated"] == 2
    assert by_model["gemini-4-carbon"]["rooms_participated"] == 2
    assert [e["reasoning_effort"] for e in by_model["gemini-4-carbon"]["reasoning_efforts"]] == ["high"]


def test_v2_to_v3_migration_and_legacy_duration_fallback(tmp_path: Path) -> None:
    db_path = tmp_path / "v2.db"
    with closing(sqlite3.connect(str(db_path))) as conn:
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
                tags_json TEXT NOT NULL DEFAULT '[]', origin_phase TEXT NOT NULL, client_msg_id TEXT,
                seq INTEGER NOT NULL, created_at REAL NOT NULL, PRIMARY KEY (room_id, id)
            );
            INSERT INTO rooms (id, title, topic, blind, phase, seq, point_counter, created_at, unlocked_at, closed_at)
            VALUES ('rm_v2', 'Legacy v2 Room', 'Timing fallback', 1, 'closed', 2, 2, 1000.0, 1130.0, 1200.0);
            INSERT INTO participants (room_id, participant_id, seat, model, effort, first_read_at, blind_done)
            VALUES
                ('rm_v2', 'a', 'Seat-A', 'fast-model', 'high', 1010.0, 1),
                ('rm_v2', 'b', 'Seat-B', 'slow-model', 'high', 1010.0, 1);
            INSERT INTO entries (id, room_id, parent_id, author_id, title, body, origin_phase, seq, created_at)
            VALUES
                ('P1', 'rm_v2', NULL, 'a', 'Fast', 'Fast note', 'blind', 1, 1040.0),
                ('P2', 'rm_v2', NULL, 'b', 'Slow', 'Slow note', 'blind', 2, 1130.0);
            PRAGMA user_version = 2;
            """
        )

    board = DiscussionBoard(db_path)
    with closing(sqlite3.connect(str(db_path))) as conn:
        assert conn.execute("PRAGMA user_version").fetchone()[0] == SCHEMA_VERSION
        cols = {str(r[1]) for r in conn.execute("PRAGMA table_info(participants)").fetchall()}
        assert "blind_submitted_at" in cols

    stats = board.get_model_stats(min_sample_threshold=1)
    assert stats["timed_rooms"] == 1
    by_model = {m["model"]: m for m in stats["models"]}
    # 30s vs 120s -> geomean 60s -> 0.50x vs 2.00x
    assert by_model["fast-model"]["duration_samples"] == 1
    assert by_model["fast-model"]["relative_duration"] == 0.5
    assert by_model["fast-model"]["avg_duration_seconds"] == 30.0
    assert by_model["slow-model"]["duration_samples"] == 1
    assert by_model["slow-model"]["relative_duration"] == 2.0
    assert by_model["slow-model"]["avg_duration_seconds"] == 120.0


def test_normalized_duration_cross_project_invariance_and_edge_cases(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    import deliberation_mcp.board as board_mod

    now = [0.0]
    monkeypatch.setattr(board_mod.time, "time", lambda: now[0])
    board = _board(tmp_path)

    # Room 1 (small project): fast=30s (posts), slow=120s (empty blind pass) -> 0.50x vs 2.00x.
    now[0] = 0.0
    r1 = board.open_room(
        title="Small project",
        topic="Quick check",
        participants=[
            ParticipantInput(id="a", model="model-a", effort="high"),
            ParticipantInput(id="b", model="model-b", effort="high"),
        ],
    )["room_id"]
    now[0] = 10.0
    board.read_room(room_id=r1, participant_id="a")
    now[0] = 15.0
    board.read_room(room_id=r1, participant_id="b")
    now[0] = 40.0
    board.post(room_id=r1, participant_id="a", items=[PostItem(body="Point A")])
    now[0] = 135.0
    board.post(room_id=r1, participant_id="b", items=[])  # Empty blind pass still timed via blind_submitted_at.
    # Open-phase waiting/reads must not distort first-pass timing.
    now[0] = 500.0
    board.read_room(room_id=r1, participant_id="a")
    board.reply(room_id=r1, participant_id="b", replies=[ReplyItem(target_id="P1", stance="agree", body="OK")])
    now[0] = 510.0
    board.close_room(room_id=r1)

    # Room 2 (10x larger project, swapped speed): model-a(max)=1200s, model-b(high)=300s (no room_read -> fallback created_at).
    now[0] = 1000.0
    r2 = board.open_room(
        title="Huge project",
        topic="Deep audit",
        participants=[
            ParticipantInput(id="a", model="model-a", effort="max"),
            ParticipantInput(id="b", model="model-b", effort="high"),
        ],
    )["room_id"]
    now[0] = 1100.0
    board.read_room(room_id=r2, participant_id="a")
    now[0] = 1300.0
    board.post(room_id=r2, participant_id="b", items=[PostItem(body="Skipped read")])
    now[0] = 2300.0
    board.post(room_id=r2, participant_id="a", items=[PostItem(body="Deep note")])
    now[0] = 2310.0
    board.close_room(room_id=r2)

    stats_2 = board.get_model_stats(min_sample_threshold=1)
    assert stats_2["timed_rooms"] == 2
    by_m2 = {m["model"]: m for m in stats_2["models"]}
    # Geometric mean of 0.50x and 2.00x is exactly 1.00x (scale-invariant & multiplicatively symmetric).
    assert by_m2["model-a"]["duration_samples"] == 2
    assert by_m2["model-a"]["relative_duration"] == 1.0
    assert by_m2["model-a"]["avg_duration_seconds"] == 615.0
    eff_a = {e["reasoning_effort"]: e for e in by_m2["model-a"]["reasoning_efforts"]}
    assert (eff_a["high"]["relative_duration"], eff_a["max"]["relative_duration"]) == (0.5, 2.0)
    assert by_m2["model-b"]["duration_samples"] == 2
    assert by_m2["model-b"]["relative_duration"] == 1.0
    assert by_m2["model-b"]["avg_duration_seconds"] == 210.0

    # Room 3 (blind=False): open-only first contribution also normalizes (20s vs 80s -> 0.50x vs 2.00x).
    now[0] = 5000.0
    r3 = board.open_room(
        title="Open Q&A",
        topic="No blind round",
        participants=[
            ParticipantInput(id="a", model="model-a", effort="high"),
            ParticipantInput(id="b", model="model-b", effort="high"),
        ],
        blind=False,
    )["room_id"]
    now[0] = 5010.0
    board.read_room(room_id=r3, participant_id="a")
    board.read_room(room_id=r3, participant_id="b")
    now[0] = 5030.0
    board.post(room_id=r3, participant_id="a", items=[PostItem(body="Open point")])
    now[0] = 5090.0
    board.reply(room_id=r3, participant_id="b", replies=[ReplyItem(target_id="P1", stance="agree", body="Agreed")])
    now[0] = 5100.0
    board.close_room(room_id=r3)

    # Room 4 (only 1 seat submitted before early unlock): excluded from timed_rooms.
    now[0] = 6000.0
    r4 = board.open_room(
        title="Single timed seat",
        topic="Other seat skipped",
        participants=[
            ParticipantInput(id="a", model="model-a", effort="high"),
            ParticipantInput(id="b", model="model-b", effort="high"),
        ],
    )["room_id"]
    now[0] = 6010.0
    board.read_room(room_id=r4, participant_id="a")
    now[0] = 6050.0
    board.post(room_id=r4, participant_id="a", items=[PostItem(body="Solo")])
    now[0] = 6060.0
    board.unlock_room(room_id=r4)
    board.close_room(room_id=r4)

    stats_4 = board.get_model_stats(min_sample_threshold=1)
    assert stats_4["rooms_scanned"] == 4
    assert stats_4["timed_rooms"] == 3
    by_m4 = {m["model"]: m for m in stats_4["models"]}
    # 0.5 * 2.0 * 0.5 -> cbrt(0.5) = 0.79; 2.0 * 0.5 * 2.0 -> cbrt(2.0) = 1.26
    assert by_m4["model-a"]["duration_samples"] == 3
    assert by_m4["model-a"]["relative_duration"] == 0.79
    assert by_m4["model-b"]["duration_samples"] == 3
    assert by_m4["model-b"]["relative_duration"] == 1.26


def _replies(board: DiscussionBoard, rid: str, script: list[tuple[str, str, str]]) -> None:
    for seat, target, stance in script:
        board.reply(room_id=rid, participant_id=seat, replies=[{"target_id": target, "stance": stance, "body": stance}])


def test_relative_support_weights_rooms_and_excludes_other_efforts_of_self(tmp_path: Path) -> None:
    board = _board(tmp_path)
    roster = [
        {"id": "a", "model": "A", "effort": "max"},
        {"id": "a2", "model": "A", "effort": "high"},
        {"id": "b", "model": "B"},
    ]
    start = partial(board.open_room, title="Comparison", topic="Support", blind=False)
    # A gets 5/6 and B gets 0/1. The two A efforts see the same outside baseline.
    rid = start(participants=roster)["room_id"]
    board.post(room_id=rid, participant_id="a", items=[{"body": str(i)} for i in range(5)])
    board.post(room_id=rid, participant_id="a2", items=[{"body": "Different effort"}])
    board.post(room_id=rid, participant_id="b", items=[{"body": "Other model"}])
    _replies(board, rid, [("b", f"P{i}", "agree") for i in range(1, 6)])
    _replies(board, rid, [("b", "P6", "challenge"), ("a", "P7", "challenge")])
    board.close_room(room_id=rid)

    # A gets 0/1 and B gets 1/1. This smaller room has equal weight.
    rid = start(participants=roster)["room_id"]
    board.post(room_id=rid, participant_id="a", items=[{"body": "A"}])
    board.post(room_id=rid, participant_id="b", items=[{"body": "B"}])
    _replies(board, rid, [("b", "P1", "challenge"), ("a", "P2", "agree")])
    board.close_room(room_id=rid)
    stats = board.get_model_stats(min_sample_threshold=1)
    b, a = stats["models"]
    assert stats["comparable_rooms"] == 2
    assert a["model"] == "A" and a["agreement_rate"] > b["agreement_rate"]
    assert (a["relative_support_pp"], b["relative_support_pp"]) == (-8.3, 8.3)
    assert (a["relative_contested_pp"], b["relative_contested_pp"]) == (8.3, -8.3)
    assert (a["matched_support_rate"], a["matched_peer_support_rate"]) == (41.7, 50.0)
    assert (a["matched_contested_rate"], a["matched_peer_contested_rate"]) == (58.3, 50.0)
    assert (a["comparable_rooms"], a["comparable_reviewed_points"]) == (2, 7)
    high, maximum = a["reasoning_efforts"]
    assert (high["relative_support_pp"], high["comparable_rooms"]) == (0, 1)
    assert (maximum["relative_support_pp"], maximum["comparable_rooms"]) == (0, 2)
    assert high["relative_contested_pp"] == maximum["relative_contested_pp"] == 0

    # No outside model with a reviewed point, even though each seat gets a vote.
    rid = start(participants=roster[:2])["room_id"]
    for who in ("a", "a2"):
        board.post(room_id=rid, participant_id=who, items=[{"body": who}])
    _replies(board, rid, [("a", "P2", "agree"), ("a2", "P1", "agree")])
    board.close_room(room_id=rid)
    limited = board.get_model_stats(limit_rooms=1)
    assert limited["comparable_rooms"] == 0
    assert limited["models"][0]["relative_support_pp"] is None
    assert limited["models"][0]["matched_peer_support_rate"] is None
    assert limited["models"][0]["relative_contested_pp"] is None
    assert limited["models"][0]["matched_peer_contested_rate"] is None
    assert board.get_model_stats(min_sample_threshold=1)["models"][1]["relative_support_pp"] == -8.3


def test_relative_contested_uses_settled_disputes_and_pooled_peer_points(tmp_path: Path) -> None:
    board = _board(tmp_path)
    rid = board.open_room(
        title="Relative rates", topic="Open points", participants=_participants("a", "b", "c"), blind=False
    )["room_id"]
    for seat, count in (("a", 1), ("b", 3), ("c", 1)):
        board.post(room_id=rid, participant_id=seat, items=[{"body": str(i)} for i in range(count)])
    _replies(board, rid, [
        ("b", "P1", "question"), ("a", "P2", "agree"), ("a", "P3", "agree"),
        ("a", "P4", "refine"), ("a", "P5", "agree"),
    ])
    board.close_room(room_id=rid, point_tags={"P3": ["factual_error"]})
    a = next(m for m in board.get_model_stats()["models"] if m["model"] == "model-a")
    # A's question-only point is neither supported nor disputed. Peers have 2/4 and 1/4.
    assert (a["matched_support_rate"], a["matched_contested_rate"]) == (0, 0)
    assert (a["relative_support_pp"], a["relative_contested_pp"]) == (-50, -25)


def test_adoption_and_corrections_need_independent_settlement_evidence(tmp_path: Path) -> None:
    board = _board(tmp_path)
    rid = board.open_room(
        title="Evidence", topic="Decision", participants=_participants("a", "b", "c"), blind=False
    )["room_id"]
    board.post(room_id=rid, participant_id="a", items=[{"body": f"Proposal {i}"} for i in range(4)])
    _replies(board, rid, [
        ("b", "P1", "challenge"), ("b", "P1", "refine"), ("c", "P1", "question"),
        ("a", "P1", "refine"), ("b", "P2", "challenge"), ("a", "P2", "withdraw"),
        ("b", "P3", "challenge"), ("a", "P3", "refine"), ("c", "P3", "agree"),
    ])
    close = partial(board.close_room, room_id=rid)
    close(decision="Adopt P1", point_tags={"P3": ["custom"]})

    def results() -> dict[str, dict]:
        return {m["model"]: m for m in board.get_model_stats()["models"]}

    unassessed = results()
    assert unassessed["model-a"]["adoption_rate"] is None
    assert unassessed["model-b"]["effective_correction_rate"] is None
    assert unassessed["model-b"]["challenges_upheld"] == 1
    close(point_tags={
        "P1": ["adopted", "corrected_by:R1", "corrected_by:r2", "custom"],
        "P2": ["not_adopted", "no_correction"],
        "P4": ["采纳修订"],
    })
    points = {p["id"]: p for p in board.get_viewer_snapshot(room_id=rid)["points"]}
    assert points["P1"]["status"] == "contested" and points["P1"]["adopted"]
    assert points["P1"]["corrected_by"] == ["R1", "R2"]
    assert points["P2"]["corrected_by"] == [] and not points["P2"]["adopted"]
    assert "adopted" not in points["P3"] and "corrected_by" not in points["P3"]
    models = results()
    a, b, c = (models[f"model-{s}"] for s in "abc")
    assert (a["adopted_points"], a["adoption_assessed_points"], a["adoption_rate"]) == (2, 3, 66.7)
    assert a["effective_correction_rate"] is None
    assert (b["effective_corrections"], b["correction_assessed_points"], b["effective_correction_rate"]) == (1, 2, 50)
    assert (c["effective_corrections"], c["correction_assessed_points"], c["effective_correction_rate"]) == (0, 1, 0)
    assert b["reasoning_efforts"][0]["effective_correction_rate"] == 50
    assert a["reasoning_efforts"][0]["adoption_rate"] == 66.7
    close(point_tags={"P1": [], "P2": [], "P4": []})
    assert results() == unassessed


def test_correction_credit_stays_on_the_direct_point_across_a_merge(tmp_path: Path) -> None:
    board = _board(tmp_path)
    rid = board.open_room(
        title="Merge", topic="Correction", participants=_participants("a", "b", "c"), blind=False
    )["room_id"]
    for who in ("a", "b"):
        board.post(room_id=rid, participant_id=who, items=[{"body": who}])
    _replies(board, rid, [("a", "P2", "challenge")])
    board.reply(room_id=rid, participant_id="b", replies=[
        {"target_id": "P2", "stance": "merge_into", "merge_target_id": "P1", "body": "Same topic"},
    ])
    _replies(board, rid, [
        ("a", "P2", "comment"), ("b", "P2", "refine"), ("c", "P2", "question"),
    ])
    # R1 was from a peer when written. R3 and R4 are by the canonical and original authors.
    for point, reply in (("P1", "R1"), ("P2", "R3"), ("P2", "R4")):
        with pytest.raises(BoardError, match="INVALID_INPUT"):
            board.close_room(room_id=rid, point_tags={point: [f"corrected_by:{reply}"]})
    board.close_room(room_id=rid, point_tags={"P2": ["adopted", "corrected_by:R1", "corrected_by:R5"]})
    models = {m["model"]: m for m in board.get_model_stats()["models"]}
    assert models["model-a"]["adoption_rate"] is None
    assert models["model-b"]["adoption_rate"] == 100
    assert models["model-b"]["effective_correction_rate"] is None
    for who in ("model-a", "model-c"):
        assert (models[who]["effective_corrections"], models[who]["correction_assessed_points"]) == (1, 1)


def test_invalid_correction_references_roll_back_and_keep_freeform_tags(tmp_path: Path) -> None:
    board = _board(tmp_path)
    rid = board.open_room(title="Scope", topic="ID", participants=_participants("a", "b"), blind=False)["room_id"]
    board.post(room_id=rid, participant_id="a", items=[{"body": "One"}, {"body": "Two"}])
    _replies(board, rid, [
        ("b", "P1", "challenge"), ("a", "P1", "refine"), ("b", "P2", "challenge"),
        ("b", "P1", "agree"), ("a", "P1", "withdraw"), ("b", "P1", "challenge"),
    ])
    marker = board.get_room_marker(rid)
    for tags in (
        ["adopted", "not_adopted"], ["no_correction", "corrected_by:R1"],
        ["corrected_by:R2"], ["corrected_by:R3"], ["corrected_by:R4"],
        ["corrected_by:R6"], ["corrected_by:R99"], ["corrected_by:"],
    ):
        with pytest.raises(BoardError, match="INVALID_INPUT"):
            board.close_room(room_id=rid, point_tags={"P2": ["adopted"], "P1": tags})
        assert board.get_room_marker(rid) == marker
    assert not any(p["tags"] for p in board.read_room(room_id=rid)["points"])
    board.close_room(room_id=rid, point_tags={"P2": ["not_adopted", "custom"]})
    author = next(m for m in board.get_model_stats()["models"] if m["model"] == "model-a")
    assert author["adoption_rate"] == 0 and author["tags_received"]["custom"] == 1


@pytest.mark.parametrize(
    ("script", "tags", "upheld"),
    [
        # Challenger endorses the author's withdrawal afterwards: credit kept.
        ([("peer", "P1", "challenge"), ("author", "P1", "withdraw"), ("peer", "P1", "agree")], None, 1),
        # Author accepts via refine, challenger agrees with the fix, chair tags the original claim.
        ([("peer", "P1", "challenge"), ("author", "P1", "refine"), ("peer", "P1", "agree")], ["factual_error"], 1),
        # Abandoned before any author reply: no credit, whatever the settlement.
        ([("peer", "P1", "challenge"), ("peer", "P1", "agree"), ("author", "P1", "refine")], ["factual_error"], 0),
        ([("peer", "P1", "challenge"), ("peer", "P1", "withdraw"), ("author", "P1", "withdraw")], None, 0),
        # Answered and conceded, but the point stood: nothing to uphold.
        ([("peer", "P1", "challenge"), ("author", "P1", "comment"), ("peer", "P1", "agree")], None, 0),
        # Piling onto an already-withdrawn point is neither issued nor upheld.
        ([("author", "P1", "withdraw"), ("peer", "P1", "challenge")], None, None),
    ],
)
def test_upheld_challenges_survive_agreeing_with_the_correction(
    tmp_path: Path, script: list[tuple[str, str, str]], tags: list[str] | None, upheld: int | None
) -> None:
    board = _board(tmp_path)
    rid = board.open_room(title="Upheld", topic="Credit", participants=_participants("author", "peer", "third"), blind=False)["room_id"]
    board.post(room_id=rid, participant_id="author", items=[{"body": "Claim"}])
    _replies(board, rid, [*script, ("third", "P1", "agree")])
    board.close_room(room_id=rid, point_tags={"P1": tags} if tags else None)
    models = {m["model"]: m for m in board.get_model_stats()["models"]}
    peer, author = models["model-peer"], models["model-author"]
    assert (peer["challenges_issued"], peer["challenges_upheld"]) == (int(upheld is not None), upheld or 0)
    refuted = tags is not None or any(st == "withdraw" and seat == "author" for seat, _, st in script)
    # Refuted points earn no peer endorsement, including agreement with the correction.
    assert author["peer_agrees_received"] == (0 if refuted else 2)


def test_author_withdrawal_freezes_stances_and_review_status(tmp_path: Path) -> None:
    board = _board(tmp_path)
    rid = board.open_room(title="Freeze", topic="Terminal", participants=_participants("author", "peer"), blind=False)["room_id"]
    board.post(room_id=rid, participant_id="author", items=[{"body": "Self-corrected"}, {"body": "Reviewed"}])
    _replies(board, rid, [
        ("peer", "P2", "challenge"), ("author", "P2", "withdraw"), ("peer", "P2", "agree"),
        ("author", "P1", "withdraw"), ("peer", "P1", "agree"),
    ])
    points = {p["id"]: p for p in board.read_room(room_id=rid)["points"]}
    assert points["P2"]["stances"]["agree"] == []
    assert len(points["P2"]["stances"]["challenge"]) == 1
    assert len(points["P2"]["replies"]) == 3  # Later replies remain readable in the thread.
    board.close_room(room_id=rid)
    author = next(m for m in board.get_model_stats()["models"] if m["model"] == "model-author")
    # P1 was withdrawn before any peer review, so only P2 is a reviewed withdrawal.
    assert (author["author_withdrawn_points"], author["reviewed_points"], author["withdrawn_points"]) == (2, 1, 1)
    assert author["peer_agrees_received"] == 0


@pytest.mark.parametrize(("tagged", "upheld"), [("P2", 1), ("P1", 1), (None, 0)])
def test_challenge_on_merged_child_is_upheld_by_child_refutation(
    tmp_path: Path, tagged: str | None, upheld: int
) -> None:
    board = _board(tmp_path)
    rid = board.open_room(title="Child", topic="Merge", participants=_participants("a", "b", "peer"), blind=False)["room_id"]
    board.post(room_id=rid, participant_id="a", items=[{"body": "Canonical"}])
    board.post(room_id=rid, participant_id="b", items=[{"body": "Overstated duplicate"}])
    _replies(board, rid, [("peer", "P2", "challenge"), ("b", "P2", "refine"), ("peer", "P2", "agree")])
    board.reply(
        room_id=rid, participant_id="b",
        replies=[{"target_id": "P2", "stance": "merge_into", "merge_target_id": "P1", "body": "Same"}],
    )
    board.close_room(room_id=rid, point_tags={tagged: ["factual_error"]} if tagged else None)
    peer = next(m for m in board.get_model_stats()["models"] if m["model"] == "model-peer")
    assert (peer["challenges_issued"], peer["challenges_upheld"]) == (1, upheld)


def test_reply_mix_counts_only_replies_to_peers(tmp_path: Path) -> None:
    board = _board(tmp_path)
    rid = board.open_room(title="Mix", topic="Self replies", participants=_participants("a", "b"), blind=False)["room_id"]
    board.post(room_id=rid, participant_id="a", items=[{"body": "A1"}, {"body": "A2"}])
    board.post(room_id=rid, participant_id="b", items=[{"body": "B dup of A1"}])
    _replies(board, rid, [
        ("a", "P1", "refine"), ("a", "P1", "agree"), ("a", "P1", "comment"), ("a", "P2", "withdraw"),
        ("a", "P3", "challenge"), ("b", "P1", "refine"),
    ])
    board.reply(
        room_id=rid, participant_id="b",
        replies=[{"target_id": "P3", "stance": "merge_into", "merge_target_id": "P1", "body": "Same"}],
    )
    # After the merge, a reply on P3 targets a's own canonical point.
    _replies(board, rid, [("a", "P3", "agree"), ("b", "P1", "agree")])
    board.close_room(room_id=rid)
    models = {m["model"]: m for m in board.get_model_stats()["models"]}
    a, b = models["model-a"], models["model-b"]
    assert (a["replies_total"], a["challenge_replies_issued"], a["agrees_issued"], a["refines_issued"]) == (1, 1, 0, 0)
    assert (a["challenge_rate"], a["agree_rate_given"]) == (100.0, 0.0)
    assert (b["replies_total"], b["refines_issued"], b["agrees_issued"], b["refine_rate"]) == (2, 1, 1, 50.0)


def test_merged_child_author_reply_does_not_land_unrelated_canonical_challenge(tmp_path: Path) -> None:
    board = _board(tmp_path)
    rid = board.open_room(title="Scoped", topic="Landing", participants=_participants("a", "b", "peer"), blind=False)["room_id"]
    board.post(room_id=rid, participant_id="a", items=[{"body": "Canonical"}])
    board.post(room_id=rid, participant_id="b", items=[{"body": "Child"}])
    # peer challenges P1, b replies on own P2 (unrelated), peer drops P1 challenge before a ever replies;
    # meanwhile a's pre-merge challenge on b's P2 IS answered by b and P2 is tagged factual_error.
    _replies(board, rid, [
        ("peer", "P1", "challenge"),
        ("a", "P2", "challenge"),
        ("b", "P2", "refine"),
        ("peer", "P1", "agree"),
    ])
    board.reply(
        room_id=rid, participant_id="b",
        replies=[{"target_id": "P2", "stance": "merge_into", "merge_target_id": "P1", "body": "Same"}],
    )
    board.close_room(room_id=rid, point_tags={"P1": ["factual_error"], "P2": ["factual_error"]})
    models = {m["model"]: m for m in board.get_model_stats()["models"]}
    assert (models["model-peer"]["challenges_issued"], models["model-peer"]["challenges_upheld"]) == (1, 0)
    assert (models["model-a"]["challenges_issued"], models["model-a"]["challenges_upheld"]) == (1, 1)
