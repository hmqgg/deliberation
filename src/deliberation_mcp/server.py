"""Minimal MCP server for multi-LLM discussion rooms (supports stdio and unified HTTP daemon)."""

from __future__ import annotations

import argparse
import asyncio
import functools
import inspect
import json
import os
import time
from collections.abc import Callable
from typing import Annotated, Any

from mcp.server.mcpserver import MCPServer
from mcp.server.mcpserver.exceptions import ToolError
from mcp.types import CallToolResult, TextContent, ToolAnnotations
from pydantic import Field

from deliberation_mcp import __version__
from deliberation_mcp.board import (
    BoardError,
    DiscussionBoard,
    ParticipantInput,
    PostItem,
    ReplyItem,
)
from deliberation_mcp.review import Review
from deliberation_mcp.viewer import (
    ensure_viewer_running,
    viewer_host_from_env,
    viewer_port_from_env,
)

SERVER_INSTRUCTIONS = """
Lightweight shared blackboard for multi-LLM discussion, mutual challenge, and consensus alignment.
- `room_open`: create a room (defaults: `blind=True`, `anonymous=True`, `require_review=False`). Enable `require_review` to check peer evidence at close.
- `room_read`: read topic/guidelines/board, or pass `since_seq` to fetch new entries & replies inline (optional `wait_seconds` ≤45 waits for news).
- `room_post`: post 0..N concise Markdown points (commits Round 1 in blind mode; auto-unlocks when all submit).
- `room_reply`: post threaded replies (`comment`/`agree`/`challenge`/`refine`/`question`/`withdraw`/`merge_into`) and/or mark `done=True` (read everything, nothing more for now; another seat's new entry clears it, and it counts only after you read the newest peer entry).
- `room_close` / `room_unlock` / `room_list` / `room_stats`: close with digest, unlock stalled blind rooms, list rooms, or query cross-room model stats.
""".strip()

READ_ONLY = ToolAnnotations(read_only_hint=True, destructive_hint=False, open_world_hint=False)
WRITE_OP = ToolAnnotations(read_only_hint=False, destructive_hint=False, open_world_hint=False)


# Long reads poll without holding a transaction across waits.
MAX_WAIT_SECONDS = 45
WAIT_POLL_SECONDS = 0.5


def _compact_result(result: Any) -> CallToolResult:
    """Emit compact JSON text while keeping `structuredContent` (non-dicts wrapped as `{"result": ...}`)."""
    text = json.dumps(result, ensure_ascii=False, separators=(",", ":"), default=str)
    structured = result if isinstance(result, dict) else {"result": result}
    return CallToolResult(content=[TextContent(type="text", text=text)], structured_content=structured)


def _wrap_errors(fn: Callable[..., Any]) -> Callable[..., Any]:
    """Map `BoardError` to `ToolError` and compact the result; async tools stay coroutine functions."""
    if inspect.iscoroutinefunction(fn):

        @functools.wraps(fn)
        async def _ainner(*args: Any, **kwargs: Any) -> CallToolResult:
            try:
                return _compact_result(await fn(*args, **kwargs))
            except BoardError as err:
                raise ToolError(f"{err.code}: {err.message}") from err

        return _ainner

    @functools.wraps(fn)
    def _inner(*args: Any, **kwargs: Any) -> CallToolResult:
        try:
            return _compact_result(fn(*args, **kwargs))
        except BoardError as err:
            raise ToolError(f"{err.code}: {err.message}") from err

    return _inner


