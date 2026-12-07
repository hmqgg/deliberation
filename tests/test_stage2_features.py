"""Stage 2 (v0.5) feature tests: schema slimming, dispatch_briefs, setup_warnings, C27 translation, C8 guardrails & calibrated stats."""

from __future__ import annotations

import json
from pathlib import Path

import pytest

from deliberation_mcp.models import (
    BatchActionInput,
    ClaimInput,
    DecisionOption,
    DeliberationError,
    Grounding,
    ParticipantSpec,
    TranslationItemInput,
)
from deliberation_mcp.server import SERVER_INSTRUCTIONS, create_server
from deliberation_mcp.store import DeliberationStore, wilson_ci_95
from deliberation_mcp.translation import fields_needing_translation, needs_translation

# Baseline v0.4.1 schema footprint measured before Stage 2 slimming:
# 15 tools (34,246 chars) + SERVER_INSTRUCTIONS (4,533 chars) = 38,779 chars.
V041_BASELINE_SCHEMA_CHARS = 38_779


async def test_mcp_schema_token_footprint_slimming(tmp_path: Path) -> None:
    """C6: Consolidating room_act_batch, removing max_rounds, and trimming prose reduces schema size."""
    store = DeliberationStore(tmp_path / "schema.db")
    mcp = create_server(store)
    tools = await mcp.list_tools()

    tool_names = {t.name for t in tools}
    assert len(tools) == 15
    assert "room_act_batch" not in tool_names
    assert "room_act" in tool_names
    assert "room_signoff" in tool_names

    create_schema = next(t for t in tools if t.name == "room_create").input_schema
    assert "max_rounds" not in create_schema.get("properties", {})

    board_schema = next(t for t in tools if t.name == "room_board").input_schema
    assert "detail_level" in board_schema.get("properties", {})

    act_schema = next(t for t in tools if t.name == "room_act").input_schema
    assert "actions" in act_schema.get("properties", {})
    assert "claim_id" in act_schema.get("properties", {})

    tools_json = json.dumps([t.model_dump(mode="json") for t in tools], ensure_ascii=False)
    total_chars = len(tools_json) + len(SERVER_INSTRUCTIONS)
    # Require >= 20% reduction vs v0.4.1 baseline (38,779 -> < 31,000 chars)
    assert total_chars < int(V041_BASELINE_SCHEMA_CHARS * 0.80)


def test_dispatch_briefs_setup_warnings_and_role_focus_lens(tmp_path: Path) -> None:
    """C30 + Role/Stance Best Practices: neutral dispatch_briefs, setup_warnings, non-binding role lens."""
    store = DeliberationStore(tmp_path / "setup.db")

    # 1) Clean default best practice: heterogeneous models + uniform neutral + empty role + concise topic
    clean = store.create_room(
        title="Clean Default Setup",
        topic="Evaluate migration strategy for user sessions.",
        participants=[
            ParticipantSpec(id="rev-a", model="claude-opus-5-5"),
            ParticipantSpec(id="rev-b", model="gpt-6.2-astra"),
        ],
        translation_lang="",
    )
    assert clean["setup_warnings"] == []
    assert set(clean["dispatch_briefs"]) == {"rev-a", "rev-b"}
    brief_a = clean["dispatch_briefs"]["rev-a"]
    assert clean["room_id"] in brief_a
    assert "rev-a" in brief_a
    # Zero leakage of seat mapping, peer IDs, or model names
    assert "Seat-A" not in brief_a and "Seat-B" not in brief_a
    assert "rev-b" not in brief_a
    assert "claude-opus-5-5" not in brief_a and "gpt-6.2-astra" not in brief_a

    # 2) Trigger all 3 setup_warnings: long topic + 2 attack stances w/ 0 advocate + distinct roles
    warned = store.create_room(
        title="Warned Setup",
        topic="X" * 650,
        participants=[
            ParticipantSpec(id="p1", role="DB & storage", stance="red_team", model="m1"),
            ParticipantSpec(id="p2", role="Frontend UI", stance="skeptic", model="m2"),
        ],
        translation_lang="",
    )
    warnings = warned["setup_warnings"]
    assert len(warnings) == 3
    assert any("hypothesis anchoring" in w for w in warnings)
    assert any("Unbalanced attack stances" in w for w in warnings)
    assert any("Distinct non-empty roles" in w for w in warnings)

    # 3) Symmetric tension (neutral + red_team + advocate) does NOT trigger attack-bias warning
    sym = store.create_room(
        title="Symmetric Tension",
        topic="Evaluate distributed lock alternatives.",
        participants=[
            ParticipantSpec(id="p1", stance="neutral"),
            ParticipantSpec(id="p2", stance="red_team"),
            ParticipantSpec(id="p3", stance="advocate"),
        ],
        translation_lang="",
    )
    assert sym["setup_warnings"] == []

    # 4) Non-empty role in room_brief is framed strictly as a non-binding focus lens
    seat_brief = store.get_brief(room_id=warned["room_id"], participant_id="p1")
    assert "FOCUS LENS (NOT a domain wall)" in seat_brief["instruction"]
    assert "Priority focus lens only" in seat_brief["role_note"]


