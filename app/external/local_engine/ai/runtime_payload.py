"""Provider payload sizing and compaction. Exact option strings are retained."""
from __future__ import annotations

import json
import re
from typing import Any
from .form_contract import COMPACT_FORM_SYSTEM_PROMPT


_COMPACT_FORM_PROVIDER_ROLES: frozenset[str] = frozenset(
    {"compound", "cloudflare", "local_backup"}
)


_FORM_PAYLOAD_COMPACT_THRESHOLD_CHARS = 6000


_FORM_PAYLOAD_COMPACT_TARGET_CHARS = 4200


def completion_budget(model: Any, baseline: int) -> int:
    """Never ask a route for LESS than its own configured ceiling.

    The 400/700/1000 constants at the call sites were written when the only
    routes were Groq and Gemini, and they are floors rather than caps for one
    measured reason each:

    * Groq's free tier counts ``max_tokens`` as REQUESTED against a
      tokens-per-minute limit -- "Limit 8000, Used 6983, Requested 3075" on a
      live run -- so a generous ceiling costs throughput even when unused.
      Groq routes are configured small and keep the small baseline.
    * A reasoning route spends part of the budget THINKING, and that half is
      invisible until the answer is cut off. nvidia/nemotron-3-super writes
      ~600 tokens of reasoning_content; at the hardcoded 700 a
      production-sized free-text probe came back ``out=700`` with a truncated
      object, which the parser can only report as invalid. Its config says
      1100 and 1100 is what it now gets.

    So the ceiling is the route's own number whenever that number is larger.
    A route's budget belongs in its config, next to its endpoint and its
    timeouts, not in a constant at the call site that predates it.
    """
    configured = int(getattr(model, "max_completion_tokens", 0) or 0)
    return max(int(baseline), configured)


def _bounded_form_tree(
    value: Any, *, depth: int = 0, string_limit: int = 520,
    list_limit: int = 7, dict_limit: int = 28,
) -> Any:
    """Bound fallback evidence without changing the authoritative field.

    Strong primary providers still receive the normal FULL/DELTA context. The
    bounded representation is used only by the last-resort providers that
    either have smaller request envelopes or run locally on modest hardware.
    """
    if depth >= 5:
        return re.sub(r"\s+", " ", str(value or "")).strip()[:240]
    if isinstance(value, dict):
        return {
            str(key)[:80]: _bounded_form_tree(
                item, depth=depth + 1, string_limit=string_limit,
                list_limit=list_limit, dict_limit=dict_limit,
            )
            for key, item in list(value.items())[:dict_limit]
            if item not in (None, "", [], {})
        }
    if isinstance(value, (list, tuple)):
        return [
            _bounded_form_tree(
                item, depth=depth + 1, string_limit=string_limit,
                list_limit=list_limit, dict_limit=dict_limit,
            )
            for item in list(value)[:list_limit]
            if item not in (None, "", [], {})
        ]
    if isinstance(value, str):
        return re.sub(r"\s+", " ", value).strip()[:string_limit]
    return value


def _clean_text(value: Any, limit: int) -> str:
    return re.sub(r"\s+", " ", str(value or "")).strip()[:limit]


def _payload_chars(value: Any) -> int:
    try:
        return len(json.dumps(value, ensure_ascii=False, default=str))
    except Exception:
        return 0


def _compact_current_field(raw: Any) -> dict[str, Any]:
    """Bound everything about the current control except its option strings.

    A select/radio/combobox answer must equal one visible option exactly, so
    the option list is copied verbatim however long it is. The prose around
    it - label, surrounding context, validation error - is what gets trimmed.
    """
    current = dict(raw or {}) if isinstance(raw, dict) else {}
    bounded: dict[str, Any] = {
        "label": _clean_text(current.get("label"), 300),
        "kind": _clean_text(current.get("kind"), 32),
        "required": bool(current.get("required")),
    }
    if bool(current.get("multiple")):
        bounded["multiple"] = True
    intent_hint = _clean_text(current.get("intent_hint"), 80)
    if intent_hint:
        bounded["intent_hint"] = intent_hint
    for key, limit in (("value", 160), ("error", 260), ("context", 600)):
        text = _clean_text(current.get(key), limit)
        if text:
            bounded[key] = text
    options = [str(option) for option in list(current.get("options") or [])]
    if options:
        bounded["options"] = options
    rejected = [
        _bounded_form_tree(item, string_limit=180)
        for item in list(current.get("previously_rejected") or [])[:6]
    ]
    if rejected:
        bounded["previously_rejected"] = rejected
    return bounded


