"""Evidence for individual points stays independent of seat completion and voting."""

from __future__ import annotations

import json
import sqlite3
from concurrent.futures import ThreadPoolExecutor
from contextlib import closing
from pathlib import Path
from threading import Barrier

import pytest

from deliberation_mcp.board import BoardError, DiscussionBoard
from deliberation_mcp.db import SCHEMA_VERSION


@pytest.fixture
def board(tmp_path: Path) -> DiscussionBoard:
    return DiscussionBoard(tmp_path / "review.db")


def _room(board: DiscussionBoard, seats: str = "abc", **options: bool) -> str:
    return board.open_room(
        title="Review",
        topic="Pick a design",
        require_review=True,
        participants=[{"model": f"model-{s}", "id": s} for s in seats],
        **options,
    )["room_id"]


def _reply(
    board: DiscussionBoard, rid: str, seat: str, target: str, stance: str, body: str, **kw: object
) -> str:
    return board.reply(
        room_id=rid,
        participant_id=seat,
        replies=[{"target_id": target, "stance": stance, "body": body, **kw}],
    )["created_ids"][0]


def test_all_done_with_no_replies_exposes_only_the_missing_points(board: DiscussionBoard) -> None:
    seats = "abcde"
    rid = _room(board, seats)
    for seat in seats:
        blind = board.read_room(room_id=rid, participant_id=seat)
        assert blind["require_review"] and "coverage" not in blind
        board.post(room_id=rid, participant_id=seat, items=[{"body": f"Option {seat}"}])
    for seat in seats:
        board.read_room(room_id=rid, participant_id=seat)
        receipt = board.reply(room_id=rid, participant_id=seat, done=True)
    assert receipt["progress"]["all_done"]
    marker = board.get_room_marker(rid)
    view = board.read_room(room_id=rid)
    assert view["coverage"]["missing"] == ["P1", "P2", "P3", "P4", "P5"]
    assert "model-" not in json.dumps(view)
    with pytest.raises(BoardError, match="REVIEW_REQUIRED"):
        board.close_room(room_id=rid, decision="Silent close")
    with pytest.raises(BoardError, match="REVIEW_INCOMPLETE.*P1.*P5"):
        board.close_room(room_id=rid, review={"seq": view["seq"]})
    assert board.get_room_marker(rid) == marker
    assert board.read_room(room_id=rid)["phase"] == "open"

    # One peer can check multiple points with explicit cross-references.
    _reply(board, rid, "a", "P1", "refine", "Author's own edit")
    _reply(board, rid, "b", "P1", "agree", "Yes")
    _reply(board, rid, "c", "P1", "comment", "P2 in prose is ambiguous")
    assert board.read_room(room_id=rid)["coverage"]["missing"] == ["P2", "P3", "P4", "P5"]
    _reply(board, rid, "d", "P2", "refine", "The trace rules out P2 and P3.", refs=["P3", "P4"])
    _reply(board, rid, "e", "P4", "agree", "I reproduced the result.", refs=["trace.txt"])
    view = board.read_room(room_id=rid)
    assert view["coverage"] == {
        "missing": ["P5"],
        "candidates": {"P1": ["R3"], "P2": ["R4"], "P3": ["R4"], "P4": ["R5"]},
        "objections": {},
    }
    _reply(board, rid, "a", "P5", "comment", "I checked the final constraint.")
    review = {
        "seq": board.read_room(room_id=rid)["seq"],
        "evidence": {"P1": "R3", "P2": "R4", "P3": "R4", "P4": "R5", "P5": "R6"},
    }
    closed = board.close_room(room_id=rid, review=review, decision="Keep P4")
    assert not closed["coverage"]["missing"]
    assert closed["review"]["evidence"] == review["evidence"]
    assert closed["phase"] == "closed"


def test_question_on_agreed_point_and_unresolved_challenge_survive_tagging(
    board: DiscussionBoard,
) -> None:
    rid = _room(board, "abcde", blind=False)
    board.post(room_id=rid, participant_id="a", items=[{"body": "One"}, {"body": "Two"}])
    _reply(board, rid, "b", "P1", "agree", "Looks good")
    _reply(board, rid, "c", "P1", "question", "How does it behave offline?")
    _reply(board, rid, "b", "P2", "challenge", "The benchmark omits mobile.")
    _reply(board, rid, "a", "P1", "refine", "The cache is available offline.")
    view = board.read_room(room_id=rid)
    assert view["points"][0]["status"] == "agreed"
    assert view["coverage"]["missing"] == ["P1"]
    assert view["coverage"]["objections"] == {"R2": "P1", "R3": "P2"}
    _reply(board, rid, "d", "P1", "comment", "The local test used the cache.")
    view = board.read_room(room_id=rid)
    review = {"seq": view["seq"], "evidence": {"P1": "R5", "P2": "R3", "R2": "R4"}}
    with pytest.raises(BoardError, match="REVIEW_INCOMPLETE.*R3"):
        board.close_room(room_id=rid, review=review)
    reason = "No mobile device available. Limit the rollout to desktop."
    review["unresolved"] = {"R3": reason}
    closed = board.close_room(
        room_id=rid, decision="Desktop", summary="Verified offline.", review=review
    )
    assert closed["review"] == review
    assert "R3" in closed["markdown"] and reason in closed["markdown"]
    assert "question 1" in closed["markdown"] and "pending 2" in closed["markdown"]
    assert closed["summary"] == "Verified offline."
    reopened = DiscussionBoard(board.db_path)
    tagged = reopened.close_room(room_id=rid, point_tags={"P1": ["adopted"]})
    assert tagged["decision"] == "Desktop" and tagged["review"] == review
    assert reopened.read_room(room_id=rid)["review"] == review
    assert reopened.get_viewer_snapshot(room_id=rid)["review"] == review