def test_room_board_compact_vs_full_payload_slimming(tmp_path: Path) -> None:
    """C26: Compact default board keeps 30+ claim rooms dramatically smaller than full mode."""
    store = DeliberationStore(tmp_path / "board_size.db")
    room_id = store.create_room(
        title="Large 32-Claim Audit",
        topic="Audit full backend module.",
        participants=[ParticipantSpec(id="p1"), ParticipantSpec(id="p2")],
        translation_lang="",
    )["room_id"]

    long_stmt = "Detailed failure analysis sentence explaining concurrency race. " * 12
    long_mit = "Step-by-step migration plan and rollback runbook. " * 10
    long_summary = "Comprehensive blind executive essay. " * 30

    for pid in ("p1", "p2"):
        claims = [
            ClaimInput(
                kind="DECISION" if i == 0 else "RISK",
                severity="P1",
                title=f"{pid} finding {i}",
                statement=long_stmt,
                grounding=[Grounding(type="code_ref", ref=f"src/m{i}.py:10", detail="source ref")],
                options=[DecisionOption(option="Keep"), DecisionOption(option="Refactor")]
                if i == 0
                else [],
                mitigation=long_mit,
            )
            for i in range(16)
        ]
        store.commit_blind_review(
            room_id=room_id,
            participant_id=pid,
            summary=long_summary,
            claims=claims,
        )

    compact = store.get_board(room_id=room_id, participant_id="p1")
    full = store.get_board(room_id=room_id, participant_id="p1", detail_level="full")

    assert compact["detail_level"] == "compact"
    assert full["detail_level"] == "full"
    assert len(compact["claims"]) == 32
    assert all(len(c["statement_preview"]) <= 280 for c in compact["claims"])
    assert all("mitigation" not in c for c in compact["claims"])
    assert all("blind_summary" not in s for s in compact["seat_summaries"])
    assert any(c["option_labels"] == ["Keep", "Refactor"] for c in compact["claims"])

    assert all(c["statement"] == long_stmt.strip() for c in full["claims"])
    assert all("mitigation" in c for c in full["claims"])
    assert all("blind_summary" in s for s in full["seat_summaries"])

    compact_bytes = len(json.dumps(compact, ensure_ascii=False))
    full_bytes = len(json.dumps(full, ensure_ascii=False))
    assert compact_bytes < full_bytes * 0.55


