"""Side-channel translation: per-field language detection, schema validation, and ADR synthesis."""

from __future__ import annotations

import hashlib
import json
import re
import sqlite3
from collections.abc import Mapping
from typing import Any

from deliberation_mcp.models import DeliberationError, TranslationEntityType
from deliberation_mcp.verdict import render_markdown_report

_FENCED_CODE_RE = re.compile(r"```.*?```", re.S)
_INLINE_CODE_RE = re.compile(r"`[^`]+`")
_URL_RE = re.compile(r"https?://\S+")
_PATH_TOKEN_RE = re.compile(r"\b[\w./-]+\.[A-Za-z]{1,6}(?::\d+(?:-\d+)?)?\b")
_CJK_RE = re.compile(r"[\u4e00-\u9fff]")
_LATIN_WORD_RE = re.compile(r"[A-Za-z]{2,}")

_ALLOWED_FIELDS: dict[TranslationEntityType, set[str]] = {
    "room": {"title", "topic", "threat_model", "non_goals", "rubric"},
    "claim": {"title", "statement", "mitigation", "options", "grounding_details"},
    "action": {"note"},
    "verdict": {"chair_notes", "markdown_report"},
}

_STRING_FIELDS: dict[TranslationEntityType, set[str]] = {
    "room": {"title", "topic", "threat_model"},
    "claim": {"title", "statement", "mitigation"},
    "action": {"note"},
    "verdict": {"chair_notes", "markdown_report"},
}

_STRING_LIST_FIELDS: dict[TranslationEntityType, set[str]] = {
    "room": {"non_goals", "rubric"},
    "claim": {"grounding_details"},
    "action": set(),
    "verdict": set(),
}

_OPTION_KEYS = frozenset({"option", "pros", "cons"})


def source_hash(fields: Mapping[str, Any]) -> str:
    canonical = json.dumps(fields, ensure_ascii=False, sort_keys=True, separators=(",", ":"))
    return hashlib.sha256(canonical.encode("utf-8")).hexdigest()[:16]


def text_needs_translation(text: str, target_lang: str) -> bool:
    """Detect whether a single text field needs translation into `target_lang`."""
    raw = text.strip()
    if not raw:
        return False
    stripped = _FENCED_CODE_RE.sub(" ", raw)
    stripped = _INLINE_CODE_RE.sub(" ", stripped)
    stripped = _URL_RE.sub(" ", stripped)
    stripped = _PATH_TOKEN_RE.sub(" ", stripped)
    if target_lang.lower().startswith("zh"):
        cjk = len(_CJK_RE.findall(stripped))
        latin_words = len(_LATIN_WORD_RE.findall(stripped))
        if latin_words < 3:
            return False
        if cjk >= 4 and (cjk / (cjk + latin_words)) >= 0.45:
            return False
        return True
    return bool(stripped.strip())


def field_needs_translation(value: Any, target_lang: str) -> bool:
    """Recursively evaluate per-field translation need without concatenating sibling fields."""
    if isinstance(value, str):
        return text_needs_translation(value, target_lang)
    if isinstance(value, list):
        return any(field_needs_translation(item, target_lang) for item in value)
    if isinstance(value, dict):
        return any(field_needs_translation(v, target_lang) for v in value.values())
    return False


def fields_needing_translation(fields: Mapping[str, Any], target_lang: str) -> list[str]:
    """Return top-level field names that require translation into `target_lang`."""
    return [key for key, value in fields.items() if field_needs_translation(value, target_lang)]


def needs_translation(fields: Mapping[str, Any], target_lang: str) -> bool:
    """Per-field language detection: True if ANY translatable field needs translation."""
    return bool(fields_needing_translation(fields, target_lang))


def extract_room_fields(room: sqlite3.Row) -> dict[str, Any]:
    fields: dict[str, Any] = {
        "title": str(room["title"]),
        "topic": str(room["topic"]),
    }
    threat = str(room["threat_model"] or "")
    if threat:
        fields["threat_model"] = threat
    non_goals: list[str] = json.loads(room["non_goals_json"] or "[]")
    if non_goals:
        fields["non_goals"] = non_goals
    return fields