def create_server(
    board: DiscussionBoard | None = None,
    *,
    base_url: str | None = None,
) -> MCPServer:
    """Construct the deliberation MCP server bound to a shared SQLite WAL board."""
    store = board or DiscussionBoard()
    public_override = os.environ.get("DELIBERATION_PUBLIC_URL", "").strip().rstrip("/")
    fixed_base = public_override or (base_url.rstrip("/") if base_url else None)

    def _board_base_url() -> str | None:
        if fixed_base is not None:
            return fixed_base
        return ensure_viewer_running(store.db_path)

    mcp = MCPServer(
        name="deliberation",
        title="Deliberation Blackboard MCP",
        description="Lightweight shared discussion blackboard for heterogeneous LLMs.",
        instructions=SERVER_INSTRUCTIONS,
        version=__version__,
    )

    def _tool(*, annotations: ToolAnnotations) -> Callable[[Callable[..., Any]], Callable[..., Any]]:
        def _dec(fn: Callable[..., Any]) -> Callable[..., Any]:
            wrapped = _wrap_errors(fn)
            mcp.tool(annotations=annotations)(wrapped)
            return wrapped

        return _dec

    @_tool(annotations=WRITE_OP)
    def room_open(
        title: str,
        topic: str,
        participants: list[ParticipantInput],
        blind: bool = True,
        anonymous: bool = True,
        guidelines: str = "",
        require_review: bool = False,
    ) -> dict[str, Any]:
        """Open a room only after confirming every model ID. The leaderboard groups by the IDs you register.

        Returns `room_id`, `board_url` and `participants` in input order. Use each returned `participant_id` for that seat.
        With require_review, closing requires peer evidence for each active point and a response
        or recorded reason for each standing objection. Seat completion is independent.
        """
        created = store.open_room(
            title=title,
            topic=topic,
            participants=participants,
            blind=blind,
            anonymous=anonymous,
            guidelines=guidelines,
            require_review=require_review,
        )
        url = _board_base_url()
        created["board_url"] = f"{url}/rooms/{created['room_id']}" if url else None
        return created

    @_tool(annotations=READ_ONLY)
    async def room_read(
        room_id: str,
        participant_id: str | None = None,
        since_seq: int = 0,
        wait_seconds: int = 0,
    ) -> dict[str, Any]:
        """Start at since_seq=0. Reuse the last consumed read seq on timeout or retry.

        With wait_seconds (≤45) and a positive cursor, done seats wait for peer entries,
        the final pass, a snapshot reset or closure. Immediate reads return all changes.
        Full public snapshots include coverage (missing point IDs, candidate replies and objections).
        """

        async def _read(since: int) -> dict[str, Any]:
            return await asyncio.to_thread(
                store.read_room, room_id=room_id, participant_id=participant_id, since_seq=since
            )

        wait = min(max(wait_seconds, 0), MAX_WAIT_SECONDS)
        if wait <= 0:
            return await _read(since_seq)
        deadline = time.monotonic() + wait
        waiting_for_unlock = False
        while True:
            cur_seq, cur_phase, ready = await asyncio.to_thread(
                store.poll_read, room_id, participant_id, since_seq
            )
            if waiting_for_unlock and cur_phase != "blind":
                return await _read(0)
            if ready:
                return await _read(since_seq)
            waiting_for_unlock = cur_phase == "blind"
            remaining = deadline - time.monotonic()
            if remaining <= 0:
                return {
                    "room_id": room_id,
                    "phase": cur_phase,
                    "seq": cur_seq,
                    "since_seq": since_seq,
                    "changed": False,
                    "waited": True,
                    "timed_out": True,
                }
            await asyncio.sleep(min(WAIT_POLL_SECONDS, remaining))

    @_tool(annotations=WRITE_OP)
    def room_post(
        room_id: str,
        participant_id: str,
        items: list[PostItem] | None = None,
        summary: str = "",
        done: bool = False,
        client_msg_id: str | None = None,
    ) -> dict[str, Any]:
        """Post 0..N points (commits blind round and auto-unlocks when all submit; adds points when open)."""
        return store.post(
            room_id=room_id,
            participant_id=participant_id,
            items=items,
            summary=summary,
            done=done,
            client_msg_id=client_msg_id,
        )

    @_tool(annotations=WRITE_OP)
    def room_reply(
        room_id: str,
        participant_id: str,
        replies: list[ReplyItem] | None = None,
        done: bool = False,
        summary: str = "",
        client_msg_id: str | None = None,
    ) -> dict[str, Any]:
        """Post threaded replies/stances and/or mark `done=True` (you read everything; nothing more for now).

        Another seat's new point or reply clears `done`. `done=True` counts only after you read the newest
        peer entry; the receipt reports the stored value.
        Exact P or R IDs in refs link evidence across threads.
        """
        return store.reply(
            room_id=room_id,
            participant_id=participant_id,
            replies=replies,
            done=done,
            summary=summary,
            client_msg_id=client_msg_id,
        )

    @_tool(annotations=WRITE_OP)
    def room_unlock(room_id: str) -> dict[str, Any]:
        """Open a blind room early. If nobody has submitted, all seats stay active.
        Otherwise, participants who have not submitted are excluded from further posting and replies.
        """
        return store.unlock_room(room_id=room_id)

    @_tool(annotations=WRITE_OP)
    def room_close(
        room_id: str,
        decision: str = "",
        summary: str = "",
        point_tags: Annotated[
            dict[str, list[str]] | None,
            Field(
                description=(
                    "Replace tags for each listed point. Use freeform tags, factual_error, "
                    "blind_overlap or no_blind_overlap for checked blind points, "
                    "adopted (kept in the final decision, even if revised) or not_adopted. "
                    "Credit peer replies that led to a correction on that point with corrected_by:R3 "
                    "(repeat for multiple replies), or no_correction. Omit unknown outcomes."
                )
            ),
        ] = None,
        review: Review | None = None,
    ) -> dict[str, Any]:
        """Close, reveal identities and return a digest. For require_review rooms, supply review from the latest
        full public read. A stale or incomplete review leaves the room open. Tags can be added later.
        """
        return store.close_room(
            room_id=room_id,
            decision=decision,
            summary=summary,
            point_tags=point_tags,
            review=review,
        )

    @_tool(annotations=READ_ONLY)
    def room_list(limit: int = 20) -> list[dict[str, Any]]:
        """List recent rooms with live phase, counts, and `board_url`."""
        rooms = store.list_rooms(limit=limit)
        url = _board_base_url()
        for item in rooms:
            item["board_url"] = f"{url}/rooms/{item['room_id']}" if url else None
        return rooms

    @_tool(annotations=READ_ONLY)
    def room_stats(limit_rooms: int = 200, min_sample_threshold: int = 5) -> dict[str, Any]:
        """Rank by same-room support difference. Include relative disputes, adoption, corrections and effort breakdowns."""
        return store.get_model_stats(
            limit_rooms=limit_rooms,
            min_sample_threshold=min_sample_threshold,
        )

    return mcp


def main() -> None:
    """Run the deliberation MCP server (stdio by default, or unified HTTP daemon with --http)."""
    parser = argparse.ArgumentParser(description="Deliberation Blackboard MCP server.")
    parser.add_argument("--http", action="store_true", help="Serve Streamable HTTP MCP + Web UI.")
    parser.add_argument("--host", default=viewer_host_from_env())
    parser.add_argument("--port", type=int)
    parser.add_argument("--db", default="", help="Path to SQLite rooms.db")
    parser.add_argument("--idle-seconds", type=int, default=0, help="Idle auto-exit (0 = forever).")
    args = parser.parse_args()

    if args.http:
        from deliberation_mcp.viewer import run_http_server

        run_http_server(
            db_path=args.db or None,
            host=args.host,
            port=args.port if args.port is not None else viewer_port_from_env(),
            idle_seconds=args.idle_seconds,
        )
        return

    create_server(DiscussionBoard(args.db or None)).run(transport="stdio")


if __name__ == "__main__":
    main()