def test_translation_per_field_validation_and_deterministic_adr(tmp_path: Path) -> None:
    """C27: Per-field detection, strict push schema validation, and deterministic ADR synthesis."""
    # Per-field detection catches mixed-language items even when title is Chinese!
    mixed = {
        "title": "数据库初始化锁竞争问题修复方案及回归测试说明",
        "statement": "Concurrent writers hit SQLITE_BUSY during cold-start WAL initialization.",
    }
    assert needs_translation(mixed, "zh-CN") is True
    assert fields_needing_translation(mixed, "zh-CN") == ["statement"]

    store = DeliberationStore(tmp_path / "tr.db")
    created = store.create_room(
        title="Translation Redesign Room",
        topic="Validate per-field translation and deterministic ADR synthesis.",
        participants=[ParticipantSpec(id="p1", model="m1"), ParticipantSpec(id="p2", model="m2")],
        non_goals=["Public internet exposure"],
        translation_lang="zh-CN",
    )
    room_id = created["room_id"]
    assert "Checkpoint-burst" in created["translator_brief"]

    store.commit_blind_review(
        room_id=room_id,
        participant_id="p1",
        summary="Mixed language claim.",
        claims=[
            ClaimInput(
                kind="DECISION",
                severity="P1",
                title="数据库连接池策略选择方案说明",
                statement="Choose between pooled connections and per-request handles under burst load.",
                grounding=[
                    Grounding(
                        type="code_ref",
                        ref="src/db.py:12",
                        detail="Current code opens a new connection per transaction.",
                    )
                ],
                options=[
                    DecisionOption(option="Pool", pros="Lower latency", cons="State management"),
                    DecisionOption(option="Per-tx", pros="Simple isolation", cons="Higher overhead"),
                ],
                mitigation="Benchmark pool under 20 concurrent workers.",
            )
        ],
    )
    store.commit_blind_review(
        room_id=room_id,
        participant_id="p2",
        summary="Verified peer claim.",
        claims=[],
        clean_attestation=[
            Grounding(type="code_ref", ref="src/db.py:1", detail="检查连接释放逻辑无泄漏"),
            Grounding(type="code_ref", ref="src/db.py:50", detail="检查事务回滚路径完整"),
        ],
    )
    store.act_on_claim(
        room_id=room_id,
        participant_id="p2",
        claim_id="C1",
        action="VERIFY",
        note="Confirmed connection creation happens on every transaction call.",
        grounding=[Grounding(type="code_ref", ref="src/db.py:12", detail="confirmed")],
    )
    store.complete_cross_exam(
        room_id=room_id,
        participant_id="p1",
        summary="Done.",
        decision_votes={"C1": "Pool"},
    )
    store.complete_cross_exam(
        room_id=room_id,
        participant_id="p2",
        summary="Done.",
        decision_votes={"C1": "Pool"},
    )
    store.finalize_room(room_id=room_id, chair_notes="Proceed with pooled connections after soak test.")

    pulled = store.pull_pending_translations(room_id=room_id)
    pending_by_key = {(p["entity_type"], p["entity_id"]): p for p in pulled["pending"]}

    # Mixed-language C1 MUST be queued (statement/mitigation/options/grounding_details need zh-CN)
    assert ("claim", "C1") in pending_by_key
    assert "title" not in pending_by_key[("claim", "C1")]["fields_needing_translation"]
    assert "statement" in pending_by_key[("claim", "C1")]["fields_needing_translation"]

    # Verdict queues ONLY chair_notes (NOT redundant full markdown_report!)
    assert ("verdict", "final") in pending_by_key
    assert list(pending_by_key[("verdict", "final")]["fields"].keys()) == ["chair_notes"]

    # Schema validation guards: unknown key, wrong type, mismatched list lengths -> INVALID_TRANSLATION_PAYLOAD
    c1_hash = pending_by_key[("claim", "C1")]["source_hash"]
    for bad_fields in [
        {},
        {"unknown_key": "nope"},
        {"statement": ["not", "a", "string"]},
        {"grounding_details": ["too", "many"]},
        {"options": [{"option": "Only one"}]},
        {"options": [{"option": "Pool", "bad_subkey": "x"}, {"option": "Per-tx"}]},
    ]:
        with pytest.raises(DeliberationError) as exc:
            store.save_translations(
                room_id=room_id,
                items=[
                    TranslationItemInput(
                        entity_type="claim",
                        entity_id="C1",
                        source_hash=c1_hash,
                        fields=bad_fields,
                    )
                ],
            )
        assert exc.value.code == "INVALID_TRANSLATION_PAYLOAD"

    # Push valid translations for room, claim C1, action, and verdict chair_notes
    room_p = pending_by_key[("room", room_id)]
    act_key = next(k for k in pending_by_key if k[0] == "action")
    act_p = pending_by_key[act_key]
    ver_p = pending_by_key[("verdict", "final")]

    saved = store.save_translations(
        room_id=room_id,
        translator_model="gemini-4-neon",
        items=[
            TranslationItemInput(
                entity_type="room",
                entity_id=room_id,
                source_hash=room_p["source_hash"],
                fields={
                    "title": "翻译重构房间",
                    "topic": "验证逐字段翻译与确定性 ADR 合成。",
                    "non_goals": ["公网暴露"],
                },
            ),
            TranslationItemInput(
                entity_type="claim",
                entity_id="C1",
                source_hash=c1_hash,
                fields={
                    "statement": "在突发负载下需要在连接池和单事务直连之间权衡。",
                    "mitigation": "在 20 并发工作线程下压测连接池。",
                    "grounding_details": ["当前每次事务都会新建连接。"],
                    "options": [
                        {"option": "连接池", "pros": "延迟更低", "cons": "需要状态管理"},
                        {"option": "按事务新建", "pros": "隔离简单", "cons": "开销较高"},
                    ],
                },
            ),
            TranslationItemInput(
                entity_type="action",
                entity_id=act_p["entity_id"],
                source_hash=act_p["source_hash"],
                fields={"note": "已核实每次事务都会创建新连接。"},
            ),
            TranslationItemInput(
                entity_type="verdict",
                entity_id="final",
                source_hash=ver_p["source_hash"],
                fields={"chair_notes": "压测通过后采用连接池方案。"},
            ),
        ],
    )
    assert saved["saved"] == 4
    assert saved["status"]["pending_count"] == 0

    # Snapshot deterministically synthesizes Chinese markdown_report_translated!
    snap = store.get_viewer_snapshot(room_id=room_id)
    md_zh = snap["verdict"]["markdown_report_translated"]
    assert md_zh is not None
    assert "# 审阅定案报告 (ADR)：翻译重构房间" in md_zh
    assert "在突发负载下需要在连接池和单事务直连之间权衡。" in md_zh
    assert "已核实每次事务都会创建新连接。" in md_zh
    assert "压测通过后采用连接池方案。" in md_zh
    assert "公网暴露" in md_zh