def extract_claim_fields(row: sqlite3.Row) -> dict[str, Any]:
    fields: dict[str, Any] = {
        "title": str(row["title"]),
        "statement": str(row["statement"]),
    }
    mitigation = str(row["mitigation"] or "")
    if mitigation:
        fields["mitigation"] = mitigation
    options = json.loads(row["options_json"] or "[]")
    if options:
        fields["options"] = [
            {
                "option": str(o.get("option", "")),
                "pros": str(o.get("pros", "")),
                "cons": str(o.get("cons", "")),
            }
            for o in options
        ]
    grounding = json.loads(row["grounding_json"] or "[]")
    if grounding:
        fields["grounding_details"] = [str(g.get("detail", "")) for g in grounding]
    return fields


def extract_action_fields(row: sqlite3.Row | Mapping[str, Any]) -> dict[str, Any]:
    return {"note": str(row["note"])}


def extract_verdict_fields(verdict: Mapping[str, Any]) -> dict[str, Any]:
    """Extract only free-text chair_notes for verdict translation (ADR is synthesized deterministically)."""
    chair_notes = str(verdict.get("chair_notes") or "").strip()
    if not chair_notes:
        return {}
    return {"chair_notes": chair_notes}


def validate_translation_fields(
    *,
    entity_type: TranslationEntityType,
    entity_id: str,
    fields: Any,
    source_fields: Mapping[str, Any] | None = None,
) -> None:
    """Validate pushed translation payload schema, field types, and exact list lengths."""
    if not isinstance(fields, dict) or not fields:
        raise DeliberationError(
            "INVALID_TRANSLATION_PAYLOAD",
            f"Translation for ({entity_type}, {entity_id}) must provide a non-empty fields object.",
        )

    allowed = _ALLOWED_FIELDS[entity_type]
    unknown = sorted(set(fields.keys()) - allowed)
    if unknown:
        raise DeliberationError(
            "INVALID_TRANSLATION_PAYLOAD",
            f"Translation for ({entity_type}, {entity_id}) contains unsupported keys {unknown}; "
            f"allowed keys are {sorted(allowed)}.",
        )

    str_keys = _STRING_FIELDS[entity_type]
    str_list_keys = _STRING_LIST_FIELDS[entity_type]

    for key, val in fields.items():
        if key in str_keys:
            if not isinstance(val, str):
                raise DeliberationError(
                    "INVALID_TRANSLATION_PAYLOAD",
                    f"Field '{key}' for ({entity_type}, {entity_id}) must be a string.",
                )
        elif key in str_list_keys:
            if not isinstance(val, list) or not all(isinstance(el, str) for el in val):
                raise DeliberationError(
                    "INVALID_TRANSLATION_PAYLOAD",
                    f"Field '{key}' for ({entity_type}, {entity_id}) must be a list of strings.",
                )
            if source_fields is not None:
                src_list = source_fields.get(key)
                expected_len = len(src_list) if isinstance(src_list, list) else 0
                if len(val) != expected_len:
                    raise DeliberationError(
                        "INVALID_TRANSLATION_PAYLOAD",
                        f"Field '{key}' for ({entity_type}, {entity_id}) length {len(val)} "
                        f"does not match source length {expected_len}.",
                    )
        elif entity_type == "claim" and key == "options":
            if not isinstance(val, list):
                raise DeliberationError(
                    "INVALID_TRANSLATION_PAYLOAD",
                    f"Field 'options' for (claim, {entity_id}) must be a list of option objects.",
                )
            if source_fields is not None:
                src_opts = source_fields.get("options")
                expected_len = len(src_opts) if isinstance(src_opts, list) else 0
                if len(val) != expected_len:
                    raise DeliberationError(
                        "INVALID_TRANSLATION_PAYLOAD",
                        f"Field 'options' for (claim, {entity_id}) length {len(val)} "
                        f"does not match source length {expected_len}.",
                    )
            for idx, opt in enumerate(val):
                if not isinstance(opt, dict):
                    raise DeliberationError(
                        "INVALID_TRANSLATION_PAYLOAD",
                        f"Field 'options[{idx}]' for (claim, {entity_id}) must be an object.",
                    )
                bad_opt_keys = sorted(set(opt.keys()) - _OPTION_KEYS)
                if bad_opt_keys:
                    raise DeliberationError(
                        "INVALID_TRANSLATION_PAYLOAD",
                        f"Field 'options[{idx}]' for (claim, {entity_id}) has unsupported keys "
                        f"{bad_opt_keys}; allowed: {sorted(_OPTION_KEYS)}.",
                    )
                for ok, ov in opt.items():
                    if not isinstance(ov, str):
                        raise DeliberationError(
                            "INVALID_TRANSLATION_PAYLOAD",
                            f"Field 'options[{idx}].{ok}' for (claim, {entity_id}) must be a string.",
                        )


