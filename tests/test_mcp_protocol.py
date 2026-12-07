"""End-to-end stdio MCP protocol tests for the minimal 7-tool server."""

from __future__ import annotations

import json
import os
import sys
from pathlib import Path
from typing import Any

import pytest
from mcp.client.session import ClientSession
from mcp.client.stdio import StdioServerParameters, stdio_client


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
        command=sys.executable,
        args=["-m", "deliberation_mcp.server"],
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

            # Open room (defaults: blind=True, anonymous=True)
            opened = _parse_tool_result(
                await session.call_tool(
                    "room_open",
                    {
                        "title": "API Cut",
                        "topic": "Pick REST vs RPC.",
                        "participants": [
                            {"id": "p1", "model": "gemini-4-carbon"},
                            {"id": "p2", "model": "gpt-6.2-astra"},
                        ],
                    },
                )
            )
            rid = opened["room_id"]
            assert opened["phase"] == "blind"
            assert "dispatch_briefs" not in opened
            assert "setup_warnings" not in opened

            # Blind round
            await session.call_tool(
                "room_post",
                {
                    "room_id": rid,
                    "participant_id": "p1",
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

            # Read + reply + close
            board = _parse_tool_result(
                await session.call_tool("room_read", {"room_id": rid, "participant_id": "p1"})
            )
            assert len(board["points"]) == 2

            await session.call_tool(
                "room_reply",
                {
                    "room_id": rid,
                    "participant_id": "p1",
                    "replies": [{"target_id": "P2", "stance": "agree", "body": "Good point."}],
                    "done": True,
                },
            )
            closed = _parse_tool_result(
                await session.call_tool(
                    "room_close",
                    {"room_id": rid, "decision": "Use REST."},
                )
            )
            assert closed["phase"] == "closed"
            assert closed["decision"] == "Use REST."

            listed = _parse_tool_result(await session.call_tool("room_list", {}))
            if isinstance(listed, dict) and "result" in listed:
                listed = listed["result"]
            assert any(item["room_id"] == rid for item in listed)

            stats = _parse_tool_result(await session.call_tool("room_stats", {}))
            assert stats["rooms_scanned"] == 1
            assert stats["total_reviewed_points"] == 1


@pytest.mark.asyncio
async def test_streamable_http_mcp_endpoint_mounted_with_viewer(tmp_path: Path) -> None:
    import asyncio
    import socket

    import uvicorn
    from mcp.client.streamable_http import streamable_http_client

    from deliberation_mcp.board import DiscussionBoard
    from deliberation_mcp.viewer import create_viewer_app

    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as s:
        s.bind(("0.0.0.0", 0))
        port = int(s.getsockname()[1])

    board = DiscussionBoard(tmp_path / "http_mcp.db")
    app = create_viewer_app(board, host="0.0.0.0", port=port, idle_seconds=0)
    server = uvicorn.Server(
        uvicorn.Config(app, host="0.0.0.0", port=port, log_level="error", access_log=False)
    )
    task = asyncio.create_task(server.serve())
    while not server.started:
        await asyncio.sleep(0.02)
    try:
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
                            "participants": ["p1", "p2"],
                            "blind": False,
                        },
                    )
                )
                assert opened["phase"] == "open"
                assert opened["board_url"] == f"http://127.0.0.1:{port}/rooms/{opened['room_id']}"
    finally:
        server.should_exit = True
        await task