def test_evidence_tier_guardrails_and_calibrated_room_stats(tmp_path: Path) -> None:
    """C8: Reject elevated tiers on static ref types; calibrate room_stats with Wilson CIs & sample thresholds."""
    assert wilson_ci_95(0, 0) is None
    ci_mid = wilson_ci_95(5, 10)
    assert ci_mid is not None and 20.0 < ci_mid[0] < 30.0 and 70.0 < ci_mid[1] < 80.0
    ci_zero = wilson_ci_95(0, 10)
    assert ci_zero is not None and ci_zero[0] == 0.0 and ci_zero[1] > 0.0
    ci_all = wilson_ci_95(10, 10)
    assert ci_all is not None and ci_all[0] < 100.0 and ci_all[1] == 100.0

    store = DeliberationStore(tmp_path / "c8.db")
    room_id = store.create_room(
        title="Evidence Guardrail & Calibrated Stats",
        topic="Verify tier guardrails and calibrated stats.",
        participants=[
            ParticipantSpec(id="p1", model="  Claude-Opus-5-5  ", reasoning_effort="high"),
            ParticipantSpec(id="p2", model="gpt-6.2-astra-max"),
        ],
        translation_lang="",
    )["room_id"]

    # Reject purely static ref types with live_repro or mock_test
    for static_type in ("code_ref", "constraint_ref", "doc_ref", "spec_ref", "design_doc", "architecture_ref"):
        for elevated_tier in ("mock_test", "live_repro"):
            with pytest.raises(DeliberationError) as exc:
                store.commit_blind_review(
                    room_id=room_id,
                    participant_id="p1",
                    summary="Inflated tier test.",
                    claims=[
                        ClaimInput(
                            kind="RISK",
                            severity="P1",
                            title="Inflated tier claim",
                            statement="Claiming live_repro on static ref.",
                            grounding=[
                                Grounding(
                                    type=static_type,  # type: ignore[arg-type]
                                    ref="src/app.py:1",
                                    detail="just read the code",
                                    tier=elevated_tier,  # type: ignore[arg-type]
                                )
                            ],
                        )
                    ],
                )
            assert exc.value.code == "INVALID_EVIDENCE_TIER"

    # Empirical types with elevated tiers succeed!
    store.commit_blind_review(
        room_id=room_id,
        participant_id="p1",
        summary="Empirical claims.",
        claims=[
            ClaimInput(
                kind="RISK",
                severity="P1",
                title=f"Empirical claim {i}",
                statement=f"Verified via empirical output {i}.",
                grounding=[
                    Grounding(
                        type="test_output" if i % 2 == 0 else "cmd_output",
                        ref=f"pytest_case_{i}",
                        detail=f"failed with assertion {i}",
                        tier="mock_test" if i % 2 == 0 else "live_repro",
                    )
                ],
            )
            for i in range(5)
        ],
    )
    store.commit_blind_review(
        room_id=room_id,
        participant_id="p2",
        summary="Static claim.",
        claims=[
            ClaimInput(
                kind="RISK",
                severity="P2",
                title="Static ref claim",
                statement="Legitimate static finding.",
                grounding=[Grounding(type="code_ref", ref="src/x.py:9", detail="static check", tier="static")],
            )
        ],
    )

    # Also reject elevated tier on static ref inside act_on_claim / act_batch
    with pytest.raises(DeliberationError) as exc:
        store.act_batch(
            room_id=room_id,
            participant_id="p2",
            actions=[
                BatchActionInput(
                    claim_id="C1",
                    action="VERIFY",
                    note="Bogus live_repro on code_ref.",
                    grounding=[
                        Grounding(type="code_ref", ref="src/app.py:1", detail="read only", tier="live_repro")
                    ],
                )
            ],
        )
    assert exc.value.code == "INVALID_EVIDENCE_TIER"

    # Have p2 verify C1..C4 and challenge C5; p1 concedes C5; p1 verifies C6
    store.act_batch(
        room_id=room_id,
        participant_id="p2",
        actions=[
            BatchActionInput(
                claim_id=f"C{i}",
                action="VERIFY",
                note=f"Confirmed C{i}.",
                grounding=[Grounding(type="code_ref", ref=f"src/x.py:{i}", detail="confirmed")],
            )
            for i in range(1, 5)
        ]
        + [
            BatchActionInput(
                claim_id="C5",
                action="CHALLENGE",
                note="C5 is a false positive.",
                grounding=[Grounding(type="runtime_trace", ref="trace.log", detail="no failure", tier="live_repro")],
            )
        ],
    )
    c5_chal = store.get_claim_details(room_id=room_id, claim_ids=["C5"])["claims"][0]["actions"][0]["id"]
    store.act_on_claim(
        room_id=room_id,
        participant_id="p1",
        claim_id="C5",
        action="CONCEDE",
        note="Retracting C5.",
        refuted_by_action_id=c5_chal,
    )
    store.act_on_claim(
        room_id=room_id,
        participant_id="p1",
        claim_id="C6",
        action="VERIFY",
        note="Confirmed C6.",
        grounding=[Grounding(type="code_ref", ref="src/x.py:9", detail="confirmed")],
    )

    # Second room with lowercase/normalized model ID consolidates with Room 1's "  Claude-Opus-5-5  "
    r2 = store.create_room(
        title="Model Normalization Room",
        topic="Verify case-insensitive whitespace-normalized consolidation.",
        participants=[
            ParticipantSpec(id="p1b", model="claude-opus-5-5", reasoning_effort="high"),
            ParticipantSpec(id="p2b", model="gpt-6.2-astra", reasoning_effort="max"),
        ],
        translation_lang="",
    )["room_id"]
    store.commit_blind_review(
        room_id=r2,
        participant_id="p1b",
        summary="Clean.",
        claims=[],
        clean_attestation=[
            Grounding(type="code_ref", ref="a.py:1", detail="safe 1"),
            Grounding(type="code_ref", ref="a.py:2", detail="safe 2"),
        ],
    )
    store.commit_blind_review(
        room_id=r2,
        participant_id="p2b",
        summary="Clean.",
        claims=[],
        clean_attestation=[
            Grounding(type="code_ref", ref="b.py:1", detail="safe 1"),
            Grounding(type="code_ref", ref="b.py:2", detail="safe 2"),
        ],
    )

    stats = store.get_model_stats(min_sample_threshold=5)
    assert stats["min_sample_threshold"] == 5
    by_model = {m["model"]: m for m in stats["models"]}
    assert set(by_model) == {"claude-opus-5-5", "gpt-6.2-astra"}

    opus = by_model["claude-opus-5-5"]
    assert opus["rooms_participated"] == 2
    assert opus["reviewed_claims"] == 5
    assert opus["retracted_claims"] == 1
    assert opus["sufficient_sample"] is True
    assert opus["rejection_rate"] == 20.0
    assert opus["rejection_rate_ci"] == wilson_ci_95(1, 5)
    assert opus["challenge_upheld_rate"] is None
    assert opus["challenge_upheld_rate_ci"] is None
    assert opus["reasoning_efforts"][0]["reasoning_effort"] == "high"
    assert opus["reasoning_efforts"][0]["sufficient_sample"] is True
    assert opus["reasoning_efforts"][0]["rejection_rate_ci"] == wilson_ci_95(1, 5)

    astra = by_model["gpt-6.2-astra"]
    assert astra["reviewed_claims"] == 1
    assert astra["sufficient_sample"] is False
    assert astra["challenges_issued"] == 1
    assert astra["challenges_upheld"] == 1
    assert astra["challenge_upheld_rate"] == 100.0
    assert astra["challenge_upheld_rate_ci"] == wilson_ci_95(1, 1)