def render_translated_markdown_report(
    *,
    room: sqlite3.Row,
    verdict: Mapping[str, Any],
    target_lang: str,
    room_translation: Mapping[str, Any] | None,
    claim_translations: Mapping[str, Mapping[str, Any]],
    action_translations: Mapping[str, Mapping[str, Any]],
    verdict_translation: Mapping[str, Any] | None,
) -> str | None:
    """Synthesize translated ADR deterministically from existing room/claim/action/chair overlays."""
    # Backward compatibility: if an older DB stored a full translated markdown_report, honor it.
    if verdict_translation and isinstance(verdict_translation.get("markdown_report"), str):
        legacy = str(verdict_translation["markdown_report"]).strip()
        if legacy:
            return legacy

    has_any_overlay = bool(
        room_translation
        or claim_translations
        or action_translations
        or (verdict_translation and verdict_translation.get("chair_notes"))
    )
    if not has_any_overlay:
        return None

    title_override = (
        str(room_translation["title"])
        if room_translation and isinstance(room_translation.get("title"), str)
        else None
    )
    threat_override = (
        str(room_translation["threat_model"])
        if room_translation and isinstance(room_translation.get("threat_model"), str)
        else None
    )
    non_goals_override = (
        [str(x) for x in room_translation["non_goals"]]
        if room_translation and isinstance(room_translation.get("non_goals"), list)
        else None
    )

    translated_claims: list[dict[str, Any]] = []
    title_by_cid: dict[str, str] = {}
    for orig_claim in verdict.get("claims", []):
        c = dict(orig_claim)
        cid = str(c["claim_id"])
        ctr = claim_translations.get(cid)
        if ctr:
            if isinstance(ctr.get("title"), str):
                c["title"] = ctr["title"]
            if isinstance(ctr.get("statement"), str):
                c["statement"] = ctr["statement"]
            if isinstance(ctr.get("mitigation"), str):
                c["mitigation"] = ctr["mitigation"]
            if isinstance(ctr.get("grounding_details"), list):
                details = ctr["grounding_details"]
                new_grounding = []
                for idx, g in enumerate(c.get("grounding", [])):
                    g_copy = dict(g)
                    if idx < len(details) and isinstance(details[idx], str):
                        g_copy["detail"] = details[idx]
                    new_grounding.append(g_copy)
                c["grounding"] = new_grounding
            if isinstance(ctr.get("options"), list):
                tr_opts = ctr["options"]
                new_opts = []
                for idx, o in enumerate(c.get("options", [])):
                    o_copy = dict(o)
                    if idx < len(tr_opts) and isinstance(tr_opts[idx], dict):
                        for k in ("option", "pros", "cons"):
                            if isinstance(tr_opts[idx].get(k), str):
                                o_copy[k] = tr_opts[idx][k]
                    new_opts.append(o_copy)
                c["options"] = new_opts

        new_acts: list[dict[str, Any]] = []
        for a in c.get("actions", []):
            a_copy = dict(a)
            atr = action_translations.get(str(a_copy["id"]))
            if atr and isinstance(atr.get("note"), str):
                a_copy["note"] = atr["note"]
            new_acts.append(a_copy)
        c["actions"] = new_acts

        title_by_cid[cid] = str(c["title"])
        translated_claims.append(c)

    by_id = {c["claim_id"]: c for c in translated_claims}
    blocking_p0 = [by_id[cid] for cid in verdict.get("blocking_claim_ids", []) if cid in by_id]
    human_tradeoffs = [
        by_id[cid] for cid in verdict.get("human_tradeoff_claim_ids", []) if cid in by_id
    ]
    quick_wins = [by_id[cid] for cid in verdict.get("quick_win_claim_ids", []) if cid in by_id]
    preserved_minority = [
        by_id[cid] for cid in verdict.get("preserved_minority_claim_ids", []) if cid in by_id
    ]

    borda_translated: list[dict[str, Any]] = []
    for row in verdict.get("borda_priority_ranking", []):
        r_copy = dict(row)
        cid = str(r_copy["claim_id"])
        if cid in title_by_cid:
            r_copy["title"] = title_by_cid[cid]
        borda_translated.append(r_copy)

    chair_notes = str(verdict.get("chair_notes") or "")
    if verdict_translation and isinstance(verdict_translation.get("chair_notes"), str):
        chair_notes = verdict_translation["chair_notes"]

    return render_markdown_report(
        room=room,
        signoff_status=verdict["signoff_status"],
        reveal_map=verdict.get("reveal_map", []),
        claims=translated_claims,
        blocking_p0=blocking_p0,
        human_tradeoffs=human_tradeoffs,
        quick_wins=quick_wins,
        preserved_minority=preserved_minority,
        borda_ranking=borda_translated,
        decision_tally=verdict.get("decision_votes", {}),
        decision_vote_notes=verdict.get("decision_vote_notes", {}),
        incomplete_seats=verdict.get("incomplete_participants", []),
        excluded_seats=verdict.get("excluded_participants", []),
        telemetry=verdict.get("telemetry", {}),
        chair_notes=chair_notes,
        title_override=title_override,
        threat_model_override=threat_override,
        non_goals_override=non_goals_override,
        lang=target_lang,
    )


