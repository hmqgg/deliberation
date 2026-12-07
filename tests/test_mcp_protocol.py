"""End-to-end stdio MCP protocol test spinning up the real deliberation-mcp server."""

from __future__ import annotations

import json
import os
import sys
from pathlib import Path

from mcp.client.session import ClientSession
from mcp.client.stdio import StdioServerParameters, stdio_client


def _extract_json(result: object) -> dict:
    structured = getattr(result, "structuredContent", None)
    if isinstance(structured, dict):
        return structured
    content = getattr(result, "content", [])
    text = "".join(getattr(item, "text", "") for item in content)
    return json.loads(text)


async def test_stdio_mcp_end_to_end_design_signoff(tmp_path: Path) -> None:
    db_path = tmp_path / "e2e.db"
    env = {
        **os.environ,
        "DELIBERATION_DB_PATH": str(db_path),
        "DELIBERATION_DISABLE_VIEWER": "1",
    }
    params = StdioServerParameters(
        command=sys.executable,
        args=["-m", "deliberation_mcp"],
        env=env,
    )

    async with stdio_client(params) as (read, write):
        async with ClientSession(read, write) as session:
            init = await session.initialize()
            assert init.instructions is not None
            assert "commit-reveal" in init.instructions.lower()

            listed = await session.list_tools()
            tool_names = {t.name for t in listed.tools}
            assert {
                "room_create",
                "room_list",
                "room_stats",
                "room_brief",
                "room_commit_blind",
                "room_unlock",
                "room_board",
                "room_claim_detail",
                "room_act",
                "room_act_batch",
                "room_add_claim",
                "room_complete_cross_exam",
                "room_finalize",
                "room_translation_pull",
                "room_translation_push",
            } <= tool_names

            created = _extract_json(
                await session.call_tool(
                    "room_create",
                    {
                        "title": "Cache Invalidation Design Sign-off",
                        "topic": "Decide between write-through invalidation vs versioned keys.",
                        "mode": "design_signoff",
                        "participants": [
                            {
                                "id": "reviewer-1",
                                "role": "failure-mode red team",
                                "stance": "red_team",
                                "model": "opus-5.5",
                            },
                            {
                                "id": "reviewer-2",
                                "role": "simplicity advocate",
                                "stance": "advocate",
                                "model": "astra-max",
                            },
                        ],
                    },
                )
            )
            room_id = created["room_id"]
            assert created["phase"] == "blind"
            assert created["translation_lang"] == "zh-CN"
            assert "room_translation_pull" in created["translator_brief"]

            brief = _extract_json(
                await session.call_tool(
                    "room_brief",
                    {"room_id": room_id, "participant_id": "reviewer-1"},
                )
            )
            assert brief["phase"] == "blind"
            assert brief["your_stance"] == "red_team"
            assert any("Pre-mortem" in item for item in brief["rubric"])

            c1 = _extract_json(
                await session.call_tool(
                    "room_commit_blind",
                    {
                        "room_id": room_id,
                        "participant_id": "reviewer-1",
                        "summary": "Write-through delete races under concurrent reads.",
                        "score": 6.0,
                        "claims": [
                            {
                                "kind": "RISK",
                                "severity": "P0",
                                "track": "correctness",
                                "effort": "s",
                                "confidence": 0.95,
                                "title": "Stale read repopulates deleted cache key",
                                "statement": "Concurrent read misses during DB commit can repopulate stale data.",
                                "grounding": [
                                    {
                                        "type": "scenario_trace",
                                        "ref": "Read-miss vs Write-delete race",
                                        "detail": "T1 reads old DB -> T2 updates DB & deletes key -> T1 writes stale value.",
                                    }
                                ],
                                "mitigation": "Use immutable versioned cache keys.",
                            }
                        ],
                    },
                )
            )
            assert c1["unlocked"] is False

            locked = _extract_json(
                await session.call_tool(
                    "room_board",
                    {"room_id": room_id, "participant_id": "reviewer-2"},
                )
            )
            assert locked["locked"] is True

            c2 = _extract_json(
                await session.call_tool(
                    "room_commit_blind",
                    {
                        "room_id": room_id,
                        "participant_id": "reviewer-2",
                        "summary": "Versioned keys simplify invalidation.",
                        "score": 7.5,
                        "claims": [
                            {
                                "kind": "DECISION",
                                "severity": "P1",
                                "track": "architecture",
                                "effort": "s",
                                "confidence": 0.9,
                                "title": "Use immutable versioned keys",
                                "statement": "Include entity revision in cache key so stale writes are harmless.",
                                "grounding": [
                                    {
                                        "type": "constraint_ref",
                                        "ref": "No distributed lock budget",
                                        "detail": "Avoids needing cross-service cache leases.",
                                    }
                                ],
                                "options": [
                                    {
                                        "option": "Versioned keys",
                                        "pros": "Race-free",
                                        "cons": "Requires revision lookup",
                                        "recommended": True,
                                    }
                                ],
                            }
                        ],
                    },
                )
            )
            assert c2["unlocked"] is True

            # Use room_act_batch to submit cross-exam action cleanly
            batch = _extract_json(
                await session.call_tool(
                    "room_act_batch",
                    {
                        "room_id": room_id,
                        "participant_id": "reviewer-2",
                        "actions": [
                            {
                                "claim_id": "C1",
                                "action": "VERIFY",
                                "note": "Confirmed stale-repopulation race under READ COMMITTED.",
                                "confidence": 0.95,
                                "grounding": [
                                    {
                                        "type": "scenario_trace",
                                        "ref": "T1/T2 interleaving",
                                        "detail": "Reproduced under default PG isolation.",
                                    }
                                ],
                            }
                        ],
                    },
                )
            )
            assert batch["applied_count"] == 1

            await session.call_tool(
                "room_act",
                {
                    "room_id": room_id,
                    "participant_id": "reviewer-1",
                    "claim_id": "C2",
                    "action": "VERIFY",
                    "note": "Versioned keys eliminate the P0 race cleanly.",
                    "grounding": [
                        {
                            "type": "constraint_ref",
                            "ref": "Immutable key invariant",
                            "detail": "Old revision writes land on old key namespace.",
                        }
                    ],
                },
            )
            await session.call_tool(
                "room_complete_cross_exam",
                {
                    "room_id": room_id,
                    "participant_id": "reviewer-1",
                    "summary": "Aligned on versioned keys.",
                    "revised_score": 8.0,
                    "priority_claim_ids": ["C1", "C2"],
                    "decision_votes": {"C2": "Versioned keys"},
                },
            )
            await session.call_tool(
                "room_complete_cross_exam",
                {
                    "room_id": room_id,
                    "participant_id": "reviewer-2",
                    "summary": "Aligned on P0 race and mitigation.",
                    "revised_score": 8.0,
                    "priority_claim_ids": ["C1", "C2"],
                    "decision_votes": {"C2": "Versioned keys"},
                },
            )

            verdict = _extract_json(await session.call_tool("room_finalize", {"room_id": room_id}))
            assert verdict["signoff_status"] == "CONDITIONAL_GO"
            assert verdict["borda_priority_ranking"][0]["claim_id"] == "C1"
            assert len(verdict["decision_votes"]["C2"]["Versioned keys"]) == 2
            assert "Full Claim Disposition Ledger" in verdict["markdown_report"]
            assert "Borda Count — Peer-Only vs All-Seat" in verdict["markdown_report"]
            assert "opus-5.5" in verdict["markdown_report"]
            assert "astra-max" in verdict["markdown_report"]

            # Exercise side-channel translation pull & push over stdio MCP after finalize
            pulled = _extract_json(
                await session.call_tool(
                    "room_translation_pull",
                    {"room_id": room_id, "wait_seconds": 0.5},
                )
            )
            assert pulled["room_finalized"] is True
            assert any(p["entity_type"] == "verdict" for p in pulled["pending"])
            room_pending = next(p for p in pulled["pending"] if p["entity_type"] == "room")
            pushed = _extract_json(
                await session.call_tool(
                    "room_translation_push",
                    {
                        "room_id": room_id,
                        "translator_model": "gemini-4-neon",
                        "items": [
                            {
                                "entity_type": "room",
                                "entity_id": room_id,
                                "source_hash": room_pending["source_hash"],
                                "fields": {
                                    "title": "缓存失效方案定案",
                                    "topic": "在直写失效与版本化键之间做出架构决策。",
                                },
                            }
                        ],
                    },
                )
            )
            assert pushed["saved"] == 1
            assert pushed["translation_seq"] == 1

            stats = _extract_json(await session.call_tool("room_stats", {}))
            assert stats["rooms_scanned"] == 1
            assert stats["total_reviewed_claims"] == 2
            assert stats["total_retracted_claims"] == 0