def test_no_self_approval_stale_snapshot_or_invalid_objection_response(
    board: DiscussionBoard,
) -> None:
    rid = _room(board, blind=False)
    board.post(room_id=rid, participant_id="a", items=[{"body": "One"}, {"body": "Two"}])
    _reply(board, rid, "a", "P1", "refine", "Already tested")
    _reply(board, rid, "b", "P1", "agree", "Yes")
    _reply(board, rid, "c", "P1", "challenge", "Counterexample")
    _reply(board, rid, "c", "P1", "comment", "My own follow-up")
    _reply(board, rid, "b", "P2", "comment", "A different point")
    view = board.read_room(room_id=rid)
    valid = {"P1": "R3", "P2": "R5"}
    for patch in (
        {"P1": "R1"},
        {"P1": "R2"},
        {"P1": "R5"},
        {"P9": "R5"},
        {"R3": "R1"},
        {"R3": "R4"},
        {"R3": "R5"},
        {"R3": "R99"},
    ):
        with pytest.raises(BoardError, match="INVALID_REVIEW"):
            board.close_room(room_id=rid, review={"seq": view["seq"], "evidence": valid | patch})
    for reasons in ({"R3": "  "}, {"P1": "Skip"}, {"R99": "Unknown"}):
        with pytest.raises(BoardError, match="INVALID_REVIEW"):
            board.close_room(
                room_id=rid,
                review={
                    "seq": view["seq"],
                    "evidence": valid,
                    "unresolved": reasons,
                },
            )
    assert board.read_room(room_id=rid) == view
    _reply(board, rid, "a", "P2", "refine", "Both use the fallback.", refs=["R3"])
    evidence = valid | {"R3": "R6"}
    with pytest.raises(BoardError, match="STALE_REVIEW"):
        board.close_room(
            room_id=rid,
            review={"seq": view["seq"], "evidence": valid, "unresolved": {"R3": "Not known"}},
        )
    seq = board.read_room(room_id=rid)["seq"]
    with pytest.raises(BoardError, match="INVALID_REVIEW"):
        board.close_room(
            room_id=rid,
            review={"seq": seq, "evidence": evidence, "unresolved": {"R3": "Contradictory"}},
        )
    checked = board.close_room(room_id=rid, review={"seq": seq, "evidence": evidence})
    assert checked["review"]["evidence"] == evidence


def test_merges_carry_peer_checks_and_each_outstanding_issue(board: DiscussionBoard) -> None:
    rid = _room(board, "abcd", blind=False)
    for seat in "abc":
        board.post(room_id=rid, participant_id=seat, items=[{"body": f"Option {seat}"}])
    _reply(board, rid, "b", "P2", "refine", "My own update")
    _reply(board, rid, "a", "P2", "challenge", "Cold start is slower")
    _reply(board, rid, "c", "P2", "challenge", "Memory usage doubles")
    _reply(board, rid, "c", "P2", "question", "What about timeouts?")
    _reply(board, rid, "b", "P2", "merge_into", "Same design", merge_target_id="P1")
    _reply(board, rid, "c", "P1", "refine", "Another measurement")
    _reply(board, rid, "d", "P1", "question", "Another issue?")
    _reply(board, rid, "d", "P1", "withdraw", "Misread the trace")
    _reply(board, rid, "a", "P3", "question", "Why a third option?")
    _reply(board, rid, "c", "P3", "withdraw", "Dropping it")
    # R2 was a genuine peer objection before its author became the canonical author.
    assert board.read_room(room_id=rid)["coverage"] == {
        "missing": [],
        "candidates": {"P1": ["R3", "R6"]},
        "objections": {"R2": "P1", "R3": "P1", "R4": "P1"},
    }
    _reply(board, rid, "b", "P1", "refine", "Cold start now uses a local index.", refs=["R2"])
    _reply(board, rid, "c", "P1", "agree", "Both my concerns are resolved")
    view = board.read_room(room_id=rid)
    assert view["coverage"]["objections"] == {"R2": "P1"}
    review = {"seq": view["seq"], "evidence": {"P1": "R3", "R2": "R11"}}
    closed = board.close_room(room_id=rid, review=review, decision="Keep the index")
    retry = board.close_room(room_id=rid, review=review, decision="Keep the index")
    assert retry["seq"] == closed["seq"]
    with pytest.raises(BoardError, match="ROOM_CLOSED"):
        board.close_room(room_id=rid, review={"seq": closed["seq"]})