def build_translator_brief(room_id: str, target_lang: str) -> str:
    return (
        f"You are an ISOLATED side-channel translator sub-agent for deliberation room `{room_id}` "
        f"(target language: `{target_lang}`).\n"
        "Strict isolation rules:\n"
        "- Do NOT inspect code, do NOT review/judge claims, and do NOT call room_board, "
        "room_commit_blind, or room_act.\n"
        "Execution modes:\n"
        "- Checkpoint-burst (recommended, zero idle polling): run once after blind unlock and once "
        f"after finalize via `room_translation_pull(room_id='{room_id}', target_lang='{target_lang}', "
        "wait_seconds=0)` -> translate all `pending` items -> `room_translation_push(...)` -> exit.\n"
        "- Live polling (optional): loop `room_translation_pull(room_id='{room_id}', "
        f"target_lang='{target_lang}', wait_seconds=20)` until `room_finalized=true` and `pending=[]` "
        "(or 12 consecutive empty waits).\n"
        "Note: Final ADR markdown is synthesized deterministically from translated room/claim/action "
        "overlays (plus `chair_notes` only if present) — you never need to translate a full ADR.\n"
        "Translation style (speak plain human language / 尽量说人话):\n"
        f"- Translate prose in `fields` into clear, idiomatic `{target_lang}` as a senior engineer "
        "explaining directly to a teammate — concrete and free of stiff translationese "
        "(避免翻译腔、长难定语从句和空洞官话).\n"
        "- Stay 100% faithful to technical meaning: preserve code identifiers, file paths, symbols, "
        "commands, UPPER_SNAKE error codes, JSON keys, and exact list lengths verbatim.\n"
        f"- Push with `room_translation_push(room_id='{room_id}', target_lang='{target_lang}', "
        "translator_model='<your model id>', items=[...])`.\n"
        "- Reply ONLY with a 1-line count (e.g. "
        f"`Translated N items to {target_lang} for {room_id}`) — NEVER quote claims or actions."
    )
