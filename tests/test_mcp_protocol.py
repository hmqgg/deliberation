"""End-to-end stdio MCP protocol tests for the minimal 8-tool server."""

from __future__ import annotations

import asyncio
import json
import os
import sys
from pathlib import Path
from typing import Any

import pytest
from mcp.client.session import ClientSession
from mcp.client.stdio import StdioServerParameters, stdio_client

from deliberation_mcp import viewer

_PAIR = [{"id": "a", "model": "model-a"}, {"id": "b", "model": "model-b"}]


def _parse_tool_result(result: Any) -> Any:
    if result.structured_content is not None:
        return result.structured_content
    texts = [c.text for c in result.content if getattr(c, "type", None) == "text"]
    raw = "\n".join(texts).strip()
    return json.loads(raw) if raw else None


@pytest.mark.asyncio
async def test_stdio_protocol_minimal_surface_and_roundtrip(tmp_path: Path) -> None:
    db_path = tmp_path / "mcp_test.db"
    env = {
        **os.environ,
        "DELIBERATION_DB_PATH": str(db_path),
        "DELIBERATION_DISABLE_VIEWER": "1",
    }
    params = StdioServerParameters(
        command=str(Path(sys.executable).with_name("deliberation-mcp")),
        env=env,
    )

    async with stdio_client(params) as (read_stream, write_stream):
        async with ClientSession(read_stream, write_stream) as session:
            init = await session.initialize()
            assert init.server_info.name == "deliberation"

            tools_resp = await session.list_tools()
            names = {t.name for t in tools_resp.tools}
            assert names == {
                "room_open",
                "room_read",
                "room_post",
                "room_reply",
                "room_unlock",
                "room_close",
                "room_list",
                "room_stats",
            }
            # Ensure tool schema surface stays lean (< 8 KB total vs legacy 24 KB)
            schema_bytes = sum(len(json.dumps(t.input_schema)) for t in tools_resp.tools)
            assert schema_bytes < 8000, f"Schema bloated: {schema_bytes} bytes"

            open_tool = next(t for t in tools_resp.tools if t.name == "room_open")
            assert "model ID" in (open_tool.description or "")
            schema = open_tool.input_schema
            assert schema["properties"]["participants"]["items"] == {"$ref": "#/$defs/ParticipantInput"}
            participant = schema["$defs"]["ParticipantInput"]
            assert participant["required"] == ["model"]
            model_help = participant["properties"]["model"]["description"].lower()
            assert "dispatch" in model_help and "shorthand" in model_help and "placeholder" in model_help
            for participants in (
                ["pine", "willow"],
                [{"id": "birch", "model": "claude-opus-5-5"}, "pine", "willow"],
                [{"model": "a"}, {"id": "willow"}],
                [{"model": "a"}, {"model": "  "}],
            ):
                invalid = await session.call_tool(
                    "room_open", {"title": "Review", "topic": "Inputs", "participants": participants}
                )
                assert invalid.is_error and "participants" in invalid.content[0].text
            assert _parse_tool_result(await session.call_tool("room_list", {}))["result"] == []

            # Open room (defaults: blind=True, anonymous=True)
            opened = _parse_tool_result(
                await session.call_tool(
                    "room_open",
                    {
                        "title": "API Cut",
                        "topic": "Pick REST vs RPC.",
                        "participants": [
                            {"model": "gemini-4-carbon"},
                            {"id": "p2", "model": "gpt-6.2-astra"},
                        ],
                    },
                )
            )
            rid = opened["room_id"]
            first, second = opened["participants"]
            p1 = first["participant_id"]
            assert p1 and first["model"] == "gemini-4-carbon"
            assert second["participant_id"] == "p2" and second["model"] == "gpt-6.2-astra"
            assert opened["phase"] == "blind"
            assert "dispatch_briefs" not in opened
            assert "setup_warnings" not in opened

            # Blind round
            await session.call_tool(
                "room_post",
                {
                    "room_id": rid,
                    "participant_id": p1,
                    "items": [{"body": "Prefer JSON-RPC for batching."}],
                },
            )
            # Domain error surfaced cleanly over MCP
            err = await session.call_tool(
                "room_reply",
                {
                    "room_id": rid,
                    "participant_id": "p1",
                    "replies": [{"target_id": "P1", "body": "too early"}],
                },
            )
            assert err.is_error is True
            assert "PHASE_MISMATCH" in err.content[0].text

            # Second participant posts -> unlocks
            post2 = _parse_tool_result(
                await session.call_tool(
                    "room_post",
                    {
                        "room_id": rid,
                        "participant_id": "p2",
                        "items": [{"body": "REST is simpler for curl debugging."}],
                    },
                )
            )
            assert post2["phase"] == "open"

            for seat, target in ((p1, "P2"), ("p2", "P1")):
                board = _parse_tool_result(
                    await session.call_tool("room_read", {"room_id": rid, "participant_id": seat})
                )
                assert len(board["points"]) == 2
                assert all("state_label" not in p for p in board["participants"])
                actor = next(p for p in board["participants"] if p["is_self"])
                assert actor["last_action"] == "reading_board"
                reply = _parse_tool_result(await session.call_tool("room_reply", {
                    "room_id": rid, "participant_id": seat, "done": True,
                    "replies": [{"target_id": target, "stance": "agree", "body": "Good point."}],
                }))
                # Each new reply clears the peer's done, so neither reply ends the room.
                assert reply["done"] is True and reply["progress"]["all_done"] is False
            # p1 must read p2's reply before its pass counts.
            await session.call_tool("room_read", {"room_id": rid, "participant_id": p1})
            final_pass = _parse_tool_result(await session.call_tool(
                "room_reply", {"room_id": rid, "participant_id": p1, "done": True},
            ))
            assert final_pass["created_ids"] == [] and final_pass["progress"]["all_done"] is True
            # Deliver the decision first. Optional annotation can fail and be retried separately.
            closed = _parse_tool_result(await session.call_tool(
                "room_close", {"room_id": rid, "decision": "Use REST.", "summary": "Easy to edit."},
            ))
            assert closed["phase"] == "closed"
            invalid = await session.call_tool(
                "room_close", {"room_id": rid, "point_tags": {"P1": ["corrected_by:R1"]}},
            )
            assert invalid.is_error and "INVALID_INPUT" in invalid.content[0].text
            unchanged = _parse_tool_result(await session.call_tool("room_read", {"room_id": rid}))
            assert unchanged["phase"] == "closed" and unchanged["seq"] == closed["seq"]
            tagged = _parse_tool_result(await session.call_tool(
                "room_close",
                {"room_id": rid, "point_tags": {"P1": ["not_adopted"], "P2": ["adopted"]}},
            ))
            assert tagged["decision"] == closed["decision"] == "Use REST."
            assert tagged["summary"] == closed["summary"] == "Easy to edit."

            listed = _parse_tool_result(await session.call_tool("room_list", {}))
            if isinstance(listed, dict) and "result" in listed:
                listed = listed["result"]
            assert any(item["room_id"] == rid for item in listed)

            stats = _parse_tool_result(await session.call_tool("room_stats", {}))
            assert stats["rooms_scanned"] == 1
            assert stats["total_reviewed_points"] == 2
            assert {m["model"] for m in stats["models"]} == {"gemini-4-carbon", "gpt-6.2-astra"}
            assert stats["comparable_rooms"] == 1
            assert {m["relative_support_pp"] for m in stats["models"]} == {0.0}
            assert {m["relative_contested_pp"] for m in stats["models"]} == {0.0}
            assert {m["adoption_rate"] for m in stats["models"]} == {0.0, 100.0}
            assert all(m["effective_correction_rate"] is None for m in stats["models"])


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("host", "port"), [("127.0.0.1", "bad"), ("127.0.0.1", "65536"), ("::1", "0")]
)
async def test_stdio_rooms_survive_unavailable_viewer(tmp_path: Path, host: str, port: str) -> None:
    params = StdioServerParameters(
        command=str(Path(sys.executable).with_name("deliberation-mcp")),
        env={
            **os.environ,
            "DELIBERATION_DB_PATH": str(tmp_path / "board.db"),
            "DELIBERATION_DISABLE_VIEWER": "",
            "DELIBERATION_PUBLIC_URL": "",
            "DELIBERATION_HOST": host,
            "DELIBERATION_PORT": port,
        },
    )
    async with stdio_client(params) as streams, ClientSession(*streams) as client:
        await client.initialize()
        result = await client.call_tool(
            "room_open", {"title": "t", "topic": "x", "participants": [{"model": "one"}, {"model": "two"}]}
        )
        assert not result.is_error
        opened = _parse_tool_result(result)
        assert opened["board_url"] is None
        listed = _parse_tool_result(await client.call_tool("room_list", {}))["result"]
        assert [(r["room_id"], r["board_url"]) for r in listed] == [(opened["room_id"], None)]


