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
            assert tool_names == {
                "room_create",
                "room_list",
                "room_stats",
                "room_brief",
                "room_commit_blind",
                "room_unlock",
                "room_board",
                "room_claim_detail",
                "room_act",
                "room_add_claim",
                "room_complete_cross_exam",
                "room_finalize",
                "room_signoff",
                "room_translation_pull",
                "room_translation_push",
            }
            assert "room_act_batch" not in tool_names
            create_tool = next(t for t in listed.tools if t.name == "room_create")
            assert "max_rounds" not in create_tool.input_schema.get("properties", {})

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
            assert set(created["dispatch_briefs"].keys()) == {"reviewer-1", "reviewer-2"}
            assert "Seat-A" not in created["dispatch_briefs"]["reviewer-1"]
            assert isinstance(created["setup_warnings"], list)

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

            # Compact board default vs full board detail_level
            compact_board = _extract_json(
                await session.call_tool(
                    "room_board",
                    {"room_id": room_id, "participant_id": "reviewer-2"},
                )
            )
            assert compact_board["detail_level"] == "compact"
            assert "statement_preview" in compact_board["claims"][0]
            assert "blind_summary" not in compact_board["seat_summaries"][0]

            full_board = _extract_json(
                await session.call_tool(
                    "room_board",
                    {"room_id": room_id, "participant_id": "reviewer-2", "detail_level": "full"},
                )
            )
            assert full_board["detail_level"] == "full"
            assert "statement" in full_board["claims"][0]
            assert "blind_summary" in full_board["seat_summaries"][0]

            # Use unified room_act(actions=[...]) for atomic batch submission
            batch = _extract_json(
                await session.call_tool(
                    "room_act",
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
            # With empty chair_notes, verdict ADR is synthesized deterministically (NOT queued redundantly)
            pulled = _extract_json(
                await session.call_tool(
                    "room_translation_pull",
                    {"room_id": room_id, "wait_seconds": 0.5},
                )
            )
            assert pulled["room_finalized"] is True
            assert not any(p["entity_type"] == "verdict" for p in pulled["pending"])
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
            assert stats["min_sample_threshold"] == 5
            assert stats["total_reviewed_claims"] == 2
            assert stats["total_retracted_claims"] == 0
            for m in stats["models"]:
                assert m["sufficient_sample"] is False
                assert isinstance(m["rejection_rate_ci"], list) and len(m["rejection_rate_ci"]) == 2

            # Stage 3 (C28): room_signoff read/write round-trip over stdio MCP
            empty_signoff = _extract_json(
                await session.call_tool("room_signoff", {"room_id": room_id})
            )
            assert empty_signoff["signed_off"] is False
            assert empty_signoff["decisions"] == {}

            saved_signoff = _extract_json(
                await session.call_tool(
                    "room_signoff",
                    {
                        "room_id": room_id,
                        "decisions": {
                            "C1": "adopt",
                            "C2": {"decision": "modify", "note": "Keep TTL cap at 5m"},
                        },
                        "summary": "Proceed with versioned keys and bounded TTL.",
                    },
                )
            )
            assert saved_signoff["signed_off"] is True
            assert saved_signoff["decision_count"] == 2
            assert saved_signoff["counts"]["adopt"] == 1
            assert saved_signoff["counts"]["modify"] == 1
            assert saved_signoff["decisions"]["C2"]["note"] == "Keep TTL cap at 5m"
            assert "ADOPT WITH MODIFICATION" in saved_signoff["markdown_checklist"]

            read_back = _extract_json(
                await session.call_tool("room_signoff", {"room_id": room_id})
            )
            assert read_back["signed_off"] is True
            assert read_back["summary"] == "Proceed with versioned keys and bounded TTL."
            assert set(read_back["decisions"].keys()) == {"C1", "C2"}

            # Finalized room_board surfaces persisted human_signoff for downstream agents
            post_signoff_board = _extract_json(
                await session.call_tool("room_board", {"room_id": room_id})
            )
            assert post_signoff_board["human_signoff"]["signed_off"] is True
            assert post_signoff_board["human_signoff"]["decision_count"] == 2

            # Explicit clear removes a pick cleanly
            updated_signoff = _extract_json(
                await session.call_tool(
                    "room_signoff",
                    {
                        "room_id": room_id,
                        "decisions": {"C1": "adopt", "C2": "clear"},
                    },
                )
            )
            assert set(updated_signoff["decisions"].keys()) == {"C1"}
            assert updated_signoff["summary"] == "Proceed with versioned keys and bounded TTL."


def _extract_error_text(result: object) -> str:
    content = getattr(result, "content", [])
    return "".join(getattr(item, "text", "") for item in content)


async def test_stdio_mcp_surfaces_deliberation_error_codes(tmp_path: Path) -> None:
    """C19: DeliberationError codes & hints MUST reach MCP stdio callers as ToolError."""
    db_path = tmp_path / "errors_e2e.db"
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
            await session.initialize()

            created = _extract_json(
                await session.call_tool(
                    "room_create",
                    {
                        "title": "Error Surfacing Test",
                        "topic": "Verify domain errors surface with codes over MCP stdio.",
                        "participants": [
                            {"id": "p1", "model": "opus-5.5"},
                            {"id": "p2", "model": "astra-max"},
                        ],
                        "translation_lang": "",
                    },
                )
            )
            room_id = created["room_id"]

            await session.call_tool(
                "room_commit_blind",
                {
                    "room_id": room_id,
                    "participant_id": "p1",
                    "summary": "Found locking race in store.",
                    "claims": [
                        {
                            "kind": "RISK",
                            "severity": "P0",
                            "title": "Concurrent lock race",
                            "statement": "Simultaneous writers contend on journal pragma.",
                            "grounding": [
                                {
                                    "type": "code_ref",
                                    "ref": "store.py:603",
                                    "detail": "WAL pragma in connect",
                                }
                            ],
                            "mitigation": "Move WAL setup to init.",
                        }
                    ],
                },
            )
            await session.call_tool(
                "room_commit_blind",
                {
                    "room_id": room_id,
                    "participant_id": "p2",
                    "summary": "Found duplicate locking race and decision.",
                    "claims": [
                        {
                            "kind": "RISK",
                            "severity": "P0",
                            "title": "Cold-start WAL contention",
                            "statement": "Multiple processes fail on cold start.",
                            "grounding": [
                                {
                                    "type": "code_ref",
                                    "ref": "store.py:603",
                                    "detail": "Same WAL pragma issue",
                                }
                            ],
                            "mitigation": "Use cross-process lock.",
                        },
                        {
                            "kind": "DECISION",
                            "severity": "P1",
                            "title": "Locking strategy",
                            "statement": "Choose lock mechanism.",
                            "grounding": [
                                {
                                    "type": "constraint_ref",
                                    "ref": "POSIX support",
                                    "detail": "flock is built into stdlib",
                                }
                            ],
                            "options": [
                                {"option": "flock", "pros": "Simple", "cons": "POSIX"},
                                {"option": "retry-only", "pros": "Portable", "cons": "Racy"},
                            ],
                        },
                    ],
                },
            )

            # 1) GROUNDING_REQUIRED
            res_grounding = await session.call_tool(
                "room_act",
                {
                    "room_id": room_id,
                    "participant_id": "p2",
                    "claim_id": "C1",
                    "action": "VERIFY",
                    "note": "Looks right without any grounding anchor.",
                    "grounding": [],
                },
            )
            assert res_grounding.is_error is True
            err_text = _extract_error_text(res_grounding)
            assert "GROUNDING_REQUIRED:" in err_text
            assert "requires at least one concrete grounding anchor" in err_text

            # 1b) INVALID_EVIDENCE_TIER & unified room_act single-vs-batch guard over stdio
            res_tier = await session.call_tool(
                "room_act",
                {
                    "room_id": room_id,
                    "participant_id": "p2",
                    "claim_id": "C1",
                    "action": "VERIFY",
                    "note": "Claiming live_repro with static code_ref.",
                    "grounding": [
                        {
                            "type": "code_ref",
                            "ref": "store.py:603",
                            "detail": "static read only",
                            "tier": "live_repro",
                        }
                    ],
                },
            )
            assert res_tier.is_error is True
            assert "INVALID_EVIDENCE_TIER:" in _extract_error_text(res_tier)

            res_both = await session.call_tool(
                "room_act",
                {
                    "room_id": room_id,
                    "participant_id": "p2",
                    "claim_id": "C1",
                    "action": "VERIFY",
                    "note": "Passing both single and batch.",
                    "actions": [
                        {
                            "claim_id": "C1",
                            "action": "VERIFY",
                            "note": "In batch.",
                            "grounding": [
                                {"type": "code_ref", "ref": "store.py:1", "detail": "confirmed"}
                            ],
                        }
                    ],
                },
            )
            assert res_both.is_error is True
            assert "INVALID_INPUT:" in _extract_error_text(res_both)

            # 2) OVER_CONCESSION_BLOCKED
            res_concede = await session.call_tool(
                "room_act",
                {
                    "room_id": room_id,
                    "participant_id": "p1",
                    "claim_id": "C1",
                    "action": "CONCEDE",
                    "note": "Politely dropping my claim without refutation.",
                },
            )
            assert res_concede.is_error is True
            err_text = _extract_error_text(res_concede)
            assert "OVER_CONCESSION_BLOCKED:" in err_text
            assert "refuted_by_action_id" in err_text

            # 3) REFINE_AUTHOR_ONLY
            res_refine = await session.call_tool(
                "room_act",
                {
                    "room_id": room_id,
                    "participant_id": "p2",
                    "claim_id": "C1",
                    "action": "REFINE",
                    "note": "Trying to edit peer claim severity.",
                    "proposed_severity": "P2",
                },
            )
            assert res_refine.is_error is True
            assert "REFINE_AUTHOR_ONLY:" in _extract_error_text(res_refine)

            # 4) MERGE_INTO + CLAIM_ALREADY_MERGED
            merge_ok = await session.call_tool(
                "room_act",
                {
                    "room_id": room_id,
                    "participant_id": "p2",
                    "claim_id": "C2",
                    "action": "MERGE_INTO",
                    "target_claim_id": "C1",
                    "note": "Same root cause as C1; pooling evidence.",
                    "idempotency_key": "merge-c2-c1",
                },
            )
            assert merge_ok.is_error is False

            # Conflicting payload with same idempotency_key -> IDEMPOTENCY_CONFLICT
            res_idem = await session.call_tool(
                "room_act",
                {
                    "room_id": room_id,
                    "participant_id": "p2",
                    "claim_id": "C2",
                    "action": "MERGE_INTO",
                    "target_claim_id": "C1",
                    "note": "Different note reusing the same key.",
                    "idempotency_key": "merge-c2-c1",
                },
            )
            assert res_idem.is_error is True
            assert "IDEMPOTENCY_CONFLICT:" in _extract_error_text(res_idem)

            res_merged = await session.call_tool(
                "room_act",
                {
                    "room_id": room_id,
                    "participant_id": "p1",
                    "claim_id": "C2",
                    "action": "VERIFY",
                    "note": "Trying to verify already merged claim.",
                    "grounding": [
                        {"type": "code_ref", "ref": "store.py:603", "detail": "confirmed"}
                    ],
                },
            )
            assert res_merged.is_error is True
            err_text = _extract_error_text(res_merged)
            assert "CLAIM_ALREADY_MERGED:" in err_text
            assert "Act on 'C1' instead" in err_text

            # 5) CROSS_EXAM_INCOMPLETE before seats complete cross_exam
            res_fin = await session.call_tool("room_finalize", {"room_id": room_id})
            assert res_fin.is_error is True
            assert "CROSS_EXAM_INCOMPLETE:" in _extract_error_text(res_fin)

            # 6) Structured decision_votes {"option": ..., "note": ...} + REFINE added_options over stdio
            refine_opt = await session.call_tool(
                "room_act",
                {
                    "room_id": room_id,
                    "participant_id": "p2",
                    "claim_id": "C3",
                    "action": "REFINE",
                    "note": "Adding hybrid option suggested during review.",
                    "added_options": [
                        {
                            "option": "flock + retry",
                            "pros": "Cross-process safe + resilient",
                            "cons": "Tiny lock file",
                            "recommended": True,
                        }
                    ],
                },
            )
            assert refine_opt.is_error is False

            await session.call_tool(
                "room_act",
                {
                    "room_id": room_id,
                    "participant_id": "p1",
                    "claim_id": "C3",
                    "action": "VERIFY",
                    "note": "Confirmed hybrid lock option is ideal.",
                    "grounding": [
                        {"type": "constraint_ref", "ref": "cold start", "detail": "flock + retry"}
                    ],
                },
            )
            await session.call_tool(
                "room_complete_cross_exam",
                {
                    "room_id": room_id,
                    "participant_id": "p1",
                    "summary": "Done reviewing.",
                    "decision_votes": {
                        "C3": {"option": "flock + retry", "note": "With non-POSIX fallback."}
                    },
                },
            )
            await session.call_tool(
                "room_complete_cross_exam",
                {
                    "room_id": room_id,
                    "participant_id": "p2",
                    "summary": "Done reviewing.",
                    "decision_votes": {
                        "C3": {"option": "FLOCK + RETRY", "note": "Keep retry bounded."}
                    },
                },
            )
            verdict = _extract_json(await session.call_tool("room_finalize", {"room_id": room_id}))
            assert len(verdict["decision_votes"]["C3"]["flock + retry"]) == 2
            assert len(verdict["decision_vote_notes"]["C3"]) == 2