def compact_form_payload_for_provider(
    payload: dict[str, Any], role: str, *, force: bool = False,
    budget: int = _FORM_PAYLOAD_COMPACT_TARGET_CHARS,
) -> dict[str, Any]:
    """Return a current-field packet for constrained fallback providers.

    This is payload shaping, not a second/parallel reasoning engine. It keeps
    exact current options and applicant/job grounding, while dropping the
    repeated whole-form overview that caused Groq Compound HTTP 413 responses.

    When the first pass is still over ``budget`` the evidence blocks are shed
    in order of how much their absence can change THIS field's answer: the job
    description first, the applicant's own history next, and the exact facts
    that ground identity/legal answers last. The current control itself is
    never shed.
    """
    if not force and str(role or "").casefold() not in _COMPACT_FORM_PROVIDER_ROLES:
        return payload

    # Question-selected project records are atomic. Generic depth/character
    # limits used to erase the actual actions while keeping the skills list.
    applicant_source = dict(payload.get("applicant_evidence") or {})
    career_evidence = applicant_source.pop("career_evidence", [])
    career_scope = applicant_source.pop("career_scope", None)

    current_index = payload.get("current_index", 0)
    nearby: list[dict[str, Any]] = []
    for raw in list(payload.get("fields_in_dom_order") or []):
        if not isinstance(raw, dict):
            continue
        try:
            distance = abs(int(raw.get("index", -999)) - int(current_index or 0))
        except (TypeError, ValueError):
            distance = 999
        dependency = dict(raw.get("dependency") or {})
        if distance <= 1 or dependency:
            nearby.append({
                "index": raw.get("index"),
                "label": str(raw.get("label") or "")[:240],
                "kind": str(raw.get("kind") or "")[:32],
                "required": bool(raw.get("required")),
                "answered": bool(raw.get("answered")),
                "value": str(raw.get("value") or "")[:120],
                "intent_hint": str(raw.get("intent_hint") or "")[:80],
                "dependency": _bounded_form_tree(dependency),
            })
        if len(nearby) >= 5:
            break

    manifest = payload.get("form_manifest")
    relevant_manifest: dict[str, Any] = {}
    if isinstance(manifest, dict):
        relevant_manifest = {
            "form_summary": str(manifest.get("form_summary") or "")[:360],
            "relevant_fields": _bounded_form_tree(
                list(manifest.get("relevant_fields") or [])[:5]
            ),
        }

    compact: dict[str, Any] = {
        "execution_contract": payload.get("execution_contract"),
        "structure_id": payload.get("structure_id"),
        "host": payload.get("host"),
        "ats": payload.get("ats"),
        "context_mode": "CURRENT_FIELD_COMPACT_FALLBACK",
        "known_facts": _bounded_form_tree(payload.get("known_facts") or {}),
        "applicant_evidence": _bounded_form_tree(
            applicant_source
        ),
        "job_evidence": _bounded_form_tree(payload.get("job_evidence") or {}),
        "current_index": current_index,
        # Exact visible options and rejection history remain authoritative.
        "current_field": _compact_current_field(payload.get("current_field")),
    }
    if career_evidence:
        compact["career_evidence"] = list(career_evidence)
    if career_scope:
        compact["career_scope"] = career_scope
    if nearby:
        compact["nearby_fields"] = nearby
    if relevant_manifest:
        compact["form_manifest"] = relevant_manifest
    if isinstance(payload.get("live_delta"), dict):
        compact["live_delta"] = _bounded_form_tree(payload["live_delta"])
    if _payload_chars(compact) <= budget:
        return compact

    for string_limit, list_limit, dict_limit in ((320, 6, 20), (200, 4, 14), (120, 3, 10)):
        for key in ("job_evidence", "applicant_evidence", "known_facts"):
            source = applicant_source if key == "applicant_evidence" else payload.get(key)
            if isinstance(source, (dict, list)):
                compact[key] = _bounded_form_tree(
                    source, string_limit=string_limit,
                    list_limit=list_limit, dict_limit=dict_limit,
                )
            if _payload_chars(compact) <= budget:
                return compact

    # Structural context is the last thing worth paying for once the evidence
    # is already at its floor; the current control keeps its own label, kind,
    # options, value and validation error in every case.
    for key in ("job_evidence", "nearby_fields", "form_manifest", "live_delta"):
        if compact.pop(key, None) is not None and _payload_chars(compact) <= budget:
            return compact
    # Prefer one complete, relevant project to four broken project fragments.
    # Exact options and factual/legal context retain their existing priority.
    while len(compact.get("career_evidence", [])) > 1 and _payload_chars(compact) > budget:
        compact["career_evidence"].pop()
    return compact


def compact_form_system_prompt() -> str:
    """Short equivalent contract for Compound/Cloudflare/local fallback."""
    return COMPACT_FORM_SYSTEM_PROMPT