def test_blind_overlap_cannot_certify_a_point(board: DiscussionBoard) -> None:
    rid = _room(board)
    for seat in "ab":
        board.post(room_id=rid, participant_id=seat, items=[{"body": "Same idea"}])
    with pytest.raises(BoardError, match="PHASE_MISMATCH"):
        board.close_room(room_id=rid, review={"seq": 2})
    board.unlock_room(room_id=rid)
    _reply(board, rid, "b", "P2", "merge_into", "Same", merge_target_id="P1")
    view = board.read_room(room_id=rid)
    assert view["points"][0]["independent_blind_hits"] == 2
    assert view["coverage"]["missing"] == ["P1"]
    with pytest.raises(BoardError, match="PARTICIPANT_EXCLUDED"):
        _reply(board, rid, "c", "P1", "comment", "Late reviewer")
    with pytest.raises(BoardError, match="REVIEW_INCOMPLETE.*P1"):
        board.close_room(room_id=rid, review={"seq": view["seq"]}, point_tags={"P1": ["adopted"]})
    assert board.read_room(room_id=rid) == view
    _reply(board, rid, "b", "P1", "comment", "A separate test found an edge case.")
    view = board.read_room(room_id=rid)
    assert view["coverage"]["candidates"] == {"P1": ["R2"]}
    # A material counterexample in an ordinary comment can also be tracked.
    review = {"seq": view["seq"], "evidence": {"P1": "R2"}, "unresolved": {"R2": "Trace missing."}}
    assert board.close_room(room_id=rid, review=review)["review"] == review


def test_new_point_racing_with_close_is_reviewed_or_rejected(board: DiscussionBoard) -> None:
    rid = _room(board, blind=False)
    board.post(room_id=rid, participant_id="a", items=[{"body": "First proposal"}])
    _reply(board, rid, "b", "P1", "comment", "Measured the baseline.")
    review = {"seq": board.read_room(room_id=rid)["seq"], "evidence": {"P1": "R1"}}
    start = Barrier(2, timeout=5)

    def race(operation: str) -> str:
        start.wait()
        try:
            if operation == "post":
                board.post(room_id=rid, participant_id="c", items=[{"body": "Late proposal"}])
            else:
                board.close_room(room_id=rid, review=review)
        except BoardError as exc:
            return exc.code
        return "ok"

    with ThreadPoolExecutor(max_workers=2) as pool:
        result = tuple(pool.map(race, ("post", "close")))
    final = board.read_room(room_id=rid)
    if result == ("ok", "STALE_REVIEW"):
        assert final["phase"] == "open" and final["coverage"]["missing"] == ["P2"]
    else:
        assert result == ("ROOM_CLOSED", "ok")
        assert final["phase"] == "closed" and len(final["points"]) == 1


def test_upgrade_v3_preserves_unchecked_rooms_and_supports_new_reviews(
    board: DiscussionBoard,
) -> None:
    rid = board.open_room(
        title="Existing",
        topic="Original topic",
        participants=[
            {"model": "x", "id": "a"},
            {"model": "y", "id": "b"},
        ],
        blind=False,
    )["room_id"]
    board.post(room_id=rid, participant_id="a", items=[{"body": "Original point"}])
    with closing(sqlite3.connect(board.db_path)) as db:
        db.execute("ALTER TABLE rooms DROP COLUMN require_review")
        db.execute("ALTER TABLE rooms DROP COLUMN review_json")
        db.execute("PRAGMA user_version = 3")
    upgraded = DiscussionBoard(board.db_path)
    view = upgraded.read_room(room_id=rid)
    assert not view["require_review"] and view["points"][0]["body"] == "Original point"
    assert view["coverage"]["missing"] == ["P1"]
    assert upgraded.close_room(room_id=rid, decision="Old client")["decision"] == "Old client"
    new_rid = _room(upgraded, blind=False)
    with pytest.raises(BoardError, match="REVIEW_REQUIRED"):
        upgraded.close_room(room_id=new_rid)
    with closing(sqlite3.connect(board.db_path)) as db:
        assert db.execute("PRAGMA user_version").fetchone()[0] == SCHEMA_VERSION