@pytest.mark.asyncio
async def test_streamable_http_mcp_endpoint_mounted_with_viewer(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from mcp.client.streamable_http import streamable_http_client

    db_path = tmp_path / "http_mcp.db"
    discovery = tmp_path / "viewer.json"
    daemon = await asyncio.create_subprocess_exec(
        sys.executable, "-c",
        "import deliberation_mcp; deliberation_mcp.__version__ = 'previous-build'; "
        "from deliberation_mcp.server import main; main()",
        "--http",
        "--host", "0.0.0.0", "--port", "0", "--db", str(db_path),
    )
    sidecar_pid = None
    try:
        async with asyncio.timeout(8):
            while not discovery.exists() or not discovery.stat().st_size:
                assert daemon.returncode is None
                await asyncio.sleep(0.02)
        state = json.loads(discovery.read_text())
        port = state["port"]
        assert port > 0
        assert state == {"pid": daemon.pid, "port": port, "db_path": str(db_path.resolve())}
        async with streamable_http_client(f"http://127.0.0.1:{port}/mcp") as (read_s, write_s):
            async with ClientSession(read_s, write_s) as session:
                init = await session.initialize()
                assert init.server_info.name == "deliberation"
                tools = await session.list_tools()
                assert len(tools.tools) == 8

                opened = _parse_tool_result(
                    await session.call_tool(
                        "room_open",
                        {
                            "title": "HTTP MCP Room",
                            "topic": "Verify unified HTTP daemon.",
                            "participants": [{"model": "one"}, {"model": "two"}],
                            "blind": False,
                        },
                    )
                )
                assert opened["phase"] == "open"
                assert opened["board_url"] == f"http://127.0.0.1:{port}/rooms/{opened['room_id']}"

        monkeypatch.delenv("DELIBERATION_DISABLE_VIEWER", raising=False)
        monkeypatch.setenv("DELIBERATION_HOST", "127.0.0.1")
        monkeypatch.setenv("DELIBERATION_PORT", str(port))
        fallback = await asyncio.to_thread(viewer.ensure_viewer_running, db_path)
        replacement = json.loads(discovery.read_text())
        assert replacement["pid"] != daemon.pid
        sidecar_pid = replacement["pid"]
        assert replacement["port"] != port and fallback == f"http://127.0.0.1:{replacement['port']}"
        manual = viewer._fetch_health(port)
        assert manual and manual["pid"] == daemon.pid and manual["managed"] is False
    finally:
        if sidecar_pid is not None:
            await asyncio.to_thread(viewer._terminate_pid, sidecar_pid)
        if daemon.returncode is None:
            daemon.terminate()
        await daemon.wait()
    assert not discovery.exists()


# ---------------------------------------------------------------------------
# In-process tests: async wrapping, compact JSON text, and room_read(wait_seconds)
# ---------------------------------------------------------------------------


def _inproc(tmp_path: Path) -> tuple[Any, Any]:
    from deliberation_mcp.board import DiscussionBoard
    from deliberation_mcp.server import create_server

    board = DiscussionBoard(tmp_path / "inproc.db")
    return board, create_server(board, base_url="http://127.0.0.1:1")


def test_wrap_errors_keeps_async_tools_as_coroutine_functions() -> None:
    import inspect

    from mcp.server.mcpserver.exceptions import ToolError

    from deliberation_mcp.board import BoardError
    from deliberation_mcp.server import _wrap_errors

    async def ok() -> dict[str, Any]:
        return {"a": 1}

    async def boom() -> dict[str, Any]:
        raise BoardError("ROOM_NOT_FOUND", "nope")

    def sync_ok() -> list[int]:
        return [1, 2]

    assert inspect.iscoroutinefunction(_wrap_errors(ok))
    assert not inspect.iscoroutinefunction(_wrap_errors(sync_ok))
    assert _wrap_errors(sync_ok)().structured_content == {"result": [1, 2]}
    with pytest.raises(ToolError, match="ROOM_NOT_FOUND"):
        asyncio.run(_wrap_errors(boom)())


@pytest.mark.asyncio
async def test_compact_json_text_and_room_list_shapes(tmp_path: Path) -> None:
    from mcp import Client

    board, server = _inproc(tmp_path)
    async with Client(server) as client:
        tools = {tool.name: tool for tool in (await client.list_tools()).tools}
        assert sum(len(json.dumps(t.input_schema)) for t in tools.values()) < 8000
        assert tools["room_read"].input_schema["properties"]["wait_seconds"]["default"] == 0
        tags = tools["room_close"].input_schema["properties"]["point_tags"]["description"]
        presets = (
            "factual_error", "blind_overlap", "no_blind_overlap", "adopted",
            "not_adopted", "corrected_by:R", "no_correction",
        )
        assert all(tag in tags for tag in presets)
        assert "over_engineering" not in tags and "over_defensive" not in tags
        assert "freeform" in tags and "STRICT RULES" not in tags
        unlock = tools["room_unlock"]
        assert set(unlock.input_schema["properties"]) == {"room_id"}
        assert "nobody has submitted, all seats stay active" in unlock.description
        assert "who have not submitted are excluded" in unlock.description

        for expected in (0, 1, 2):
            listed = await client.call_tool("room_list", {})
            assert listed.is_error is False
            assert len(listed.content) == 1
            text = listed.content[0].text
            assert "\n" not in text and ", " not in text
            assert listed.structured_content == {"result": json.loads(text)}
            assert len(json.loads(text)) == expected
            await client.call_tool(
                "room_open", {"title": "t", "topic": "Ünïcode topic", "participants": [{"model": "one"}, {"model": "two"}]}
            )

        rid = json.loads(listed.content[0].text)[0]["room_id"]
        read = await client.call_tool("room_read", {"room_id": rid})
        text = read.content[0].text
        assert "\n" not in text and '": ' not in text and "Ünïcode" in text
        assert read.structured_content == json.loads(text)
        assert read.structured_content["phase"] == "blind"

        missing = await client.call_tool("room_read", {"room_id": "nope", "wait_seconds": 2})
        assert missing.is_error is True and "ROOM_NOT_FOUND" in missing.content[0].text
        marker = board.get_room_marker(rid)
        async with asyncio.timeout(2):
            unknown = await client.call_tool(
                "room_read", {"room_id": rid, "participant_id": "unknown", "wait_seconds": 45},
            )
        assert unknown.is_error and "UNKNOWN_PARTICIPANT" in unknown.content[0].text
        assert board.get_room_marker(rid) == marker


@pytest.mark.asyncio
async def test_reviewed_room_checks_public_snapshot_and_preserves_evidence(tmp_path: Path) -> None:
    from mcp import Client

    _, server = _inproc(tmp_path)
    async with Client(server) as client:
        opened = _parse_tool_result(await client.call_tool(
            "room_open", {"title": "Review", "topic": "Cache", "participants": _PAIR, "require_review": True},
        ))
        assert opened["require_review"]
        room = {"room_id": opened["room_id"]}

        async def call(name: str, **kwargs: Any) -> dict[str, Any]:
            result = await client.call_tool(name, room | kwargs)
            assert not result.is_error, result.content
            return _parse_tool_result(result)

        await call("room_post", participant_id="a", items=[{"body": "Cache offline."}])
        blind = await call("room_read")
        assert "coverage" not in blind and "review" not in blind
        await call("room_post", participant_id="b", items=[])
        start = await call("room_read", participant_id="b")
        assert start["coverage"]["missing"] == ["P1"]
        await call("room_reply", participant_id="b", replies=[
            {"target_id": "P1", "stance": "challenge", "body": "Test showed stale results."}
        ])
        delta = await call("room_read", since_seq=start["seq"])
        assert "new_entries" in delta and "coverage" not in delta
        failure = await client.call_tool("room_close", room)
        assert failure.is_error and "REVIEW_REQUIRED" in failure.content[0].text
        attempted = {"seq": delta["seq"], "evidence": {"P1": "R1"}}
        failure = await client.call_tool("room_close", room | {"review": attempted})
        assert failure.is_error and "REVIEW_INCOMPLETE" in failure.content[0].text
        assert "R1" in failure.content[0].text
        await call("room_reply", participant_id="a", replies=[
            {"target_id": "P1", "stance": "refine", "body": "Evict after 1 min.", "refs": ["R1"]}
        ])
        failure = await client.call_tool("room_close", room | {"review": attempted})
        assert failure.is_error and "STALE_REVIEW" in failure.content[0].text
        final = await call("room_read", since_seq=0)
        assert "model-a" not in json.dumps(final) and final["phase"] == "open"
        assert final["coverage"] == {"missing": [], "candidates": {"P1": ["R1"]}, "objections": {"R1": "P1"}}
        review = {"seq": final["seq"], "evidence": {"P1": "R1", "R1": "R2"}, "unresolved": {}}
        closed = await call("room_close", decision="Use expiry", review=review)
        assert closed["review"] == review and closed["phase"] == "closed"
        assert "model-a" in json.dumps(closed)
        await call("room_close", point_tags={"P1": ["adopted"]})
        assert (await call("room_read"))["review"] == review


async def _call(server: Any, args: dict[str, Any]) -> dict[str, Any]:
    result = await server.call_tool("room_read", args)
    assert isinstance(result.structured_content, dict)
    return result.structured_content


@pytest.mark.asyncio
async def test_room_read_wait_blind_unlock_returns_full_board(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    import deliberation_mcp.server as srv

    monkeypatch.setattr(srv, "WAIT_POLL_SECONDS", 0.05)
    board, server = _inproc(tmp_path)
    rid = board.open_room(title="t", topic="x", participants=_PAIR)["room_id"]
    board.post(room_id=rid, participant_id="a", items=[{"body": "A"}])

    task = asyncio.create_task(
        _call(server, {"room_id": rid, "participant_id": "a", "since_seq": 1, "wait_seconds": 5})
    )
    await asyncio.sleep(0.2)
    assert not task.done()
    board.post(room_id=rid, participant_id="b", items=[{"body": "B"}])
    out = await asyncio.wait_for(task, 3)
    assert out["phase"] == "open"
    assert out["since_seq"] == 0
    assert [p["id"] for p in out["points"]] == ["P1", "P2"]


@pytest.mark.asyncio
async def test_last_blind_post_receipt_precedes_unlock_cursor(tmp_path: Path) -> None:
    board, server = _inproc(tmp_path)
    rid = board.open_room(title="t", topic="x", participants=_PAIR)["room_id"]
    board.post(room_id=rid, participant_id="a", items=[{"body": "A"}])
    receipt = board.post(room_id=rid, participant_id="b", items=[{"body": "B1"}, {"body": "B2"}])
    args = {"room_id": rid, "participant_id": "b"}
    first = await _call(server, {**args, "since_seq": 0})
    assert first["points"][-1]["seq"] == receipt["seq"] == first["seq"] - 1
    assert [p["id"] for p in first["points"]] == ["P1", "P2", "P3"]
    # Even a passed seat must get the full snapshot again from a pre-unlock cursor.
    board.reply(room_id=rid, participant_id="b", done=True)
    for wait in (0, 45):
        async with asyncio.timeout(2):
            read = await _call(server, {**args, "since_seq": receipt["seq"], "wait_seconds": wait})
        assert read["cursor_reset"] and read["points"] == first["points"]
    delta = await _call(server, {**args, "since_seq": first["seq"]})
    assert delta["cursor_reset"] is False and delta["new_entries"] == []


@pytest.mark.asyncio
async def test_room_read_wait_open_wakes_on_new_reply_and_closed_returns_now(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    import time

    import deliberation_mcp.server as srv

    monkeypatch.setattr(srv, "WAIT_POLL_SECONDS", 0.05)
    board, server = _inproc(tmp_path)
    rid = board.open_room(title="t", topic="x", participants=_PAIR, blind=False)["room_id"]
    board.post(room_id=rid, participant_id="a", items=[{"body": "A"}])
    cursor = board.read_room(room_id=rid)["seq"]

    task = asyncio.create_task(
        _call(server, {"room_id": rid, "since_seq": cursor, "wait_seconds": 5})
    )
    await asyncio.sleep(0.2)
    assert not task.done()
    board.reply(
        room_id=rid,
        participant_id="b",
        replies=[{"target_id": "P1", "stance": "challenge", "body": "No."}],
    )
    out = await asyncio.wait_for(task, 3)
    assert [e["body"] for e in out["new_entries"]] == ["No."]
    assert out["changed_points"][0]["status"] == "contested"

    board.close_room(room_id=rid, decision="done")
    started = time.monotonic()
    closed = await _call(server, {"room_id": rid, "since_seq": 10_000, "wait_seconds": 45})
    assert closed["phase"] == "closed"
    assert time.monotonic() - started < 1.0


@pytest.mark.asyncio
async def test_wait_uses_the_same_read_position_as_the_delta(tmp_path: Path) -> None:
    board, server = _inproc(tmp_path)
    rid = board.open_room(title="t", topic="x", participants=_PAIR, blind=False)["room_id"]
    args = {"room_id": rid, "participant_id": "a", "wait_seconds": 45}
    first = board.post(room_id=rid, participant_id="b", items=[{"body": "Peer"}])
    async with asyncio.timeout(2):
        # The first seat read must include the board even with a supplied write position.
        initial = await _call(server, {**args, "since_seq": first["seq"]})
        assert initial["cursor_reset"] and initial["points"][0]["id"] == "P1"
        board.post(room_id=rid, participant_id="b", items=[{"body": "New evidence"}])
        own = board.post(room_id=rid, participant_id="a", items=[{"body": "Concurrent"}])
        result = await _call(server, {**args, "since_seq": own["seq"]})
        assert [e["id"] for e in result["new_entries"]] == ["P2", "P3"]
        # Retrying from the last consumed read still delivers peer content after passing.
        board.reply(room_id=rid, participant_id="a", done=True)
        replay = await _call(server, {**args, "since_seq": initial["seq"]})
        assert replay["new_entries"] == result["new_entries"]


@pytest.mark.asyncio
async def test_bare_pass_wakes_waiter_with_all_done(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    import time

    import deliberation_mcp.server as srv

    monkeypatch.setattr(srv, "WAIT_POLL_SECONDS", 0.05)
    board, server = _inproc(tmp_path)
    rid = board.open_room(title="t", topic="x", participants=_PAIR, blind=False)["room_id"]
    board.post(room_id=rid, participant_id="a", items=[{"body": "A"}], done=True)
    b_args = {"room_id": rid, "participant_id": "b"}
    b_cursor = (await _call(server, {**b_args, "since_seq": 0}))["seq"]
    challenge = board.reply(
        room_id=rid, participant_id="b", done=True,
        replies=[{"target_id": "P1", "stance": "challenge", "body": "No."}],
    )
    assert challenge["progress"]["done"] == 1  # b's challenge cleared a
    await _call(server, {"room_id": rid, "participant_id": "a", "since_seq": 0})

    task = asyncio.create_task(_call(server, {**b_args, "since_seq": b_cursor, "wait_seconds": 5}))
    await asyncio.sleep(0.2)
    assert not task.done()  # The challenge alone is the waiter's own echo.
    started = time.monotonic()
    assert board.reply(room_id=rid, participant_id="a", done=True)["progress"]["all_done"] is True
    out = await asyncio.wait_for(task, 3)
    assert time.monotonic() - started < 1.0
    assert out["progress"]["done"] == 2
    assert [e["id"] for e in out["new_entries"]] == ["R1"]  # Full delta at wake-up.
    assert board.read_room(room_id=rid)["points"][0]["status"] == "contested"

    # A client waiting for closure after consuming the final pass must not spin.
    monkeypatch.setattr(srv, "MAX_WAIT_SECONDS", 0.05)
    marker = board.get_room_marker(rid)
    again = await _call(server, {**b_args, "since_seq": out["seq"], "wait_seconds": 1})
    assert again.get("timed_out") is True
    assert board.get_room_marker(rid) == marker


@pytest.mark.asyncio
@pytest.mark.parametrize("staggered", [True, False], ids=["staggered", "together"])
async def test_five_seats_wait_through_intermediate_passes(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, staggered: bool,
) -> None:
    import deliberation_mcp.server as srv

    monkeypatch.setattr(srv, "WAIT_POLL_SECONDS", 0.01)
    board, server = _inproc(tmp_path)
    seats = [{"id": seat, "model": seat} for seat in "abcde"]
    rid = board.open_room(title="t", topic="x", participants=seats, blind=False)["room_id"]
    board.post(room_id=rid, participant_id="a", items=[{"body": "A"}])
    cursors = {seat: board.read_room(room_id=rid, participant_id=seat)["seq"] for seat in "abcde"}
    waiters = []
    async with asyncio.TaskGroup() as group:
        for seat in "abcd":
            board.reply(room_id=rid, participant_id=seat, done=True)
            waiters.append(group.create_task(_call(server, {
                "room_id": rid, "participant_id": seat, "since_seq": cursors[seat], "wait_seconds": 5,
            })))
            if staggered:
                await asyncio.sleep(0.05)
                assert not any(task.done() for task in waiters)
        assert board.reply(room_id=rid, participant_id="e", done=True)["progress"]["all_done"]
    for task in waiters:
        assert task.result()["progress"]["done"] == 5
        assert task.result()["new_entries"] == []


@pytest.mark.asyncio
@pytest.mark.parametrize("wake", ["challenge", "close"])
async def test_passed_wait_ignores_summary_but_wakes_on_content_or_close(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, wake: str,
) -> None:
    import deliberation_mcp.server as srv

    monkeypatch.setattr(srv, "WAIT_POLL_SECONDS", 0.01)
    board, server = _inproc(tmp_path)
    rid = board.open_room(title="t", topic="x", participants=_PAIR, blind=False)["room_id"]
    board.post(room_id=rid, participant_id="a", items=[{"body": "A"}])
    args = {"room_id": rid, "participant_id": "a"}
    cursor = (await _call(server, args))["seq"]
    board.reply(room_id=rid, participant_id="a", done=True)
    waiting = asyncio.create_task(_call(server, {**args, "since_seq": cursor, "wait_seconds": 5}))
    board.reply(room_id=rid, participant_id="b", summary="Reading")
    marker = board.get_room_marker(rid)
    await asyncio.sleep(0.1)
    assert not waiting.done() and board.get_room_marker(rid) == marker
    if wake == "challenge":
        board.reply(room_id=rid, participant_id="b", replies=[
            {"target_id": "P1", "stance": "challenge", "body": "Counterexample"},
        ])
        out = await asyncio.wait_for(waiting, 2)
        assert out["progress"]["done"] == 0
        assert out["new_entries"][0]["id"] == out["needs_your_reply"][0]["entry_id"] == "R1"
    else:
        board.close_room(room_id=rid, decision="Settled")
        out = await asyncio.wait_for(waiting, 2)
        assert out["cursor_reset"] and out["decision"] == "Settled"


@pytest.mark.asyncio
async def test_active_passes_wake_only_the_expected_readers(tmp_path: Path) -> None:
    board, server = _inproc(tmp_path)
    seats = [*_PAIR, {"id": "absent", "model": "model-c"}]
    rid = board.open_room(title="t", topic="x", participants=seats)["room_id"]
    for seat in "ab":
        board.post(room_id=rid, participant_id=seat, items=[{"body": seat}])
    board.unlock_room(room_id=rid)
    for seat in "ab":
        opened = board.read_room(room_id=rid, participant_id=seat)
    args = {"room_id": rid, "since_seq": opened["seq"], "wait_seconds": 45}
    board.reply(room_id=rid, participant_id="a", done=True)
    # An observer, an excluded seat and a seat that hasn't passed still see every change.
    async with asyncio.timeout(2):
        for reader in (None, "absent", "b"):
            result = await _call(server, {**args, "participant_id": reader})
            assert result["progress"]["done"] == 1 and result["new_entries"] == []
        board.reply(room_id=rid, participant_id="b", done=True)
        final = await _call(server, {**args, "participant_id": "a"})
        assert final["progress"]["done"] == final["progress"]["participants_total"] == 2


@pytest.mark.asyncio
async def test_done_wait_timeout_leaves_cursor_and_presence_untouched(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
) -> None:
    import deliberation_mcp.server as srv

    monkeypatch.setattr(srv, "MAX_WAIT_SECONDS", 0.05)
    board, server = _inproc(tmp_path)
    rid = board.open_room(title="t", topic="x", participants=_PAIR, blind=False)["room_id"]
    board.post(room_id=rid, participant_id="b", items=[{"body": "B"}])
    args = {"room_id": rid, "participant_id": "a"}
    cursor = (await _call(server, args))["seq"]
    receipt = board.post(room_id=rid, participant_id="a", items=[{"body": "A"}], done=True)
    marker = board.get_room_marker(rid)
    out = await _call(server, {**args, "since_seq": cursor, "wait_seconds": 1})
    assert out["timed_out"] and out["since_seq"] == cursor and out["seq"] == receipt["seq"]
    assert board.get_room_marker(rid) == marker
    # Immediate reads still include the echo. The timed-out poll did not acknowledge it.
    delta = await _call(server, {**args, "since_seq": receipt["seq"]})
    assert [e["id"] for e in delta["new_entries"]] == ["P2"]


async def _seat_loop(server: Any, board: Any, rid: str, me: str, script: list[list[dict[str, str]]]) -> int:
    """Follow the orchestrator loop: exit when all done, answer or pass while not done, else wait."""
    args = {"room_id": rid, "participant_id": me}
    view = await _call(server, {**args, "since_seq": 0, "wait_seconds": 5})
    cursor, timeouts = view["seq"], 0
    while view["phase"] != "closed" and view["progress"]["done"] < view["progress"]["participants_total"]:
        wait = 5
        if not next(p for p in view["participants"] if p["is_self"])["done"]:
            receipt = board.reply(room_id=rid, participant_id=me, replies=script.pop(0) if script else [], done=True)
            if receipt["progress"]["all_done"]:
                break
            wait = 5 if receipt["done"] else 0  # done=false: a peer wrote after our read
        out = await _call(server, {**args, "since_seq": cursor, "wait_seconds": wait})
        if out.get("timed_out"):
            timeouts += 1
            assert timeouts < 3, f"{me} stalled"
            continue
        view, cursor = out, out["seq"]
    return cursor


@pytest.mark.asyncio
async def test_blind_room_rounds_converge_on_final_passes(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    import deliberation_mcp.server as srv

    monkeypatch.setattr(srv, "WAIT_POLL_SECONDS", 0.02)
    board, server = _inproc(tmp_path)
    rid = board.open_room(title="t", topic="x", participants=_PAIR)["room_id"]
    board.post(room_id=rid, participant_id="a", items=[{"body": "A claim"}])
    board.post(room_id=rid, participant_id="b", items=[{"body": "B claim"}])

    def say(target: str, stance: str) -> list[dict[str, str]]:
        return [{"target_id": target, "stance": stance, "body": f"{stance} {target}"}]

    # A seat speaks only when a peer entry cleared its done, so how many lines get used depends
    # on interleaving (4 or 5); each seat answers at least twice.
    scripts = {
        "a": [say("P2", "challenge"), say("P1", "refine")],
        "b": [say("P1", "challenge"), say("P2", "refine"), say("P1", "comment")],
    }
    async with asyncio.timeout(10):
        cursors = dict(zip(scripts, await asyncio.gather(
            *(_seat_loop(server, board, rid, seat, script) for seat, script in scripts.items())
        ), strict=True))

    final = board.read_room(room_id=rid)
    assert final["progress"]["done"] == final["progress"]["participants_total"] == 2
    spoken = 5 - sum(len(script) for script in scripts.values())
    assert spoken >= 4 and sum(len(p["replies"]) for p in final["points"]) == spoken
    assert [p["status"] for p in final["points"]] == ["contested", "contested"]
    entries = [e for p in board.get_viewer_snapshot(room_id=rid)["points"] for e in (p, *p["replies"])]
    for seat, cursor in cursors.items():
        newest_peer = max(e["seq"] for e in entries if e["author"]["participant_id"] != seat)
        assert cursor >= newest_peer, f"{seat} exited before reading the last peer entry"


@pytest.mark.asyncio
@pytest.mark.parametrize("with_post", [False, True], ids=["empty", "after-post"])
async def test_room_read_wait_timeout_is_side_effect_free_and_clamped(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, with_post: bool
) -> None:
    import time

    import deliberation_mcp.server as srv

    assert srv.MAX_WAIT_SECONDS == 45
    monkeypatch.setattr(srv, "WAIT_POLL_SECONDS", 0.05)
    monkeypatch.setattr(srv, "MAX_WAIT_SECONDS", 1)
    board, server = _inproc(tmp_path)
    rid = board.open_room(title="t", topic="x", participants=_PAIR, blind=False)["room_id"]
    cursor = 0
    if with_post:
        board.post(room_id=rid, participant_id="b", items=[{"body": "B"}])
        cursor = board.read_room(room_id=rid, participant_id="a")["seq"]
        assert cursor > 0
    marker_before = board.get_room_marker(rid)

    started = time.monotonic()
    out = await _call(
        server, {"room_id": rid, "participant_id": "a", "since_seq": cursor, "wait_seconds": 1000}
    )
    elapsed = time.monotonic() - started
    assert out == {
        "room_id": rid,
        "phase": "open",
        "seq": cursor,
        "since_seq": cursor,
        "changed": False,
        "waited": True,
        "timed_out": True,
    }
    assert 0.9 <= elapsed < 3.0  # clamped to MAX_WAIT_SECONDS, not 1000s
    assert board.get_room_marker(rid) == marker_before  # presence_seq untouched


@pytest.mark.asyncio
async def test_room_read_wait_is_cancellable(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    import deliberation_mcp.server as srv

    monkeypatch.setattr(srv, "WAIT_POLL_SECONDS", 0.05)
    board, server = _inproc(tmp_path)
    rid = board.open_room(title="t", topic="x", participants=_PAIR)["room_id"]
    task = asyncio.create_task(_call(server, {"room_id": rid, "wait_seconds": 30}))
    await asyncio.sleep(0.2)
    task.cancel()
    with pytest.raises(asyncio.CancelledError):
        await task
    assert task.cancelled()
